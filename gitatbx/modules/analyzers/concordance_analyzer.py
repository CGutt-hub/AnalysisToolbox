"""Concordance Analyzer Module - Generic pairwise bivariate correlation and distance metrics."""
import os
import sys
import numpy as np
import pandas as pd
import polars as pl
from scipy.stats import pearsonr, spearmanr


def log_info(msg: str):
    print(f"[concordance] INFO: {msg}")


def log_error(msg: str):
    print(f"[concordance] ERROR: {msg}")


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def compute_concordance_metrics(ip: str, col_x: str, col_y: str) -> str:
    # STEP 1: Input file existence and non-empty check
    if not os.path.exists(ip) or os.path.getsize(ip) <= 12:
        log_error(f"File not found or empty: {ip}")
        sys.exit(1)

    log_info(f"Loading: {ip}")
    try:
        df = pl.read_parquet(ip)
    except Exception as e:
        log_error(f"Failed to read parquet file: {e}")
        sys.exit(1)

    if df.height == 0:
        log_error("Input dataframe is empty. Cannot compute concordance.")
        sys.exit(1)

    df = ensure_flat_dataframe(df)

    # STEP 2: Fail Fast - Column existence
    for col in [col_x, col_y]:
        if col not in df.columns:
            log_error(f"Declared column '{col}' not found in dataset.")
            sys.exit(1)

    # STEP 3: Fail Fast - Numeric type and Null/NaN check
    for col in [col_x, col_y]:
        dtype = df[col].dtype
        if not dtype.is_numeric():
            log_error(f"Column '{col}' is non-numeric (type: {dtype}).")
            sys.exit(1)

        if df[col].null_count() > 0 or np.isnan(df[col].to_numpy()).any():
            log_error(f"Null or NaN values detected in column '{col}'.")
            sys.exit(1)

    # STEP 4: Fail Fast - Variance check
    for col in [col_x, col_y]:
        if df[col].std() == 0 or df[col].std() is None:
            log_error(f"Zero variance detected in column '{col}'.")
            sys.exit(1)

    x = df[col_x].to_numpy()
    y = df[col_y].to_numpy()

    # STEP 5: Compute Statistical Bivariate Metrics
    pearson_r, pearson_p = pearsonr(x, y)
    spearman_rho, spearman_p = spearmanr(x, y)

    mae = np.mean(np.abs(x - y))
    rmse = np.sqrt(np.mean((x - y) ** 2))

    res_df = pd.DataFrame(
        [
            {
                "col_x": col_x,
                "col_y": col_y,
                "pearson_r": pearson_r,
                "pearson_pvalue": pearson_p,
                "spearman_rho": spearman_rho,
                "spearman_pvalue": spearman_p,
                "mae": mae,
                "rmse": rmse,
                "n_samples": len(x),
            }
        ]
    )

    # STEP 6: Save output Parquet file
    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_concordance.parquet")
    pl.from_pandas(res_df).write_parquet(out_file, compression="gzip")

    # STEP 7: Emit path for Nextflow tail parser
    log_info(f"Output generated: {out_file}")
    print(out_file)
    return out_file


if __name__ == "__main__":
    if len(sys.argv) != 4:
        log_error(
            "CRITICAL: Exact parameters required: <input.parquet> <col_x> <col_y>"
        )
        sys.exit(1)

    ip_file = sys.argv[1]
    cx = sys.argv[2].strip(" '\"\\")
    cy = sys.argv[3].strip(" '\"\\")

    compute_concordance_metrics(ip_file, col_x=cx, col_y=cy)