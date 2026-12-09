"""T-Test Analyzer — Independent, paired, Welch's, and one-sample t-tests on epoched data."""
import os
import sys
import numpy as np
import polars as pl
from scipy.stats import ttest_1samp, ttest_ind, ttest_rel

_META = {'condition', 'epoch_id', 'time', 'sfreq', 'id'}


def _fl(v: object) -> float:
    return float(f"{v}")


def _sig(p: float) -> str:
    if p < 0.001:
        return "***"
    elif p < 0.01:
        return "**"
    elif p < 0.05:
        return "*"
    return "ns"


def ttest_analyze(
    ip: str,
    test_type: str = 'independent',
    equal_var: bool = True,
    transform: str | None = None,
    cols: str | list[str] | None = None,
) -> str:
    if not os.path.exists(ip):
        print(f"[ttest] ERROR: File not found: {ip}")
        sys.exit(1)

    print(f"[ttest] T-test ({test_type}): {ip}")
    df = pl.read_parquet(ip)

    all_num_cols = [c for c in df.columns if c not in _META and df[c].dtype.is_numeric()]

    target_cols: list[str] = []
    if cols:
        raw_cols = cols if isinstance(cols, list) else [c.strip(" '\"\\") for c in str(cols).split(',') if c.strip(" '\"\\")]
        missing_requested: list[str] = []
        for c in raw_cols:
            if c == 'all' and c not in df.columns:
                target_cols.extend(all_num_cols)
            elif c in df.columns and c not in _META and df[c].dtype.is_numeric():
                target_cols.append(c)
            else:
                missing_requested.append(c)

        if missing_requested and not target_cols:
            print(
                f"[ttest] ERROR: Requested column(s) {missing_requested} not found as numeric non-meta columns in {ip}. "
                f"Available numeric columns: {all_num_cols}"
            )
            sys.exit(1)

        seen: set[str] = set()
        target_cols = [x for x in target_cols if not (x in seen or seen.add(x))]
    else:
        target_cols = all_num_cols

    if test_type == 'one_sample':
        return _one_sample_ttest(df, ip, transform, target_cols)

    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = f"{base}_ttest.parquet"

    if 'condition' not in df.columns:
        print(f"[ttest] WARNING: Required column 'condition' missing from dataset {ip}. Generating empty output parquet.")
        pl.DataFrame([], schema={'channel': pl.String, 'condition_a': pl.String, 'condition_b': pl.String, 'test_type': pl.String, 't': pl.Float64, 'p': pl.Float64, 'cohens_d': pl.Float64, 'sig': pl.String}).write_parquet(out_file, compression='gzip')
        print(out_file)
        return out_file

    conditions = sorted(df['condition'].unique().to_list())
    if len(conditions) != 2:
        print(f"[ttest] WARNING: Exactly 2 conditions required, got {len(conditions)}: {conditions}. Generating empty output parquet.")
        pl.DataFrame([], schema={'channel': pl.String, 'condition_a': pl.String, 'condition_b': pl.String, 'test_type': pl.String, 't': pl.Float64, 'p': pl.Float64, 'cohens_d': pl.Float64, 'sig': pl.String}).write_parquet(out_file, compression='gzip')
        print(out_file)
        return out_file

    if not target_cols:
        print("[ttest] WARNING: No matching numeric channel columns found.")
        pl.DataFrame([], schema={'channel': pl.String, 'condition_a': pl.String, 'condition_b': pl.String, 'test_type': pl.String, 't': pl.Float64, 'p': pl.Float64, 'cohens_d': pl.Float64, 'sig': pl.String}).write_parquet(out_file, compression='gzip')
        print(out_file)
        return out_file

    cond_a, cond_b = conditions
    df_a = df.filter(pl.col('condition') == cond_a)
    df_b = df.filter(pl.col('condition') == cond_b)

    results = []
    for ch in target_cols:
        a_raw = df_a[ch].drop_nulls().to_numpy()
        b_raw = df_b[ch].drop_nulls().to_numpy()
        a = a_raw[~np.isnan(a_raw)]
        b = b_raw[~np.isnan(b_raw)]

        if len(a) < 2 or len(b) < 2:
            continue

        if test_type == 'paired':
            n = min(len(a), len(b))
            res = ttest_rel(a[:n], b[:n])
        elif test_type == 'welch':
            res = ttest_ind(a, b, equal_var=False)
        else:
            res = ttest_ind(a, b, equal_var=equal_var)

        t_stat = _fl(res[0])
        p_val = _fl(res[1])

        pooled_std = float(np.sqrt((np.var(a, ddof=1) + np.var(b, ddof=1)) / 2))
        d = float((np.mean(a) - np.mean(b)) / pooled_std) if pooled_std > 0 else 0.0

        results.append({
            'channel': ch, 'condition_a': cond_a, 'condition_b': cond_b,
            'test_type': test_type, 't': round(t_stat, 4),
            'p': round(p_val, 5), 'cohens_d': round(d, 4),
            'sig': _sig(p_val),
        })

    result_df = pl.DataFrame(results) if results else pl.DataFrame([], schema={'channel': pl.String, 'condition_a': pl.String, 'condition_b': pl.String, 'test_type': pl.String, 't': pl.Float64, 'p': pl.Float64, 'cohens_d': pl.Float64, 'sig': pl.String})
    result_df.write_parquet(out_file, compression='gzip')

    sig_count = sum(1 for r in results if r['p'] < 0.05) if results else 0
    print(f"[ttest] Processed {len(results)} channels, {sig_count} significant")
    print(out_file)
    return out_file


def _one_sample_ttest(
    df: pl.DataFrame,
    ip: str,
    transform: str | None = None,
    target_cols: list[str] | None = None,
) -> str:
    num_cols = target_cols if target_cols is not None else [c for c in df.columns if c not in _META and df[c].dtype.is_numeric()]
    base = os.path.splitext(os.path.basename(ip))[0]
    out_file = f"{base}_ttest.parquet"

    if not num_cols:
        print("[ttest] WARNING: No numeric channel columns found")
        pl.DataFrame([], schema={'channel': pl.String, 'test_type': pl.String, 't': pl.Float64, 'p': pl.Float64, 'transform': pl.String, 'sig': pl.String}).write_parquet(out_file, compression='gzip')
        print(out_file)
        return out_file

    results = []
    for ch in num_cols:
        data_raw = df[ch].drop_nulls().to_numpy()
        data = data_raw[~np.isnan(data_raw)]

        if len(data) < 2:
            continue

        if transform == "abs":
            data = np.abs(data)
        elif transform == "fisher_z":
            if np.any(np.abs(data) > 1.0 + 1e-9):
                print(
                    f"[ttest] ERROR: fisher_z transform requires correlation values in [-1, 1], "
                    f"but column '{ch}' in {ip} has range [{float(np.min(data)):.4g}, {float(np.max(data)):.4g}]."
                )
                sys.exit(1)
            data = np.clip(data, -0.999999, 0.999999)
            data = 0.5 * np.log((1 + data) / (1 - data))

        res = ttest_1samp(data, popmean=0)
        t_stat = _fl(res[0])
        p_val = _fl(res[1])
        if not (np.isfinite(t_stat) and np.isfinite(p_val)):
            continue

        results.append({
            'channel': ch, 'test_type': 'one_sample', 't': round(t_stat, 4),
            'p': round(p_val, 5), 'transform': transform or 'none', 'sig': _sig(p_val),
        })

    result_df = pl.DataFrame(results) if results else pl.DataFrame([], schema={'channel': pl.String, 'test_type': pl.String, 't': pl.Float64, 'p': pl.Float64, 'transform': pl.String, 'sig': pl.String})
    result_df.write_parquet(out_file, compression='gzip')

    sig_count = sum(1 for r in results if r['p'] < 0.05) if results else 0
    print(f"[ttest] Processed {len(results)} channels, {sig_count} significant")
    print(out_file)
    return out_file


if __name__ == '__main__':
    args = sys.argv[1:]
    if not args:
        print('Usage: ttest_analyzer.py <input.parquet> [cols] [test_type] [--transform abs|fisher_z] [--equal_var true|false]')
        sys.exit(1)

    ip = args[0]
    test_type = 'independent'
    equal_var = True
    transform = None
    cols = None

    valid_test_types = {'independent', 'welch', 'paired', 'one_sample'}

    i = 1
    while i < len(args):
        arg = args[i]
        if arg in ('--transform', '-t') and i + 1 < len(args):
            transform = args[i + 1]
            i += 2
        elif arg in ('--equal_var', '--equal-var') and i + 1 < len(args):
            equal_var = args[i + 1].lower() not in ('0', 'false', 'no')
            i += 2
        elif arg in ('--test_type', '--test-type') and i + 1 < len(args):
            test_type = args[i + 1].lower()
            i += 2
        elif arg.lower() in valid_test_types:
            test_type = arg.lower()
            i += 1
        elif arg.lower() in ('true', 'false', '1', '0') and equal_var is True:
            equal_var = arg.lower() not in ('0', 'false', 'no')
            i += 1
        elif arg in ('abs', 'fisher_z'):
            transform = arg
            i += 1
        else:
            if cols is None:
                cols = arg
            i += 1

    ttest_analyze(ip, test_type=test_type, equal_var=equal_var, transform=transform, cols=cols)