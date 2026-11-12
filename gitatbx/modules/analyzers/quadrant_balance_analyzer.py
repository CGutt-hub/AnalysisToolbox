"""Quadrant Balance Analyzer Module - Evaluates coverage, uniformity, and minimum representation strictly for ground-truth target design."""
import os
import sys
import numpy as np
import pandas as pd
import polars as pl
from scipy.stats import chisquare


def log_info(msg: str):
    print(f"[quadrant_balance] INFO: {msg}")


def log_error(msg: str):
    print(f"[quadrant_balance] ERROR: {msg}")


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def compute_quadrant_balance(
    ip: str, col_target_quadrant: str, min_trials_per_quad: int = 3
) -> str:
    # STEP 1: Input file existence and size check
    if not os.path.exists(ip) or os.path.getsize(ip) <= 12:
        log_error(f"File not found or empty: {ip}")
        sys.exit(1)

    log_info(f"Loading target design data from: {ip}")
    try:
        df = pl.read_parquet(ip)
    except Exception as e:
        log_error(f"Failed to read parquet file: {e}")
        sys.exit(1)

    if df.height == 0:
        log_error("Input dataframe is empty. Cannot compute quadrant balance.")
        sys.exit(1)

    df = ensure_flat_dataframe(df)

    # STEP 2: Fail Fast - Check column existence
    if col_target_quadrant not in df.columns:
        log_error(f"Declared target quadrant column '{col_target_quadrant}' not found in dataset.")
        sys.exit(1)

    # STEP 3: Fail Fast - Null/NaN check
    if df[col_target_quadrant].null_count() > 0 or np.isnan(df[col_target_quadrant].to_numpy()).any():
        log_error(f"Null or NaN values detected in column '{col_target_quadrant}'.")
        sys.exit(1)

    quad_series = df[col_target_quadrant].to_numpy().astype(int)
    n_samples = len(quad_series)

    # STEP 4: Calculate Ground-Truth Target Quadrant Counts (Q1 to Q4)
    counts = {q: int(np.sum(quad_series == q)) for q in range(1, 5)}
    observed = np.array([counts[1], counts[2], counts[3], counts[4]])

    min_count = int(np.min(observed))
    max_count = int(np.max(observed))

    # STEP 5: Statistical Distribution Balance Metrics
    expected = np.full(4, n_samples / 4.0)
    chi2_stat, p_value = chisquare(f_obs=observed, f_exp=expected) if n_samples > 0 else (0.0, 1.0)

    # Normalized Shannon Entropy (1.0 = perfect uniform balance, 0.0 = all trials in 1 quadrant)
    if n_samples > 0 and np.sum(observed) > 0:
        probs = observed / n_samples
        probs_nonzero = probs[probs > 0]
        entropy = -np.sum(probs_nonzero * np.log2(probs_nonzero)) / np.log2(4.0)
    else:
        entropy = 0.0

    has_full_coverage = min_count >= min_trials_per_quad

    out_dict = {
        "n_samples": [n_samples],
        "q1_count": [counts[1]],
        "q2_count": [counts[2]],
        "q3_count": [counts[3]],
        "q4_count": [counts[4]],
        "min_quadrant_count": [min_count],
        "max_quadrant_count": [max_count],
        "chi2_stat": [chi2_stat],
        "uniformity_pvalue": [p_value],
        "shannon_entropy": [entropy],
        "has_full_coverage": [has_full_coverage],
    }

    out_df = pd.DataFrame(out_dict)

    # STEP 6: Save output Parquet file
    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_quadrant_balance.parquet")
    pl.from_pandas(out_df).write_parquet(out_file, compression="gzip")

    # STEP 7: Emit path for Nextflow tail parser
    log_info(f"Output generated: {out_file}")
    print(out_file)
    return out_file


if __name__ == "__main__":
    if len(sys.argv) < 3 or len(sys.argv) > 4:
        log_error(
            "CRITICAL: Exact parameters required: <input.parquet> <col_target_quadrant> [min_trials_per_quad]"
        )
        sys.exit(1)

    ip_file = sys.argv[1]
    c_quad = sys.argv[2].strip(" '\"\\")
    min_trials = int(sys.argv[3].strip(" '\"\\")) if len(sys.argv) == 4 else 3

    compute_quadrant_balance(ip_file, col_target_quadrant=c_quad, min_trials_per_quad=min_trials)