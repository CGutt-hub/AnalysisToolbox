#!/usr/bin/env python3
"""Atomic Processor: Z-standardizes feature columns (globally or over a group column)."""
import os
import sys
from typing import List
import polars as pl


def log_error(msg: str) -> None:
    print(f"[zscore] ERROR: {msg}", file=sys.stderr)


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def _parse_args(argv: List[str]) -> tuple[str, str, List[str], str]:
    suffix = "_z"
    positional: List[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg.startswith("--suffix="):
            suffix = arg.split("=", 1)[1].strip()
        elif arg == "--suffix" and i + 1 < len(argv):
            suffix = argv[i + 1].strip()
            i += 1
        else:
            positional.append(arg)
        i += 1

    if len(positional) < 3:
        log_error("CRITICAL Usage: <input.parquet> <group_col|none> <cols_comma_str> [--suffix _z]")
        sys.exit(1)

    ip = positional[0]
    group_col = positional[1].strip(" '\"\\[]")
    cols = [c.strip(" '\"\\[]") for c in positional[2].split(",") if c.strip(" '\"\\[]")]
    return ip, group_col, cols, suffix


def main() -> None:
    ip, group_col, cols, suffix = _parse_args(sys.argv[1:])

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

    use_group = group_col.lower() not in {"none", "null", "false", ""} and group_col in df.columns

    exprs = []
    for c in cols:
        col_expr = pl.col(c).cast(pl.Float64, strict=False)
        mean_expr = col_expr.mean().over(group_col) if use_group else col_expr.mean()
        std_expr = col_expr.std().over(group_col) if use_group else col_expr.std()
        exprs.append(
            pl.when(std_expr > 1e-8)
            .then((col_expr - mean_expr) / std_expr)
            .otherwise(0.0)
            .alias(f"{c}{suffix}")
        )

    out_df = df.with_columns(exprs)
    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = os.path.join(os.getcwd(), f"{base}_zscored.parquet")
    out_df.write_parquet(out_file, compression="zstd")
    print(out_file)


if __name__ == "__main__":
    main()