"""Peak Analyzer Module - Cardiac (QRS/PPG) and ERP peak detection for HRV/PRV and ERP analysis."""
import polars as pl
import numpy as np
from scipy.signal import find_peaks
import sys
import os

def log_info(msg: str):    print(f"[peak] INFO: {msg}")
def log_warning(msg: str): print(f"[peak] WARNING: {msg}")
def log_error(msg: str):   print(f"[peak] ERROR: {msg}")

CARDIAC_METHODS = {'qrs', 'ppg', 'cardiac', 'find_peaks', 'all_peaks'}
ERP_METHODS = {'max', 'min', 'max_abs'}

def analyze_peaks(
    ip: str, 
    target_cols: list[str],
    method: str = 'ppg', 
    time_window_str: str = 'NONE',
    participant_col: str = 'participant_id',
    condition_col: str = 'condition',
    epoch_col: str = 'epoch_id',
    time_col: str = 'time',
    min_distance_sec: float = 0.35  # ~170 bpm max physiological threshold
) -> str:
    method_lower = method.lower().strip()
    log_info(f"Peak analysis execution: {ip}, method='{method_lower}'")

    if not os.path.exists(ip) or os.path.getsize(ip) <= 12:
        log_error(f"Input file non-existent or empty: {ip}")
        sys.exit(1)

    if method_lower not in CARDIAC_METHODS and method_lower not in ERP_METHODS:
        log_error(f"Unsupported method '{method}'. Must be one of {CARDIAC_METHODS | ERP_METHODS}.")
        sys.exit(1)

    df = pl.read_parquet(ip)
    if df.height == 0:
        log_error("Input dataset contains zero rows.")
        sys.exit(1)

    if not target_cols:
        log_error("Target signal columns (target_cols) must be explicitly declared.")
        sys.exit(1)

    missing_cols = [c for c in target_cols if c not in df.columns]
    if missing_cols:
        log_error(f"Declared target signal columns missing from dataset: {missing_cols}")
        sys.exit(1)

    if time_col not in df.columns:
        log_error(f"Required time column '{time_col}' missing from dataset.")
        sys.exit(1)

    for ch in target_cols:
        if df[ch].null_count() > 0 or np.isnan(df[ch].to_numpy()).any():
            log_error(f"Null or NaN values detected in channel column '{ch}'. Imputation disabled.")
            sys.exit(1)

    g_keys = [c for c in [participant_col, condition_col, epoch_col] if c in df.columns]

    # Time Window Parsing
    t_start, t_stop = None, None
    if time_window_str.upper() != 'NONE':
        if ',' not in time_window_str:
            log_error(f"Invalid time_window format '{time_window_str}'. Must be 'low,high' or 'NONE'.")
            sys.exit(1)
        parts = time_window_str.split(',')
        try:
            t_start, t_stop = float(parts[0]), float(parts[1])
        except ValueError as e:
            log_error(f"Failed to parse numeric time window bound values: {e}")
            sys.exit(1)

    records = []

    def _extract_peaks_for_slice(sub_df, key_dict):
        times = sub_df[time_col].to_numpy()
        mask = (times >= t_start) & (times <= t_stop) if t_start is not None and t_stop is not None else np.ones(len(times), dtype=bool)

        if not np.any(mask):
            log_warning(f"Time window {time_window_str} contains no samples for group {key_dict}.")
            return

        masked_times = times[mask]
        
        # Estimate sampling rate
        dt = np.diff(masked_times)
        sfreq = 1.0 / np.median(dt) if len(dt) > 0 and np.median(dt) > 0 else 128.0
        min_dist_samples = max(1, int(min_distance_sec * sfreq))

        for ch in target_cols:
            masked_data = sub_df[ch].to_numpy()[mask]

            # ----------------------------------------------------
            # MODE A: MULTI-PEAK DETECTION (QRS / PPG for HRV/RMSSD)
            # ----------------------------------------------------
            if method_lower in CARDIAC_METHODS:
                std_val = float(np.std(masked_data))
                prominence = std_val * 0.3 if std_val > 0 else None

                peak_indices, _ = find_peaks(
                    masked_data, 
                    distance=min_dist_samples, 
                    prominence=prominence
                )

                if len(peak_indices) == 0:
                    log_warning(f"No peaks found for channel '{ch}' in group {key_dict}.")
                    continue

                peak_latencies = masked_times[peak_indices]
                peak_amplitudes = masked_data[peak_indices]

                # Calculate Inter-Beat-Intervals (IBI) in ms
                ibis_ms = np.diff(peak_latencies) * 1000.0
                ibis_ms = np.insert(ibis_ms, 0, np.nan)  # First beat has no prior interval

                for i, p_idx in enumerate(peak_indices):
                    row = key_dict.copy()
                    row['channel'] = ch
                    row['peak_id'] = i
                    row['latency'] = float(peak_latencies[i])
                    row['amplitude'] = float(peak_amplitudes[i])
                    row['ibi_ms'] = float(ibis_ms[i]) if not np.isnan(ibis_ms[i]) else None
                    row['method'] = method_lower
                    records.append(row)

            # ----------------------------------------------------
            # MODE B: SINGLE-PEAK ERP EXTRACTION (Legacy ERP mode)
            # ----------------------------------------------------
            else:
                if method_lower == 'max':
                    idx = int(np.argmax(masked_data))
                elif method_lower == 'min':
                    idx = int(np.argmin(masked_data))
                elif method_lower == 'max_abs':
                    idx = int(np.argmax(np.abs(masked_data)))

                row = key_dict.copy()
                row['channel'] = ch
                row['peak_id'] = 0
                row['latency'] = float(masked_times[idx])
                row['amplitude'] = float(masked_data[idx])
                row['ibi_ms'] = None
                row['method'] = method_lower
                records.append(row)

    if g_keys:
        grouped = df.group_by(g_keys)
        for keys, sub_df in grouped:
            key_dict = dict(zip(g_keys, keys if isinstance(keys, tuple) else [keys]))
            _extract_peaks_for_slice(sub_df, key_dict)
    else:
        _extract_peaks_for_slice(df, {})

    if not records:
        log_error("No peaks extracted from dataset.")
        sys.exit(1)

    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_peak.parquet")
    pl.DataFrame(records).write_parquet(out_file, compression='gzip')

    log_info(f"Peak extraction output saved ({len(records)} peaks detected): {out_file}")
    print(out_file)
    return out_file

if __name__ == '__main__':
    if len(sys.argv) < 5:
        log_error("CRITICAL: Exact parameters required: <epochs.parquet> <target_cols_str> <method:ppg|qrs|max> <time_window_str:NONE|low,high>")
        sys.exit(1)

    ip = sys.argv[1]
    t_cols = [c.strip(" '\"\\") for c in sys.argv[2].split(',') if c.strip(" '\"\\")]
    method = sys.argv[3].strip(" '\"\\")
    tw_str = sys.argv[4].strip(" '\"\\")

    analyze_peaks(ip, target_cols=t_cols, method=method, time_window_str=tw_str)