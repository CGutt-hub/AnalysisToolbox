"""Quadrant Processor Module - Generic 2D spatial thresholding processor."""
import os
import sys
import numpy as np
import pandas as pd
import polars as pl


def log_info(msg: str):
    print(f"[quadrant_processor] INFO: {msg}")


def log_error(msg: str):
    print(f"[quadrant_processor] ERROR: {msg}")


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def process_quadrant(
    ip: str,
    col_x: str,
    col_y: str,
    col_out: str,
    thresh_x: float = 5.0,
    thresh_y: float = 5.0,
) -> str:
    # STEP 1: Input file existence and non-empty size check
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
        log_error("Input dataframe is empty. Cannot perform quadrant processing.")
        sys.exit(1)

    df = ensure_flat_dataframe(df)

    # STEP 2: Fail Fast - Check column existence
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

    # STEP 4: Compute Quadrant Discretization Logic (1-indexed spatial quadrants)
    # Q1: High X (>= thresh_x), High Y (>= thresh_y)
    # Q2: Low X  (<  thresh_x), High Y (>= thresh_y)
    # Q3: Low X  (<  thresh_x), Low Y  (<  thresh_y)
    # Q4: High X (>= thresh_x), Low Y  (<  thresh_y)
    x_vals = df[col_x].to_numpy()
    y_vals = df[col_y].to_numpy()

    q_vals = np.zeros(len(df), dtype=int)
    for i in range(len(df)):
        x = x_vals[i]
        y = y_vals[i]
        if x >= thresh_x and y >= thresh_y:
            q_vals[i] = 1
        elif x < thresh_x and y >= thresh_y:
            q_vals[i] = 2
        elif x < thresh_x and y < thresh_y:
            q_vals[i] = 3
        else:
            q_vals[i] = 4

    # STEP 5: Enrich DataFrame with new quadrant column
    pdf = df.to_pandas()
    pdf[col_out] = q_vals

    # STEP 6: Save output Parquet file
    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_quadrant.parquet")
    pl.from_pandas(pdf).write_parquet(out_file, compression="gzip")

    # STEP 7: Emit generated file path for Nextflow tail parser
    log_info(f"Output generated: {out_file}")
    print(out_file)
    return out_file


if __name__ == "__main__":
    if len(sys.argv) < 5 or len(sys.argv) > 7:
        log_error(
            "CRITICAL: Exact parameters required: <input.parquet> <col_x> <col_y> <col_out> [thresh_x] [thresh_y]"
        )
        sys.exit(1)

    ip_file = sys.argv[1]
    cx = sys.argv[2].strip(" '\"\\")
    cy = sys.argv[3].strip(" '\"\\")
    cout = sys.argv[4].strip(" '\"\\")

    tx = float(sys.argv[5].strip(" '\"\\")) if len(sys.argv) >= 6 else 5.0
    ty = float(sys.argv[6].strip(" '\"\\")) if len(sys.argv) >= 7 else 5.0

    process_quadrant(
        ip_file, col_x=cx, col_y=cy, col_out=cout, thresh_x=tx, thresh_y=ty
    )