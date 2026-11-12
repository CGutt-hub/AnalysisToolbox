"""Correlation Analyzer Module - Generic feature matrix correlation."""
import os
import sys
import numpy as np
import pandas as pd
import polars as pl


def log_info(msg: str):
    print(f"[correlation] INFO: {msg}")


def log_error(msg: str):
    print(f"[correlation] ERROR: {msg}")


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def compute_correlation_matrix(
    ip: str, target_cols: list[str], method: str
) -> str:
    # STEP 1: Input file existence and non-empty check
    if not os.path.exists(ip) or os.path.getsize(ip) <= 12:
        log_error(f"File not found or empty: {ip}")
        sys.exit(1)

    # STEP 2: Validate method parameter
    method = method.lower()
    if method not in ('pearson', 'kendall', 'spearman'):
        log_error(
            f"Unsupported correlation method '{method}'. Must be one of: pearson, kendall, spearman."
        )
        sys.exit(1)

    log_info(f"Loading: {ip}")
    try:
        df = pl.read_parquet(ip)
    except Exception as e:
        log_error(f"Failed to read parquet file: {e}")
        sys.exit(1)

    if df.height == 0:
        log_error("Input dataframe is empty. Cannot process correlation.")
        sys.exit(1)

    df = ensure_flat_dataframe(df)

    # STEP 3: Validate target columns argument
    if not target_cols or len(target_cols) < 2:
        log_error(
            "At least 2 target feature columns must be explicitly declared for correlation analysis."
        )
        sys.exit(1)

    # STEP 4: Fail Fast - Check for missing target columns in dataset
    missing_cols = [c for c in target_cols if c not in df.columns]
    if missing_cols:
        log_error(
            f"Declared feature columns not found in dataset: {missing_cols}"
        )
        sys.exit(1)

    # STEP 5: Fail Fast - Validate numeric type and check for Null/NaNs
    for col in target_cols:
        dtype = df[col].dtype
        if not dtype.is_numeric():
            log_error(
                f"Column '{col}' is non-numeric (type: {dtype}). Correlation requires numeric features."
            )
            sys.exit(1)

        if df[col].null_count() > 0 or np.isnan(df[col].to_numpy()).any():
            log_error(
                f"Null or NaN values detected in feature column '{col}'. Imputation disabled."
            )
            sys.exit(1)

    # STEP 6: Fail Fast - Validate variance per column (Identify constant features)
    for col in target_cols:
        col_std = df[col].std()
        if col_std is None or col_std == 0:
            log_error(
                f"Zero variance detected in feature column '{col}' (constant values). Cannot compute correlation matrix."
            )
            sys.exit(1)

    # STEP 7: Compute correlation matrix
    pdf = df.select(target_cols).to_pandas()
    corr_matrix = pdf.corr(method=method)

    if corr_matrix.isna().any().any():
        log_error("Computed correlation matrix contains NaN values.")
        sys.exit(1)

    # STEP 8: Flatten matrix into a single 1-row DataFrame (e.g. F3-F4, F3-P3)
    cols = [
        f"{row_feat}-{col_feat}"
        for row_feat in corr_matrix.index
        for col_feat in corr_matrix.columns
    ]
    flat_values = corr_matrix.to_numpy().flatten()
    corr_df = pd.DataFrame([flat_values], columns=cols)

    # STEP 9: Save output Parquet file
    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_correlation.parquet")
    pl.from_pandas(corr_df).write_parquet(out_file, compression="gzip")

    # STEP 10: Emit generated file path for Nextflow tail parser
    log_info(f"Output generated: {out_file}")
    print(out_file)
    return out_file


if __name__ == "__main__":
    if len(sys.argv) != 4:
        log_error(
            "CRITICAL: Exact parameters required: <input.parquet> <target_cols_str> <method>"
        )
        sys.exit(1)

    ip_file = sys.argv[1]
    t_cols = [
        c.strip(" '\"\\") for c in sys.argv[2].split(",") if c.strip(" '\"\\")
    ]
    method = sys.argv[3].strip(" '\"\\")

    compute_correlation_matrix(ip_file, target_cols=t_cols, method=method)