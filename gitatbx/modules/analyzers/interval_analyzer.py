"""Interval Analyzer Module - Generic inter-event interval computation (Strict fail-fast implementation)."""
import os
import sys
import numpy as np
import polars as pl


def log_info(msg: str) -> None:
    print(f"[interval] INFO: {msg}")


def log_error(msg: str) -> None:
    print(f"[interval] ERROR: {msg}", file=sys.stderr)


def _compute_intervals_ms(
    sub_df: pl.DataFrame,
    event_col: str,
    time_col_name: str | None,
    sfreq: float | None,
) -> np.ndarray:
    if time_col_name is not None and time_col_name != event_col:
        vals = sub_df.sort(event_col)[time_col_name].to_numpy().astype(float)
        vals = vals[np.isfinite(vals)]
        return np.diff(vals) * 1000.0 if len(vals) >= 2 else np.array([], dtype=float)
    if time_col_name == event_col:
        vals = np.sort(sub_df[event_col].to_numpy().astype(float))
        vals = vals[np.isfinite(vals)]
        return np.diff(vals) * 1000.0 if len(vals) >= 2 else np.array([], dtype=float)

    assert sfreq is not None
    vals = sub_df[event_col].to_numpy().astype(float)
    vals = vals[np.isfinite(vals)]
    return (np.diff(vals) / sfreq) * 1000.0 if len(vals) >= 2 else np.array([], dtype=float)


def analyze_intervals(ip: str, target_cols: list[str], metrics_mode: str) -> str:
    log_info(f"Interval analysis execution: {ip}")

    if not os.path.exists(ip) or os.path.getsize(ip) <= 12:
        log_error(f"Input file not found or empty: {ip}")
        sys.exit(1)

    mode_upper = metrics_mode.upper()
    if mode_upper not in ("ALL", "SDNN", "RMSSD"):
        log_error(f"Invalid metrics_mode '{metrics_mode}'. Must be 'ALL', 'SDNN', or 'RMSSD'.")
        sys.exit(1)

    try:
        df = pl.read_parquet(ip)
    except Exception as e:
        log_error(f"Failed to read Parquet dataset: {e}")
        sys.exit(1)

    if df.height == 0:
        log_error("Input dataset is empty.")
        sys.exit(1)

    if not target_cols:
        log_error("Target columns must be explicitly declared.")
        sys.exit(1)

    missing_cols = [c for c in target_cols if c not in df.columns]
    if missing_cols:
        log_error(f"Declared columns not found in Parquet dataset: {missing_cols}")
        sys.exit(1)

    event_col = target_cols[0]
    group_keys = [c for c in target_cols[1:] if c != "time"]
    time_cols = [c for c in target_cols[1:] if c == "time"]

    time_col_name = time_cols[0] if time_cols else None
    sfreq: float | None = None

    if time_col_name is None:
        if "sfreq" in df.columns and df["sfreq"].null_count() == 0:
            sfreq = float(df["sfreq"][0])
            if not np.isfinite(sfreq) or sfreq <= 0:
                log_error(f"Invalid sampling frequency sfreq={sfreq}")
                sys.exit(1)
        elif event_col in ("latency", "time", "timestamp"):
            time_col_name = event_col
        else:
            log_error(
                "Dataset must contain either an explicit 'time' column in target_cols, "
                "an 'sfreq' column, or use time-based event columns like 'latency'."
            )
            sys.exit(1)

    records: list[dict[str, object]] = []
    if group_keys:
        grouped = df.group_by(group_keys)
        for keys, epoch_df in grouped:
            key_list = list(keys) if isinstance(keys, tuple) else [keys]
            key_dict: dict[str, object] = dict(zip(group_keys, key_list))
            intervals = _compute_intervals_ms(epoch_df, event_col, time_col_name, sfreq)
            intervals = intervals[np.isfinite(intervals)]

            if len(intervals) < 2:
                log_error(f"Sub-group {key_dict} has insufficient interval points ({len(intervals)}).")
                sys.exit(1)

            if mode_upper in ("ALL", "SDNN"):
                r_sdnn: dict[str, object] = {
                    **key_dict,
                    "metric": "SDNN",
                    "value": float(np.std(intervals, ddof=1)),
                }
                records.append(r_sdnn)

            if mode_upper in ("ALL", "RMSSD"):
                r_rmssd: dict[str, object] = {
                    **key_dict,
                    "metric": "RMSSD",
                    "value": float(np.sqrt(np.mean(np.diff(intervals) ** 2))),
                }
                records.append(r_rmssd)
    else:
        intervals = _compute_intervals_ms(df, event_col, time_col_name, sfreq)
        intervals = intervals[np.isfinite(intervals)]

        if len(intervals) < 2:
            log_error(f"Insufficient interval points generated ({len(intervals)}).")
            sys.exit(1)

        if mode_upper in ("ALL", "SDNN"):
            records.append({"metric": "SDNN", "value": float(np.std(intervals, ddof=1))})
        if mode_upper in ("ALL", "RMSSD"):
            records.append({"metric": "RMSSD", "value": float(np.sqrt(np.mean(np.diff(intervals) ** 2)))})

    if not records:
        log_error("No interval records calculated.")
        sys.exit(1)

    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_intervals.parquet")
    pl.DataFrame(records).write_parquet(out_file, compression="gzip")

    log_info(f"Output generated: {out_file}")
    print(out_file)
    return out_file


if __name__ == "__main__":
    pos = [a.strip(" '\"\\") for a in sys.argv[1:] if not a.startswith("--")]
    if len(pos) < 3:
        log_error("CRITICAL: Required parameters: <input.parquet> <target_cols_str> <metrics_mode> [extra_args...]")
        sys.exit(1)

    ip_arg = pos[0]
    t_cols = [c.strip(" []'\"\\") for c in pos[1].split(",") if c.strip(" []'\"\\")]
    mm_mode = pos[2]

    analyze_intervals(ip_arg, target_cols=t_cols, metrics_mode=mm_mode)