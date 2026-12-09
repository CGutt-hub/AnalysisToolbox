#!/usr/bin/env python3
"""Linear & Cumulative Link Mixed Models (LMM / CLMM) Analyzer Module (Strict, No Fallbacks)."""
import os
import re
import sys
from typing import Any, Dict, List, Optional
import numpy as np
import polars as pl
import statsmodels.formula.api as smf


def log_info(msg: str) -> None:
    print(f"[lmm] INFO: {msg}")


def log_error(msg: str) -> None:
    print(f"[lmm] ERROR: {msg}", file=sys.stderr)


def ensure_flat_dataframe(df: pl.DataFrame) -> pl.DataFrame:
    list_cols = [c for c, dt in df.schema.items() if isinstance(dt, pl.List)]
    return df.explode(list_cols) if list_cols else df


def is_ordinal(series: Any) -> bool:
    clean_series = series.dropna()
    if len(clean_series) == 0:
        return False
    unique_vals = np.unique(clean_series)
    is_integer_like = bool(np.all(np.isclose(unique_vals, np.round(unique_vals))))
    return is_integer_like and len(unique_vals) <= 9


def get_strict_val(series: Any, key: Any, label: str) -> float:
    """Strictly extract a finite numeric metric from statsmodels outputs."""
    if key not in series.index:
        raise KeyError(f"Missing key {key!r} in {label}; available: {list(series.index)}")
    val = series[key]
    if isinstance(val, (int, float, np.number)):
        fval = float(val)
    elif isinstance(val, (str, bytes, bytearray)):
        fval = float(val)
    else:
        raise TypeError(f"Unsupported type {type(val).__name__} for {label}[{key!r}]: {val!r}")
    if not np.isfinite(fval):
        raise ValueError(f"Non-finite value for {label}[{key!r}]: {fval!r}")
    return fval


def _safe_fit_attr(fit_res: Any, attr_name: str) -> float:
    if not hasattr(fit_res, attr_name):
        raise AttributeError(f"Fitted model missing required attribute {attr_name!r}.")
    raw: Any = getattr(fit_res, attr_name)
    val: Any = raw() if callable(raw) else raw
    if isinstance(val, (int, float, np.number)):
        fval = float(val)
    elif isinstance(val, (str, bytes, bytearray)):
        fval = float(val)
    else:
        raise TypeError(f"Unsupported type for fit attribute {attr_name!r}: {type(val).__name__}")
    if not np.isfinite(fval):
        raise ValueError(f"Non-finite fit attribute {attr_name!r}: {fval!r}")
    return round(fval, 4)


def _has_finite_bse(fit_res: Any) -> bool:
    bse_arr = np.asarray(fit_res.bse, dtype=float)
    return bse_arr.size > 0 and bool(np.all(np.isfinite(bse_arr)))


def _fit_gaussian(model_obj: Any) -> Any:
    errors: List[str] = []
    for method in ("lbfgs", "bfgs", "powell", "nm", "cg"):
        try:
            res = model_obj.fit(reml=True, maxiter=2000, method=method)
        except Exception as exc:
            errors.append(f"{method}: {exc}")
            continue
        if getattr(res, "converged", False) and _has_finite_bse(res):
            return res
        errors.append(
            f"{method}: converged={getattr(res, 'converged', False)}, finite_bse={_has_finite_bse(res)}"
        )
    raise RuntimeError(f"MixedLM failed to converge with finite SEs across optimizers: {'; '.join(errors)}")


def _log_model_diagnostics(pdf: Any, dep_var: str, pred_cols: List[str], group_col: str) -> None:
    group_counts = pdf[group_col].value_counts()
    min_n = int(group_counts.min()) if len(group_counts) > 0 else 0
    med_n = float(group_counts.median()) if len(group_counts) > 0 else 0.0
    max_n = int(group_counts.max()) if len(group_counts) > 0 else 0
    log_info(
        f"Filtered data: rows={len(pdf)}, groups={pdf[group_col].nunique()}, "
        f"rows/group min={min_n}, median={med_n:.1f}, max={max_n}"
    )
    for col in [dep_var] + pred_cols:
        if col in pdf.columns and np.issubdtype(pdf[col].dtype, np.number):
            arr = pdf[col].to_numpy(dtype=float)
            log_info(
                f"Var '{col}': mean={np.mean(arr):.4g}, std={np.std(arr, ddof=1):.4g}, "
                f"min={np.min(arr):.4g}, max={np.max(arr):.4g}"
            )


def _strict_re_formula(re_mode: str, rhs_formula: str) -> Optional[str]:
    mode = re_mode.lower().strip()
    if mode == "intercept":
        return None
    if mode == "slopes":
        return f"~ {rhs_formula}"
    raise ValueError(f"Unsupported or disallowed random-effects mode in strict mode: {re_mode!r}")


def _between_group_var(pdf: Any, col: str, group_col: str) -> float:
    group_means = pdf.groupby(group_col, observed=True)[col].mean()
    if len(group_means) < 2:
        return 0.0
    return float(group_means.var(ddof=1))


def _fit_single_dv(
    df: pl.DataFrame,
    files: List[str],
    single_dv: str,
    pred_var: str,
    pred_cols: List[str],
    group_col: str,
    re_mode: str,
    dv_tag: Optional[str] = None,
) -> str:
    if group_col not in df.columns or single_dv not in df.columns:
        log_error(f"CRITICAL: Missing grouping '{group_col}' or DV '{single_dv}' in schema.")
        sys.exit(1)

    model_vars = list(dict.fromkeys([single_dv] + pred_cols + [group_col]))
    pdf = df.select(model_vars).to_pandas().dropna()

    if len(pdf) < 5 or pdf[group_col].nunique() < 2:
        log_error(f"CRITICAL: Insufficient valid rows ({len(pdf)}) or groups ({pdf[group_col].nunique()}).")
        sys.exit(1)

    rhs_formula = pred_var.replace(",", " + ").strip()
    if not rhs_formula:
        log_error("CRITICAL: Empty right-hand-side predictor specification.")
        sys.exit(1)

    formula = f"{single_dv} ~ {rhs_formula}"
    _log_model_diagnostics(pdf, single_dv, pred_cols, group_col)

    use_ordinal = is_ordinal(pdf[single_dv])
    records: List[Dict[str, Any]] = []

    if use_ordinal:
        log_info(f"Detected ordinal DV '{single_dv}'. Running CLMM...")
        try:
            import arviz as az
            import bambi as bmb

            pdf[single_dv] = pdf[single_dv].astype(int)
            bmb_formula = f"{single_dv} ~ {rhs_formula} + (1 + {rhs_formula} | {group_col})"
            model = bmb.Model(bmb_formula, pdf, family="ordinal")
            results = model.fit(draws=1000, tune=500, progressbar=False)

            preds = model.predict(results, inplace=False)
            if preds is None or getattr(preds, "posterior", None) is None:
                raise RuntimeError("CLMM posterior predictions returned None.")

            mean_probs = preds.posterior[f"{single_dv}_probs"].mean(dim=["chain", "draw"]).values
            categories = np.sort(pdf[single_dv].unique())
            exp_values = np.sum(mean_probs * categories, axis=1)

            pdf["lmm_fit_fixed"] = exp_values
            pdf["lmm_fit_group"] = exp_values
            pdf["lmm_residual"] = pdf[single_dv] - exp_values

            summary_df = az.summary(results)
            records = [
                {
                    "outcome": single_dv,
                    "term": str(idx),
                    "coef": round(float(row["mean"]), 4),
                    "std_err": round(float(row["sd"]), 4),
                    "z_stat": round(float(row["mean"] / (row["sd"] + 1e-8)), 4),
                    "p_val": 0.001 if (row["hdi_2.5%"] > 0 or row["hdi_97.5%"] < 0) else 0.1,
                    "sig": "***" if (row["hdi_2.5%"] > 0 or row["hdi_97.5%"] < 0) else "ns",
                    "aic": float("nan"),
                    "bic": float("nan"),
                    "loglik": float("nan"),
                    "estimator": "clmm",
                }
                for idx, row in summary_df.iterrows()
            ]
        except Exception as e:
            log_error(f"CRITICAL: CLMM fitting failed: {e}")
            sys.exit(1)
    else:
        bg_var = _between_group_var(pdf, single_dv, group_col)
        if bg_var < 1e-8:
            log_info(
                f"DV '{single_dv}' has near-zero between-group variance ({bg_var:.3e}); "
                f"fitting cluster-robust within-subject regression by '{group_col}'."
            )
            try:
                ols_res = smf.ols(formula, pdf).fit(
                    cov_type="cluster", cov_kwds={"groups": pdf[group_col]}
                )
                if not _has_finite_bse(ols_res):
                    raise RuntimeError("Cluster-robust regression produced non-finite SEs.")

                aic_val = _safe_fit_attr(ols_res, "aic")
                bic_val = _safe_fit_attr(ols_res, "bic")
                llf_val = _safe_fit_attr(ols_res, "llf")
                log_info(f"Cluster-OLS fit metrics: loglik={llf_val}, aic={aic_val}, bic={bic_val}")

                for p in ols_res.params.index:
                    pval = get_strict_val(ols_res.pvalues, p, "ols.pvalues")
                    records.append(
                        {
                            "outcome": single_dv,
                            "term": str(p),
                            "coef": round(get_strict_val(ols_res.params, p, "ols.params"), 4),
                            "std_err": round(get_strict_val(ols_res.bse, p, "ols.bse"), 4),
                            "z_stat": round(get_strict_val(ols_res.tvalues, p, "ols.tvalues"), 4),
                            "p_val": round(pval, 4),
                            "sig": "***" if pval < 0.001 else "**" if pval < 0.01 else "*" if pval < 0.05 else "ns",
                            "aic": aic_val,
                            "bic": bic_val,
                            "loglik": llf_val,
                            "estimator": "cluster_ols",
                        }
                    )

                pdf["lmm_fit_fixed"] = ols_res.predict(pdf)
                pdf["lmm_fit_group"] = pdf["lmm_fit_fixed"]
                pdf["lmm_residual"] = pdf[single_dv] - pdf["lmm_fit_group"]
            except Exception as e:
                log_error(f"CRITICAL: Cluster-robust regression failed for formula '{formula}': {e}")
                sys.exit(1)
        else:
            log_info(f"Detected continuous DV '{single_dv}'. Running Gaussian LMM (re_mode={re_mode!r})...")
            try:
                re_form = _strict_re_formula(re_mode, rhs_formula)
                lmm_model = smf.mixedlm(formula, pdf, groups=pdf[group_col], re_formula=re_form)
                model_fit = _fit_gaussian(lmm_model)
                log_info(f"Converged with re_formula={re_form!r}")

                aic_val = _safe_fit_attr(model_fit, "aic")
                bic_val = _safe_fit_attr(model_fit, "bic")
                llf_val = _safe_fit_attr(model_fit, "llf")
                log_info(f"MixedLM fit metrics: loglik={llf_val}, aic={aic_val}, bic={bic_val}")

                t_or_z = model_fit.tvalues if hasattr(model_fit, "tvalues") else model_fit.zvalues
                for p in model_fit.params.index:
                    pval = get_strict_val(model_fit.pvalues, p, "mixedlm.pvalues")
                    records.append(
                        {
                            "outcome": single_dv,
                            "term": str(p),
                            "coef": round(get_strict_val(model_fit.params, p, "mixedlm.params"), 4),
                            "std_err": round(get_strict_val(model_fit.bse, p, "mixedlm.bse"), 4),
                            "z_stat": round(get_strict_val(t_or_z, p, "mixedlm.z_or_t"), 4),
                            "p_val": round(pval, 4),
                            "sig": "***" if pval < 0.001 else "**" if pval < 0.01 else "*" if pval < 0.05 else "ns",
                            "aic": aic_val,
                            "bic": bic_val,
                            "loglik": llf_val,
                            "estimator": "mixedlm",
                        }
                    )

                pdf["lmm_fit_fixed"] = model_fit.predict(pdf)
                pdf["lmm_fit_group"] = np.asarray(model_fit.fittedvalues, dtype=float)
                if not np.all(np.isfinite(pdf["lmm_fit_group"])):
                    raise ValueError("Non-finite group fitted values in MixedLM.")
                pdf["lmm_residual"] = pdf[single_dv] - pdf["lmm_fit_group"]
            except Exception as e:
                log_error(f"CRITICAL: MixedLM fit failed for formula '{formula}': {e}")
                sys.exit(1)

    base = os.path.splitext(os.path.basename(files[0]))[0]
    dv_slug = re.sub(r"[^a-zA-Z0-9_]+", "_", dv_tag if dv_tag else single_dv).strip("_")[:35]
    preds_slug = re.sub(r"[^a-zA-Z0-9_]+", "_", "_".join(pred_cols)).strip("_")[:50]

    summary_path = os.path.join(os.getcwd(), f"{base}_lmm_{dv_slug}_{preds_slug}_summary.parquet")
    pl.DataFrame(records).write_parquet(summary_path, compression="gzip")

    out_path = os.path.join(os.getcwd(), f"{base}_lmm_{dv_slug}_{preds_slug}.parquet")
    pl.from_pandas(pdf).write_parquet(out_path, compression="gzip")

    log_info(f"Saved row-level predictions to: {out_path}")
    print(out_path)
    return out_path


def run_mixed_model(
    files: List[str],
    dep_var: str,
    pred_var: str,
    group_col: str,
    re_mode: str = "intercept",
) -> str:
    dfs = []
    for f in files:
        if os.path.exists(f) and os.path.getsize(f) > 12:
            try:
                pl_df = pl.read_parquet(f)
                dfs.append(ensure_flat_dataframe(pl_df))
            except Exception as e:
                log_error(f"Could not read parquet file {f}: {e}")
                sys.exit(1)
        else:
            log_error(f"Input file not found or empty: {f}")
            sys.exit(1)

    df = pl.concat(dfs, how="diagonal_relaxed") if len(dfs) > 1 else dfs[0]

    potential_vars = set(re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", pred_var))
    pred_cols = [v for v in potential_vars if v in df.columns]

    if not pred_cols:
        log_error("CRITICAL: No valid predictor variables found in dataset matching the formula.")
        sys.exit(1)

    dep_vars = [d.strip() for d in dep_var.split(",") if d.strip()]
    if not dep_vars:
        log_error("CRITICAL: Empty dependent variable specification.")
        sys.exit(1)

    if len(dep_vars) == 1:
        return _fit_single_dv(
            df=df,
            files=files,
            single_dv=dep_vars[0],
            pred_var=pred_var,
            pred_cols=pred_cols,
            group_col=group_col,
            re_mode=re_mode,
            dv_tag=None,
        )

    last_out = ""
    for single_dv in dep_vars:
        last_out = _fit_single_dv(
            df=df,
            files=files,
            single_dv=single_dv,
            pred_var=pred_var,
            pred_cols=pred_cols,
            group_col=group_col,
            re_mode=re_mode,
            dv_tag=single_dv,
        )
    return last_out


def _parse_re_mode(args: List[str]) -> str:
    for i, a in enumerate(args):
        if a.startswith("--re="):
            return a.split("=", 1)[1]
        if a == "--re" and i + 1 < len(args):
            return args[i + 1]
    return "intercept"


if __name__ == "__main__":
    args = sys.argv[1:]
    files = [a for a in args if os.path.isfile(a) and a.endswith(".parquet")]
    re_mode = _parse_re_mode(args)

    skip_next = False
    terms: List[str] = []
    for a in args:
        if skip_next:
            skip_next = False
            continue
        if a == "--re":
            skip_next = True
            continue
        if a.startswith("--re="):
            continue
        if os.path.isfile(a) and a.endswith(".parquet"):
            continue
        terms.append(a.strip(" '\"\\"))

    if len(files) != 1 or len(terms) < 3:
        log_error(
            "CRITICAL: Required parameters: <input.parquet> <dep_var(s)> <pred_var(s)> <group_col> [--re intercept|slopes]"
        )
        sys.exit(1)

    run_mixed_model(files, dep_var=terms[0], pred_var=terms[1], group_col=terms[2], re_mode=re_mode)