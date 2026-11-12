"""Classification Analyzer Module - Generic agreement and confusion matrix metrics with fixed 4-class label support."""
import os
import sys
import numpy as np
import pandas as pd
import polars as pl
from sklearn.metrics import accuracy_score, cohen_kappa_score, confusion_matrix


def log_info(msg: str):
    print(f"[classification] INFO: {msg}")


def log_error(msg: str):
    print(f"[classification] ERROR: {msg}")


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def compute_classification_metrics(
    ip: str, col_true: str, col_pred: str
) -> str:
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
        log_error("Input dataframe is empty. Cannot compute classification metrics.")
        sys.exit(1)

    df = ensure_flat_dataframe(df)

    # STEP 2: Fail Fast - Check missing target columns
    for col in [col_true, col_pred]:
        if col not in df.columns:
            log_error(f"Declared column '{col}' not found in dataset.")
            sys.exit(1)

    # STEP 3: Fail Fast - Check Null/NaN values
    for col in [col_true, col_pred]:
        if df[col].null_count() > 0 or np.isnan(df[col].to_numpy()).any():
            log_error(f"Null or NaN values detected in column '{col}'.")
            sys.exit(1)

    y_true = df[col_true].to_numpy().astype(int)
    y_pred = df[col_pred].to_numpy().astype(int)

    # STEP 4: Compute Metrics
    acc = accuracy_score(y_true, y_pred)
    kappa = cohen_kappa_score(y_true, y_pred)

    # FIX: Enforce fixed 4-class label space [1, 2, 3, 4] for quadrant evaluations
    # to prevent matrix shape collapse when a class has zero instances.
    labels = [1, 2, 3, 4]
    cm = confusion_matrix(y_true, y_pred, labels=labels)

    # STEP 5: Flatten Confusion Matrix & Combine Output
    metrics_dict = {
        "accuracy": [acc],
        "cohen_kappa": [kappa],
        "n_samples": [len(y_true)],
    }

    for i, l1 in enumerate(labels):
        for j, l2 in enumerate(labels):
            metrics_dict[f"cm_class_{l1}_to_{l2}"] = [cm[i, j]]

    out_df = pd.DataFrame(metrics_dict)

    # STEP 6: Save output Parquet file
    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_classification.parquet")
    pl.from_pandas(out_df).write_parquet(out_file, compression="gzip")

    # STEP 7: Emit path for Nextflow tail parser
    log_info(f"Output generated: {out_file}")
    print(out_file)
    return out_file


if __name__ == "__main__":
    if len(sys.argv) != 4:
        log_error(
            "CRITICAL: Exact parameters required: <input.parquet> <col_true> <col_pred>"
        )
        sys.exit(1)

    ip_file = sys.argv[1]
    c_true = sys.argv[2].strip(" '\"\\")
    c_pred = sys.argv[3].strip(" '\"\\")

    compute_classification_metrics(ip_file, col_true=c_true, col_pred=c_pred)