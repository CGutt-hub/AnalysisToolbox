#!/usr/bin/env python3
"""Atomic Processor: Computes group-centered values or OLS regression residuals."""
import os
import sys
from typing import List, Optional
import numpy as np
import polars as pl


def log_error(msg: str) -> None:
    print(f"[residualize] ERROR: {msg}", file=sys.stderr)


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def _parse_args(argv: List[str]) -> tuple[str, str, List[str], str, Optional[str]]:
    suffix = "_resid"
    covariate: Optional[str] = None
    positional: List[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg.startswith("--suffix="):
            suffix = arg.split("=", 1)[1].strip()
        elif arg == "--suffix" and i + 1 < len(argv):
            suffix = argv[i + 1].strip()
            i += 1
        elif arg.startswith("--covariate="):
            val = arg.split("=", 1)[1].strip()
            covariate = val if val else None
        elif arg == "--covariate" and i + 1 < len(argv):
            val = argv[i + 1].strip()
            covariate = val if val else None
            i += 1
        else:
            positional.append(arg)
        i += 1

    if len(positional) < 3:
        log_error(
            "CRITICAL Usage: <input.parquet> <group_col|none> <cols_comma_str> "
            "[--suffix _resid] [--covariate col_name]"
        )
        sys.exit(1)

    ip = positional[0]
    group_col = positional[1].strip(" '\"\\[]")
    cols = [c.strip(" '\"\\[]") for c in positional[2].split(",") if c.strip(" '\"\\[]")]
    return ip, group_col, cols, suffix, covariate


def _ols_residuals_1d(y: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Return OLS residuals of y regressed on x + intercept, preserving NaNs."""
    res = np.full_like(y, np.nan, dtype=np.float64)
    valid = np.isfinite(y) & np.isfinite(x)
    n_valid = int(np.sum(valid))
    if n_valid == 0:
        return res
    y_v = y[valid]
    x_v = x[valid]
    if n_valid < 2 or np.std(x_v) <= 1e-12:
        res[valid] = y_v - np.mean(y_v)
        return res
    design = np.column_stack([np.ones(n_valid, dtype=np.float64), x_v])
    beta, _, _, _ = np.linalg.lstsq(design, y_v, rcond=None)
    res[valid] = y_v - (design @ beta)
    return res


def _compute_ols_residual_series(
    df: pl.DataFrame, col: str, covariate: str, group_col: Optional[str]
) -> pl.Series:
    sub = df.select(
        [
            *([group_col] if group_col else []),
            pl.col(col).cast(pl.Float64, strict=False).alias("__y"),
            pl.col(covariate).cast(pl.Float64, strict=False).alias("__x"),
        ]
    ).with_row_index("__row_idx")

    out_arr = np.full(len(sub), np.nan, dtype=np.float64)

    if group_col:
        partitions = sub.partition_by(group_col, maintain_order=True)
    else:
        partitions = [sub]

    for part in partitions:
        idx = part["__row_idx"].to_numpy()
        y = part["__y"].to_numpy()
        x = part["__x"].to_numpy()
        out_arr[idx] = _ols_residuals_1d(y, x)

    return pl.Series(name=f"{col}{suffix_global}", values=out_arr, dtype=pl.Float64)


suffix_global = "_resid"


def main() -> None:
    global suffix_global
    ip, group_col, cols, suffix, covariate = _parse_args(sys.argv[1:])
    suffix_global = suffix

    if not cols:
        log_error("CRITICAL: No columns specified.")
        sys.exit(1)
    if not os.path.exists(ip) or os.path.getsize(ip) <= 12:
        log_error(f"CRITICAL: Input file missing or empty: {ip}")
        sys.exit(1)

    try:
        df = ensure_flat_dataframe(pl.read_parquet(ip))
    except Exception as e:
        log_error(f"CRITICAL: Parquet read failure: {e}")
        sys.exit(1)

    missing = [c for c in cols if c not in df.columns]
    if missing:
        log_error(f"CRITICAL: Columns missing from schema: {missing}")
        sys.exit(1)

    if covariate is not None and covariate not in df.columns:
        log_error(f"CRITICAL: Covariate column missing from schema: '{covariate}'")
        sys.exit(1)

    use_group = group_col.lower() not in {"none", "null", "false", ""} and group_col in df.columns
    active_group = group_col if use_group else None

    if covariate is not None:
        new_cols = [
            _compute_ols_residual_series(df, c, covariate, active_group) for c in cols
        ]
        out_df = df.with_columns(new_cols)
    else:
        exprs = []
        for c in cols:
            col_expr = pl.col(c).cast(pl.Float64, strict=False)
            mean_expr = col_expr.mean().over(active_group) if active_group else col_expr.mean()
            exprs.append((col_expr - mean_expr).alias(f"{c}{suffix}"))
        out_df = df.with_columns(exprs)

    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_residualized.parquet")
    out_df.write_parquet(out_file, compression="zstd")
    print(out_file)


if __name__ == "__main__":
    main()