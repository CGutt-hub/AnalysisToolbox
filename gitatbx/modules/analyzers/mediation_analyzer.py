#!/usr/bin/env python3
"""Generic, Fail-Fast Mediation, Path & Difference Analyzer (No Fallbacks)."""
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple
import numpy as np
import pandas as pd
import polars as pl
import statsmodels.formula.api as smf

BETWEEN_GROUP_VAR_THRESHOLD = 1e-8


def log_info(msg: str) -> None:
    print(f"[med] INFO: {msg}", flush=True)


def log_error(msg: str) -> None:
    print(f"[med] ERROR: {msg}", file=sys.stderr, flush=True)


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def get_strict_val(series: Any, key: Any, label: str) -> float:
    if key not in series.index:
        raise KeyError(f"Missing key {key!r} in {label}; available: {list(series.index)}")
    val = series[key]
    if isinstance(val, (int, float, np.number, str, bytes, bytearray)):
        fval = float(val)
    else:
        raise TypeError(f"Unsupported type {type(val).__name__} for {label}[{key!r}]: {val!r}")
    if not np.isfinite(fval):
        raise ValueError(f"Non-finite value for {label}[{key!r}]: {fval!r}")
    return fval


def _has_finite_bse(fit_res: Any) -> bool:
    if not hasattr(fit_res, "bse"):
        return False
    bse_arr = np.asarray(fit_res.bse, dtype=float)
    return bse_arr.size > 0 and bool(np.all(np.isfinite(bse_arr)))


def _between_group_var(pdf: pd.DataFrame, col: str, group_col: str) -> float:
    group_means = pdf.groupby(group_col, observed=True)[col].mean()
    if len(group_means) < 2:
        return 0.0
    val = float(group_means.var(ddof=1))
    if not np.isfinite(val):
        raise ValueError(f"Non-finite between-group variance for column {col!r}.")
    return val


def _strict_re_formula(re_mode: str, rhs_formula: str) -> Optional[str]:
    mode = re_mode.lower().strip()
    if mode == "intercept":
        return None
    if mode == "slopes":
        return f"~ {rhs_formula}"
    raise ValueError(f"Unsupported --re mode {re_mode!r}; expected 'intercept' or 'slopes'.")


def _fit_gaussian_lmm(model_obj: Any, formula: str) -> Any:
    errors: List[str] = []
    for method in ("lbfgs", "bfgs", "powell", "nm", "cg"):
        try:
            res = model_obj.fit(reml=True, maxiter=2000, method=method)
        except Exception as exc:
            errors.append(f"{method}: {exc}")
            continue
        converged = bool(getattr(res, "converged", False))
        finite_bse = _has_finite_bse(res)
        if converged and finite_bse:
            return res
        errors.append(f"{method}: converged={converged}, finite_bse={finite_bse}")
    raise RuntimeError(f"MixedLM failed to converge with finite SEs for '{formula}': {'; '.join(errors)}")


def _fit_regression_coef(
    pdf: pd.DataFrame,
    dv: str,
    rhs_terms: List[str],
    target_term: str,
    group_col: str,
    re_mode: str,
) -> float:
    rhs_formula = " + ".join(rhs_terms)
    formula = f"{dv} ~ {rhs_formula}"
    bg_var = _between_group_var(pdf, dv, group_col)

    if bg_var < BETWEEN_GROUP_VAR_THRESHOLD:
        res = smf.ols(formula, pdf).fit(cov_type="cluster", cov_kwds={"groups": pdf[group_col]})
        if not _has_finite_bse(res):
            raise RuntimeError(f"Cluster-OLS produced non-finite SEs for '{formula}'.")
        return get_strict_val(res.params, target_term, f"ols({formula}).params")

    re_form = _strict_re_formula(re_mode, rhs_formula)
    lmm_model = smf.mixedlm(formula, pdf, groups=pdf[group_col], re_formula=re_form)
    fit_res = _fit_gaussian_lmm(lmm_model, formula)
    return get_strict_val(fit_res.params, target_term, f"mixedlm({formula}).params")


def _fit_paths_mode(
    pdf: pd.DataFrame,
    x_var: str,
    m_var: str,
    y_var: str,
    group_col: str,
    re_mode: str,
) -> Dict[str, float]:
    c_total = _fit_regression_coef(pdf, y_var, [x_var], x_var, group_col, re_mode)
    path_a = _fit_regression_coef(pdf, m_var, [x_var], x_var, group_col, re_mode)
    path_b = _fit_regression_coef(pdf, y_var, [x_var, m_var], m_var, group_col, re_mode)
    ade = _fit_regression_coef(pdf, y_var, [x_var, m_var], x_var, group_col, re_mode)
    acme = path_a * path_b
    total = ade + acme
    return {
        "c_total": c_total,
        "path_a": path_a,
        "path_b": path_b,
        "ade": ade,
        "acme": acme,
        "total": total,
    }


def _fit_embodiment_div_mode(
    pdf: pd.DataFrame,
    x_var: str,
    m_var: str,
    y_var: str,
    div_signed_col: str,
    div_abs_col: str,
    group_col: str,
    re_mode: str,
) -> Dict[str, float]:
    path_a = _fit_regression_coef(pdf, m_var, [div_signed_col], div_signed_col, group_col, re_mode)
    abs_div_slope = _fit_regression_coef(pdf, m_var, [div_abs_col], div_abs_col, group_col, re_mode)
    ade = _fit_regression_coef(pdf, div_signed_col, [m_var], m_var, group_col, re_mode)
    path_b = _fit_regression_coef(pdf, y_var, [x_var, m_var], m_var, group_col, re_mode)
    c_total = _fit_regression_coef(pdf, div_signed_col, [x_var], x_var, group_col, re_mode)
    acme = path_a * path_b
    total = ade + acme
    return {
        "path_a": path_a,
        "abs_div_slope": abs_div_slope,
        "ade": ade,
        "path_b": path_b,
        "c_total": c_total,
        "acme": acme,
        "total": total,
    }


def _prepare_divergence_cols(
    pdf: pd.DataFrame, x_var: str, y_var: str, y_mode: str
) -> Tuple[pd.DataFrame, str, str, str]:
    diff_arr = pdf[y_var].to_numpy(dtype=float) - pdf[x_var].to_numpy(dtype=float)
    signed_col = f"{y_var}_minus_{x_var}"
    abs_col = f"abs_{y_var}_minus_{x_var}"
    out = pdf.copy()
    out[signed_col] = diff_arr
    out[abs_col] = np.abs(diff_arr)

    mode = y_mode.lower().strip()
    if mode == "raw":
        return out, y_var, signed_col, abs_col
    if mode == "signed_div":
        return out, signed_col, signed_col, abs_col
    if mode == "abs_div":
        return out, abs_col, signed_col, abs_col
    raise ValueError(f"Unsupported --y-mode {y_mode!r}; expected 'raw', 'signed_div', or 'abs_div'.")


def _boot_stats(point_est: float, samples: np.ndarray) -> Tuple[float, float, float, float]:
    if samples.size < 10 or not np.all(np.isfinite(samples)) or not np.isfinite(point_est):
        raise ValueError("Invalid or non-finite bootstrap samples encountered.")

    se = float(np.std(samples, ddof=1))
    ci_low = float(np.percentile(samples, 2.5))
    ci_high = float(np.percentile(samples, 97.5))

    centered = samples - float(np.mean(samples))
    if se <= 1e-12:
        p_val = 0.0 if abs(point_est) > 1e-12 else 1.0
    else:
        tail = float(np.mean(np.abs(centered) >= abs(point_est)))
        p_val = max(1.0 / (samples.size + 1.0), min(1.0, tail))

    return se, ci_low, ci_high, p_val


def _parse_flag_int(args: List[str], flag_name: str, default: int) -> int:
    for i, a in enumerate(args):
        if a.startswith(f"{flag_name}="):
            return int(a.split("=", 1)[1])
        if a == flag_name and i + 1 < len(args):
            return int(args[i + 1])
    return default


def _parse_flag_str(args: List[str], flag_name: str, default: str) -> str:
    for i, a in enumerate(args):
        if a.startswith(f"{flag_name}="):
            return a.split("=", 1)[1]
        if a == flag_name and i + 1 < len(args):
            return args[i + 1]
    return default


def run_mediation(
    files: List[str],
    x_var: str,
    m_var: str,
    y_var: str,
    group_col: str,
    re_mode: str = "intercept",
    n_boot: int = 300,
    seed: int = 42,
    y_mode: str = "raw",
    mode: str = "paths",
) -> str:
    if n_boot < 10:
        log_error(f"CRITICAL: --n-boot must be >= 10, got {n_boot}.")
        sys.exit(1)

    run_mode = mode.lower().strip()
    if run_mode not in {"paths", "embodiment_div"}:
        log_error(f"CRITICAL: Unsupported --mode {mode!r}; expected 'paths' or 'embodiment_div'.")
        sys.exit(1)

    dfs = []
    for f in files:
        if os.path.exists(f) and os.path.getsize(f) > 12:
            try:
                dfs.append(ensure_flat_dataframe(pl.read_parquet(f)))
            except Exception as e:
                log_error(f"CRITICAL: Could not read parquet file {f}: {e}")
                sys.exit(1)
        else:
            log_error(f"CRITICAL: Input file not found or empty: {f}")
            sys.exit(1)

    df = pl.concat(dfs, how="diagonal_relaxed") if len(dfs) > 1 else dfs[0]

    needed_cols = list(dict.fromkeys([group_col, x_var, m_var, y_var]))
    missing = [c for c in needed_cols if c not in df.columns]
    if missing:
        log_error(f"CRITICAL: Missing required columns {missing} in dataset.")
        sys.exit(1)

    pdf = df.select(needed_cols).to_pandas().dropna()

    try:
        pdf, effective_y, signed_col, abs_col = _prepare_divergence_cols(
            pdf, x_var=x_var, y_var=y_var, y_mode=y_mode
        )
    except Exception as e:
        log_error(f"CRITICAL: Invalid --y-mode configuration: {e}")
        sys.exit(1)

    n_groups = int(pdf[group_col].nunique()) if len(pdf) > 0 else 0
    if len(pdf) < 10 or n_groups < 2:
        log_error(f"CRITICAL: Insufficient valid rows ({len(pdf)}) or groups ({n_groups}).")
        sys.exit(1)

    check_cols = [x_var, m_var, y_var, effective_y] + (
        [signed_col, abs_col] if run_mode == "embodiment_div" else []
    )
    for col in dict.fromkeys(check_cols):
        if pd.api.types.is_numeric_dtype(pdf[col].dtype):
            if float(np.std(pdf[col].to_numpy(dtype=float), ddof=1)) <= 1e-12:
                log_error(f"CRITICAL: Column '{col}' has zero variance across valid rows.")
                sys.exit(1)

    def _eval_once(sub_pdf: pd.DataFrame) -> Dict[str, float]:
        if run_mode == "embodiment_div":
            return _fit_embodiment_div_mode(
                pdf=sub_pdf,
                x_var=x_var,
                m_var=m_var,
                y_var=y_var,
                div_signed_col=signed_col,
                div_abs_col=abs_col,
                group_col=group_col,
                re_mode=re_mode,
            )
        return _fit_paths_mode(
            pdf=sub_pdf,
            x_var=x_var,
            m_var=m_var,
            y_var=effective_y,
            group_col=group_col,
            re_mode=re_mode,
        )

    try:
        point_est = _eval_once(pdf)
        if not all(np.isfinite(v) for v in point_est.values()):
            raise ValueError(f"Non-finite point estimates: {point_est}")

        rng = np.random.default_rng(seed)
        unique_groups = pdf[group_col].unique()
        group_frames = {g: pdf.loc[pdf[group_col] == g] for g in unique_groups}
        boot_samples: Dict[str, List[float]] = {k: [] for k in point_est}

        for _ in range(n_boot):
            sampled_ids = rng.choice(unique_groups, size=len(unique_groups), replace=True)
            boot_pdf = pd.concat(
                [group_frames[gid].assign(**{group_col: f"boot_{i}"}) for i, gid in enumerate(sampled_ids)],
                ignore_index=True,
            )
            b_res = _eval_once(boot_pdf)
            for k in point_est:
                val = b_res[k]
                if not np.isfinite(val):
                    raise ValueError(f"Non-finite bootstrap value for {k!r}: {val!r}")
                boot_samples[k].append(val)

        if run_mode == "embodiment_div":
            effect_meta = [
                ("path_a", f"{m_var} ~ {signed_col}"),
                ("abs_div_slope", f"{m_var} ~ {abs_col}"),
                ("ade", f"{signed_col} ~ {m_var}"),
                ("path_b", f"{y_var} ~ {x_var} + {m_var} ({m_var})"),
                ("c_total", f"{signed_col} ~ {x_var}"),
                ("acme", f"product ({x_var}, {m_var}, {y_var})"),
                ("total", f"summed ({x_var}, {m_var}, {y_var})"),
            ]
        else:
            effect_meta = [
                ("c_total", f"{effective_y} ~ {x_var}"),
                ("path_a", f"{m_var} ~ {x_var}"),
                ("path_b", f"{effective_y} ~ {x_var} + {m_var} ({m_var})"),
                ("ade", f"{effective_y} ~ {x_var} + {m_var} ({x_var})"),
                ("acme", f"indirect ({x_var} -> {m_var} -> {effective_y})"),
                ("total", f"summed ({x_var} -> {effective_y})"),
            ]

        summary_records: List[Dict[str, Any]] = []
        for eff_key, eff_desc in effect_meta:
            est_val = point_est[eff_key]
            se_val, ci_low, ci_high, p_val = _boot_stats(
                est_val, np.asarray(boot_samples[eff_key], dtype=float)
            )
            sig_str = (
                "***" if p_val < 0.001 else "**" if p_val < 0.01 else "*" if p_val < 0.05 else "ns"
            )
            summary_records.append(
                {
                    "outcome": effective_y,
                    "mode": run_mode,
                    "y_mode": y_mode,
                    "effect": eff_key,
                    "term": eff_key,
                    "description": eff_desc,
                    "coef": round(est_val, 4),
                    "std_err": round(se_val, 4),
                    "ci_low": round(ci_low, 4),
                    "ci_high": round(ci_high, 4),
                    "p_val": round(p_val, 4),
                    "sig": sig_str,
                    "estimator": "cluster_boot_lmm",
                }
            )
    except Exception as e:
        log_error(f"CRITICAL: Mediation estimation failed: {e}")
        sys.exit(1)

    out_pdf = pdf.copy()
    out_pdf["med_mode"] = run_mode
    out_pdf["med_y_mode"] = y_mode
    for k, v in point_est.items():
        out_pdf[f"med_{k}_est"] = v

    base = os.path.splitext(os.path.basename(files[0]))[0]
    x_slug = re.sub(r"[^a-zA-Z0-9_]+", "_", x_var).strip("_")[:25]
    m_slug = re.sub(r"[^a-zA-Z0-9_]+", "_", m_var).strip("_")[:25]
    y_slug = re.sub(r"[^a-zA-Z0-9_]+", "_", effective_y).strip("_")[:25]

    summary_path = os.path.join(os.getcwd(), f"{base}_med_{x_slug}_{m_slug}_{y_slug}_summary.parquet")
    pl.DataFrame(summary_records).write_parquet(summary_path, compression="gzip")

    out_path = os.path.join(os.getcwd(), f"{base}_med_{x_slug}_{m_slug}_{y_slug}.parquet")
    pl.from_pandas(out_pdf).write_parquet(out_path, compression="gzip")

    log_info(f"Saved mediation summary to: {summary_path}")
    log_info(f"Saved row-level mediation data to: {out_path}")
    print(out_path, flush=True)
    return out_path


if __name__ == "__main__":
    raw_args = sys.argv[1:]
    files = [a for a in raw_args if os.path.isfile(a) and a.endswith(".parquet")]
    re_mode = _parse_flag_str(raw_args, "--re", "intercept")
    y_mode = _parse_flag_str(raw_args, "--y-mode", "raw")
    mode = _parse_flag_str(raw_args, "--mode", "paths")
    n_boot = _parse_flag_int(raw_args, "--n-boot", 300)
    seed = _parse_flag_int(raw_args, "--seed", 42)

    flags_with_values = {"--re", "--y-mode", "--mode", "--n-boot", "--seed"}
    skip_next = False
    terms: List[str] = []
    for a in raw_args:
        if skip_next:
            skip_next = False
            continue
        if a in flags_with_values:
            skip_next = True
            continue
        if any(a.startswith(f"{fn}=") for fn in flags_with_values):
            continue
        if os.path.isfile(a) and a.endswith(".parquet"):
            continue
        terms.append(a.strip(" '\"\\"))

    if len(files) != 1 or len(terms) < 4:
        log_error(
            "CRITICAL: Required parameters: <input.parquet> <x_var> <m_var> <y_var> <group_col> "
            "[--re intercept|slopes] [--mode paths|embodiment_div] [--y-mode raw|signed_div|abs_div] "
            "[--n-boot INT] [--seed INT]"
        )
        sys.exit(1)

    run_mediation(
        files=files,
        x_var=terms[0],
        m_var=terms[1],
        y_var=terms[2],
        group_col=terms[3],
        re_mode=re_mode,
        n_boot=n_boot,
        seed=seed,
        y_mode=y_mode,
        mode=mode,
    )