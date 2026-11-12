"""Spectrum Analyzer Module - Generic Welch PSD spectral estimation."""
import polars as pl, numpy as np, sys, os
from scipy.signal import welch as scipy_welch

def log_info(msg: str):  print(f"[spectrum] INFO: {msg}")
def log_error(msg: str): print(f"[spectrum] ERROR: {msg}")

def compute_spectrum(ip: str, target_cols: list[str], max_freq: float) -> str:
    if not os.path.exists(ip) or os.path.getsize(ip) <= 12:
        log_error(f"File not found or empty: {ip}")
        sys.exit(1)

    if max_freq <= 0:
        log_error(f"max_freq must be a positive number. Received: {max_freq}")
        sys.exit(1)

    log_info(f"Loading: {ip}")
    df = pl.read_parquet(ip)

    if df.height == 0:
        log_error("Input dataframe is empty. Cannot process spectrum.")
        sys.exit(1)

    if not target_cols:
        log_error("Target columns list must be explicitly declared.")
        sys.exit(1)

    missing_targets = [c for c in target_cols if c not in df.columns]
    if missing_targets:
        log_error(f"Declared target/metadata columns not found in dataset: {missing_targets}")
        sys.exit(1)

    time_cols = [c for c in target_cols if c == 'time']
    if not time_cols:
        log_error("Explicit 'time' column must be included in target_cols.")
        sys.exit(1)
    time_col_name = time_cols[0]

    group_keys = [c for c in target_cols if c in ('condition', 'epoch_id', 'participant_id')]
    channels = [c for c in target_cols if c not in group_keys and c != time_col_name]

    if not channels:
        log_error("No signal channels or regions specified within target_cols.")
        sys.exit(1)

    for ch in channels:
        if df[ch].null_count() > 0 or np.isnan(df[ch].to_numpy()).any():
            log_error(f"Null or NaN values detected in signal column '{ch}'. Imputation disabled.")
            sys.exit(1)

    if epoch_col_name := next((c for c in group_keys if c == 'epoch_id'), None):
        first_epoch_val = df[epoch_col_name][0]
        first_epoch = df.filter(pl.col(epoch_col_name) == first_epoch_val)
        times = first_epoch[time_col_name].to_numpy()
    else:
        times = df[time_col_name].to_numpy()

    if len(times) < 2:
        log_error("Insufficient time-series points to resolve sampling frequency.")
        sys.exit(1)

    dt_series = np.diff(times)
    if np.any(dt_series <= 0):
        log_error("Non-positive or non-monotonic time steps detected in time series.")
        sys.exit(1)

    dt = float(dt_series[0])
    sfreq = 1.0 / dt
    n_times = len(times)
    nperseg = min(int(sfreq), n_times // 2)

    if nperseg < 4:
        log_error(f"Segment length (nperseg={nperseg}) too small for spectral estimation.")
        sys.exit(1)

    _f_ref = scipy_welch(np.zeros(n_times), fs=sfreq, nperseg=nperseg)[0]
    fmask = (_f_ref >= 1.0) & (_f_ref <= max_freq)
    freq_vals = _f_ref[fmask]

    # Define frequency bands (Hz) in fixed order (low to high)
    freq_bands = [
        ('delta', (1.0, 4.0)),
        ('theta', (4.0, 8.0)),
        ('alpha', (8.0, 12.0)),
        ('beta', (12.0, 30.0)),
        ('gamma', (30.0, max_freq))
    ]
    
    records = []
    
    if group_keys:
        grouped = df.group_by(group_keys)
        for keys, epoch_df in grouped:
            key_dict = dict(zip(group_keys, keys if isinstance(keys, tuple) else [keys]))
            
            for ch in channels:
                # Add channel to key_dict
                key_dict['channel'] = ch
                signal_arr = epoch_df[ch].to_numpy()
                _, psd = scipy_welch(signal_arr, fs=sfreq, nperseg=nperseg)
                psd_values = psd[fmask]
                
                # Compute power for each frequency band
                for band, (low, high) in freq_bands:
                    band_mask = (freq_vals >= low) & (freq_vals <= high)
                    band_power = psd_values[band_mask].mean() if np.any(band_mask) else 0.0
                    key_dict[f"{band}_power"] = float(band_power)
                
                records.append(key_dict.copy())
    else:
        for ch in channels:
            signal_arr = df[ch].to_numpy()
            _, psd = scipy_welch(signal_arr, fs=sfreq, nperseg=nperseg)
            psd_values = psd[fmask]
            
            # Aggregate power by frequency band
            for band, (low, high) in freq_bands.items():
                band_mask = (freq_vals >= low) & (freq_vals <= high)
                band_power = psd_values[band_mask].mean() if np.any(band_mask) else 0.0
                records.append({
                    'channel': ch,
                    f"{band}_freq": float(band_power)
                })

    if not records:
        log_error("No PSD estimates were computed.")
        sys.exit(1)

    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_spectrum.parquet")
    pl.DataFrame(records).write_parquet(out_file, compression='gzip')

    log_info(f"Output generated: {out_file}")
    print(out_file)
    return out_file

if __name__ == '__main__':
    if len(sys.argv) != 4:
        log_error("CRITICAL: Exact parameters required: <input.parquet> <target_cols_str> <max_freq>")
        sys.exit(1)

    epochs = sys.argv[1]
    target_cols = [c.strip(" '\"\\") for c in sys.argv[2].split(',') if c.strip(" '\"\\")]
    try:
        max_freq = float(sys.argv[3].strip(" '\"\\"))
    except ValueError as e:
        log_error(f"Invalid max_freq parameter value: {e}")
        sys.exit(1)

    compute_spectrum(epochs, target_cols=target_cols, max_freq=max_freq)