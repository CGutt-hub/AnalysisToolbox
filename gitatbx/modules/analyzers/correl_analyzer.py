"""Correlation Analyzer Module - Generic feature matrix correlation."""
import os
import sys
from typing import Literal, cast
import numpy as np
import pandas as pd
import polars as pl

CorrMethod = Literal["pearson", "kendall", "spearman"]


def log_info(msg: str) -> None:
    print(f"[correlation] INFO: {msg}")


def log_error(msg: str) -> None:
    print(f"[correlation] ERROR: {msg}")


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def _parse_method(method: str) -> CorrMethod:
    m = method.strip().lower()
    if m == "pearson":
        return "pearson"
    if m == "kendall":
        return "kendall"
    if m == "spearman":
        return "spearman"
    log_error(f"Unsupported correlation method '{method}'. Must be one of: pearson, kendall, spearman.")
    sys.exit(1)


def _to_float_or_nan(val: object) -> float:
    if val is None:
        return float("nan")
    try:
        arr = np.asarray(val, dtype=np.float64)
        if arr.ndim == 0:
            return float(arr.item())
        return float(arr.flat[0])
    except (TypeError, ValueError):
        return float("nan")


def _corr_row_for_group(
    sub_pdf: pd.DataFrame, target_cols: list[str], method: CorrMethod
) -> dict[str, float]:
    clean = sub_pdf[target_cols].dropna()
    out: dict[str, float] = {}
    if len(clean) < 3:
        for r in target_cols:
            for c in target_cols:
                out[f"{r}-{c}"] = float("nan")
        return out

    cmat = clean.corr(method=method)
    for r in target_cols:
        for c in target_cols:
            raw_val = cmat.loc[r, c]
            out[f"{r}-{c}"] = _to_float_or_nan(raw_val)
    return out


def compute_correlation_matrix(
    ip: str, target_cols: list[str], method: str, per_subject: bool = True
) -> str:
    if not os.path.exists(ip) or os.path.getsize(ip) <= 12:
        log_error(f"File not found or empty: {ip}")
        sys.exit(1)

    corr_method: CorrMethod = _parse_method(method)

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

    if not target_cols or len(target_cols) < 2:
        log_error("At least 2 target feature columns must be explicitly declared for correlation analysis.")
        sys.exit(1)

    missing_cols = [c for c in target_cols if c not in df.columns]
    if missing_cols:
        log_error(f"Declared feature columns not found in dataset: {missing_cols}")
        sys.exit(1)

    for col in target_cols:
        if not df[col].dtype.is_numeric():
            log_error(f"Column '{col}' is non-numeric (type: {df[col].dtype}). Correlation requires numeric features.")
            sys.exit(1)

    has_id = "id" in df.columns
    select_cols = list(dict.fromkeys((["id"] if has_id else []) + target_cols))
    pdf = df.select(select_cols).to_pandas()

    if per_subject and has_id:
        rows: list[dict[str, object]] = []
        for subj_id, grp in pdf.groupby("id", sort=False):
            rec: dict[str, object] = {"id": subj_id}
            rec.update(_corr_row_for_group(cast(pd.DataFrame, grp), target_cols, corr_method))
            rows.append(rec)
        corr_df = pd.DataFrame(rows)
    else:
        corr_df = pd.DataFrame([_corr_row_for_group(pdf, target_cols, corr_method)])

    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_correlation.parquet")
    pl.from_pandas(corr_df).write_parquet(out_file, compression="gzip")

    log_info(f"Output generated: {out_file}")
    print(out_file)
    return out_file


if __name__ == "__main__":
    if len(sys.argv) < 4:
        log_error("CRITICAL: Exact parameters required: <input.parquet> <target_cols_str> <method>")
        sys.exit(1)

    ip_file = sys.argv[1]
    t_cols = [
        c.strip(" '\"\\[]") for c in sys.argv[2].split(",") if c.strip(" '\"\\[]")
    ]
    raw_method = sys.argv[3].strip(" '\"\\")
    per_subj = "--pooled" not in sys.argv[4:]

    compute_correlation_matrix(ip_file, target_cols=t_cols, method=raw_method, per_subject=per_subj)