#!/usr/bin/env python3
"""Maturity-level-5 validation for chlor-alkali cell-voltage / energy soft-sensing.

Protocol
--------
- Primary train: groups GA+GB (pre-turnaround)
- Conformal calibration: group GC (pre-turnaround, held-out for residuals)
- External test: groups GD+GE (post-turnaround) — temporal / regime shift
- Baselines: MeanPredictor, LinearRegression, Ridge, GradientBoosting
- Primary model: HistGradientBoostingRegressor
- Target: cell voltage CV (V)
- Derived soft sensor: SEC_proxy = kappa * CV  (Faraday-style energy intensity
  proxy; current efficiency is not in the public tables, so we do not invent it)
- Split conformal absolute-residual intervals at nominal 90% coverage
- No plant deployment / closed-loop control claims
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingRegressor, HistGradientBoostingRegressor
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "sukantowong2022"
MANIFEST = ROOT / "data" / "dataset_manifest.json"
RESULTS_DIR = ROOT / "results"
FIG_DIR = RESULTS_DIR / "figures"
RESULTS_JSON = RESULTS_DIR / "results.json"

FEATURE_COLS = ["DOL", "CD", "FI3312A", "FI3312B", "TI3302A", "TI3302B"]
# Faraday-style scale: theoretical Cl2 SEC ~ (n F V)/(η M) — without η we report
# voltage-proportional proxy with kappa chosen so units read as kWh/tonne-Cl2-ish
# at η≈0.96, n=2, M=70.9 g/mol → kappa ≈ 750.7 * V/η ≈ 782 kWh/(tonne·V).
# We use kappa=780 and label it explicitly as a proxy, not measured plant SEC.
KAPPA_KWH_PER_TONNE_PER_V = 780.0
NOMINAL_COVERAGE = 0.90


@dataclass
class SplitBundle:
    name: str
    X: np.ndarray
    y: np.ndarray
    n: int


class MeanPredictor:
    def __init__(self) -> None:
        self.mean_: float = 0.0

    def fit(self, X: np.ndarray, y: np.ndarray) -> "MeanPredictor":
        self.mean_ = float(np.mean(y))
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        return np.full(shape=(X.shape[0],), fill_value=self.mean_, dtype=float)


def load_group(tag: str) -> tuple[pd.DataFrame, pd.Series]:
    x = pd.read_csv(RAW / f"{tag}_predictor.csv", encoding="utf-8-sig")
    y = pd.read_csv(RAW / f"{tag}_response.csv", encoding="utf-8-sig")["CV"]
    missing = [c for c in FEATURE_COLS if c not in x.columns]
    if missing:
        raise ValueError(f"{tag}: missing columns {missing}")
    if len(x) != len(y):
        raise ValueError(f"{tag}: X/y length mismatch {len(x)} vs {len(y)}")
    return x[FEATURE_COLS].astype(float), y.astype(float)


def metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    mae = float(mean_absolute_error(y_true, y_pred))
    rmse = float(math.sqrt(mean_squared_error(y_true, y_pred)))
    mape = float(np.mean(np.abs((y_true - y_pred) / np.clip(np.abs(y_true), 1e-6, None))) * 100.0)
    return {
        "n": int(len(y_true)),
        "mae_V": mae,
        "rmse_V": rmse,
        "mape_pct": mape,
        "r2": float(r2_score(y_true, y_pred)),
        "mae_SEC_proxy_kwh_per_tonne": mae * KAPPA_KWH_PER_TONNE_PER_V,
        "rmse_SEC_proxy_kwh_per_tonne": rmse * KAPPA_KWH_PER_TONNE_PER_V,
    }


def conformal_q(residuals: np.ndarray, alpha: float) -> float:
    # Split conformal with finite-sample correction.
    n = len(residuals)
    if n == 0:
        raise ValueError("empty calibration set")
    level = math.ceil((n + 1) * (1 - alpha)) / n
    level = min(level, 1.0)
    return float(np.quantile(np.abs(residuals), level, method="higher"))


def pooled_group_residuals(
    model_factory,
    group_frames: dict[str, tuple[np.ndarray, np.ndarray]],
) -> tuple[np.ndarray, float]:
    """Leave-one-group residuals among calibration/train groups for conservative q."""
    tags = sorted(group_frames.keys())
    resid = []
    for held in tags:
        train_tags = [t for t in tags if t != held]
        X_tr = np.vstack([group_frames[t][0] for t in train_tags])
        y_tr = np.concatenate([group_frames[t][1] for t in train_tags])
        X_h, y_h = group_frames[held]
        model = model_factory()
        model.fit(X_tr, y_tr)
        resid.append(np.abs(y_h - model.predict(X_h)))
    all_r = np.concatenate(resid)
    return all_r, conformal_q(all_r, alpha=1.0 - NOMINAL_COVERAGE)


def evaluate_model(
    name: str,
    model,
    model_factory,
    train: SplitBundle,
    cal: SplitBundle,
    external: SplitBundle,
    pre_groups: dict[str, tuple[np.ndarray, np.ndarray]],
) -> dict:
    model.fit(train.X, train.y)
    cal_pred = model.predict(cal.X)
    q_naive = conformal_q(cal.y - cal_pred, alpha=1.0 - NOMINAL_COVERAGE)
    _, q_pooled = pooled_group_residuals(model_factory, pre_groups)
    # Conservative interval under expected membrane / turnaround shift.
    q = max(q_naive, q_pooled)
    ext_pred = model.predict(external.X)
    lower = ext_pred - q
    upper = ext_pred + q
    covered = (external.y >= lower) & (external.y <= upper)
    width = upper - lower
    covered_naive = (external.y >= ext_pred - q_naive) & (external.y <= ext_pred + q_naive)
    out = {
        "model": name,
        "calibration": {
            "n": cal.n,
            "conformal_q_naive_GC_V": q_naive,
            "conformal_q_pooled_LOGO_preTA_V": q_pooled,
            "conformal_q_V": q,
            "nominal_coverage": NOMINAL_COVERAGE,
            "calibration_mae_V": float(mean_absolute_error(cal.y, cal_pred)),
        },
        "external": {
            **metrics(external.y, ext_pred),
            "empirical_coverage": float(np.mean(covered)),
            "empirical_coverage_naive_GC": float(np.mean(covered_naive)),
            "mean_interval_width_V": float(np.mean(width)),
            "median_interval_width_V": float(np.median(width)),
        },
        "predictions": {
            "y_true": external.y.tolist(),
            "y_pred": ext_pred.tolist(),
            "lower": lower.tolist(),
            "upper": upper.tolist(),
            "group_index": list(range(external.n)),
        },
    }
    return out


def make_model_factories() -> dict:
    return {
        "mean": MeanPredictor,
        "linear": lambda: Pipeline(
            [
                ("scaler", StandardScaler()),
                ("model", LinearRegression()),
            ]
        ),
        "ridge": lambda: Pipeline(
            [
                ("scaler", StandardScaler()),
                ("model", Ridge(alpha=1.0)),
            ]
        ),
        "gbr": lambda: GradientBoostingRegressor(
            random_state=0,
            n_estimators=200,
            learning_rate=0.05,
            max_depth=3,
        ),
        "hgb": lambda: HistGradientBoostingRegressor(
            random_state=0,
            max_depth=6,
            learning_rate=0.05,
            max_iter=300,
        ),
    }


def post_ta_transfer(groups: dict[str, tuple[pd.DataFrame, pd.Series]]) -> dict:
    """Train on all pre-TA groups; score GD and GE separately; conformal from GD→GE."""
    X_pre = pd.concat([groups[t][0] for t in ["GA", "GB", "GC"]], axis=0).to_numpy()
    y_pre = pd.concat([groups[t][1] for t in ["GA", "GB", "GC"]], axis=0).to_numpy()
    model = HistGradientBoostingRegressor(
        random_state=0, max_depth=6, learning_rate=0.05, max_iter=300
    )
    model.fit(X_pre, y_pre)
    out = {"train_groups": ["GA", "GB", "GC"]}
    for tag in ["GD", "GE"]:
        pred = model.predict(groups[tag][0].to_numpy())
        y = groups[tag][1].to_numpy()
        out[tag] = metrics(y, pred)

    # Within post-TA: fit on GD, calibrate last 20%, test GE.
    X_gd = groups["GD"][0].to_numpy()
    y_gd = groups["GD"][1].to_numpy()
    cut = int(0.8 * len(y_gd))
    m2 = HistGradientBoostingRegressor(
        random_state=0, max_depth=6, learning_rate=0.05, max_iter=300
    )
    m2.fit(X_gd[:cut], y_gd[:cut])
    q = conformal_q(y_gd[cut:] - m2.predict(X_gd[cut:]), alpha=1.0 - NOMINAL_COVERAGE)
    y_ge = groups["GE"][1].to_numpy()
    pred_ge = m2.predict(groups["GE"][0].to_numpy())
    covered = (y_ge >= pred_ge - q) & (y_ge <= pred_ge + q)
    out["within_post_TA_GD_to_GE"] = {
        **metrics(y_ge, pred_ge),
        "conformal_q_V": q,
        "empirical_coverage": float(np.mean(covered)),
        "nominal_coverage": NOMINAL_COVERAGE,
    }

    # Frozen pre-TA model + GC conformal evaluated on GE only (highlights shift).
    y_ge = groups["GE"][1].to_numpy()
    pred_ge_frozen = model.predict(groups["GE"][0].to_numpy())
    # Re-use GC residuals for a frozen interval width.
    cal_pred = model.predict(groups["GC"][0].to_numpy())
    q_frozen = conformal_q(
        groups["GC"][1].to_numpy() - cal_pred, alpha=1.0 - NOMINAL_COVERAGE
    )
    covered_frozen = (y_ge >= pred_ge_frozen - q_frozen) & (
        y_ge <= pred_ge_frozen + q_frozen
    )
    out["frozen_preTA_on_GE"] = {
        **metrics(y_ge, pred_ge_frozen),
        "conformal_q_V": q_frozen,
        "empirical_coverage": float(np.mean(covered_frozen)),
        "nominal_coverage": NOMINAL_COVERAGE,
        "note": "Illustrates undercoverage when conformal is not regime-updated.",
    }
    return out


def leave_one_group_out(groups: dict[str, tuple[pd.DataFrame, pd.Series]]) -> dict:
    tags = sorted(groups.keys())
    rows = []
    for held in tags:
        train_tags = [t for t in tags if t != held]
        X_train = pd.concat([groups[t][0] for t in train_tags], axis=0).to_numpy()
        y_train = pd.concat([groups[t][1] for t in train_tags], axis=0).to_numpy()
        X_test = groups[held][0].to_numpy()
        y_test = groups[held][1].to_numpy()
        # Use 20% of training rows (tail) as calibration for conformal.
        n = len(y_train)
        cut = max(int(0.8 * n), n - 400)
        model = HistGradientBoostingRegressor(
            random_state=0, max_depth=6, learning_rate=0.05, max_iter=300
        )
        model.fit(X_train[:cut], y_train[:cut])
        cal_pred = model.predict(X_train[cut:])
        q = conformal_q(y_train[cut:] - cal_pred, alpha=1.0 - NOMINAL_COVERAGE)
        pred = model.predict(X_test)
        covered = (y_test >= pred - q) & (y_test <= pred + q)
        rows.append(
            {
                "held_out_group": held,
                "train_groups": train_tags,
                **metrics(y_test, pred),
                "conformal_q_V": q,
                "empirical_coverage": float(np.mean(covered)),
            }
        )
    return {"protocol": "leave_one_group_out_hgb", "folds": rows}


def plot_parity(result: dict, path: Path) -> None:
    y = np.array(result["predictions"]["y_true"])
    p = np.array(result["predictions"]["y_pred"])
    lo = np.array(result["predictions"]["lower"])
    hi = np.array(result["predictions"]["upper"])
    fig, ax = plt.subplots(figsize=(6.2, 5.4))
    ax.fill_between(
        np.sort(y),
        np.sort(lo),
        np.sort(hi),
        color="#9db4c0",
        alpha=0.35,
        label="90% conformal band (sorted)",
    )
    ax.scatter(y, p, s=10, alpha=0.45, c="#1b4965", edgecolors="none", label="External points")
    lims = [
        min(y.min(), p.min()) - 0.02,
        max(y.max(), p.max()) + 0.02,
    ]
    ax.plot(lims, lims, "--", color="#c1121f", linewidth=1.2, label="Ideal")
    ax.set_xlim(lims)
    ax.set_ylim(lims)
    ax.set_xlabel("Measured cell voltage (V)")
    ax.set_ylabel("Predicted cell voltage (V)")
    ax.set_title("External GD+GE parity — HistGradientBoosting + conformal")
    ax.legend(frameon=False, fontsize=8)
    ax.grid(True, alpha=0.25)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def plot_residuals_vs_dol(groups_ext: pd.DataFrame, y_true, y_pred, path: Path) -> None:
    resid = y_true - y_pred
    fig, ax = plt.subplots(figsize=(6.8, 4.4))
    sc = ax.scatter(
        groups_ext["DOL"].to_numpy(),
        resid,
        c=groups_ext["CD"].to_numpy(),
        s=12,
        cmap="viridis",
        alpha=0.55,
    )
    ax.axhline(0.0, color="#c1121f", linestyle="--", linewidth=1.0)
    ax.set_xlabel("Days on line (DOL)")
    ax.set_ylabel("Residual CV (V) — measured − predicted")
    ax.set_title("External residuals vs membrane ageing proxy (DOL)")
    cbar = fig.colorbar(sc, ax=ax)
    cbar.set_label("Current density CD (kA/m²)")
    ax.grid(True, alpha=0.25)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def plot_baseline_bars(summaries: list[dict], path: Path) -> None:
    names = [s["model"] for s in summaries]
    maes = [s["external"]["mae_V"] for s in summaries]
    covs = [s["external"]["empirical_coverage"] for s in summaries]
    fig, axes = plt.subplots(1, 2, figsize=(8.4, 3.8))
    axes[0].bar(names, maes, color="#1b4965")
    axes[0].set_ylabel("External MAE (V)")
    axes[0].set_title("Point-forecast MAE on GD+GE")
    axes[0].tick_params(axis="x", rotation=25)
    axes[1].bar(names, covs, color="#5fa8d3")
    axes[1].axhline(NOMINAL_COVERAGE, color="#c1121f", linestyle="--", label="Nominal 90%")
    axes[1].set_ylabel("Empirical coverage")
    axes[1].set_title("Conformal interval coverage")
    axes[1].set_ylim(0, 1.05)
    axes[1].legend(frameon=False, fontsize=8)
    axes[1].tick_params(axis="x", rotation=25)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def plot_sec_proxy(y_true, y_pred, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(6.2, 4.2))
    ax.plot(y_true * KAPPA_KWH_PER_TONNE_PER_V, label="Measured CV→SEC proxy", linewidth=1.0)
    ax.plot(y_pred * KAPPA_KWH_PER_TONNE_PER_V, label="Predicted CV→SEC proxy", linewidth=1.0, alpha=0.85)
    ax.set_xlabel("External sample index (GD then GE)")
    ax.set_ylabel("SEC proxy (kWh / tonne·Cl₂·eq)")
    ax.set_title("Energy-intensity soft sensor (κ·CV, κ=780)")
    ax.legend(frameon=False, fontsize=8)
    ax.grid(True, alpha=0.25)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def main() -> None:
    if not MANIFEST.exists():
        raise SystemExit("Missing dataset manifest. Run: python validation/download_data.py")

    groups = {tag: load_group(tag) for tag in ["GA", "GB", "GC", "GD", "GE"]}
    X_train = pd.concat([groups["GA"][0], groups["GB"][0]], axis=0)
    y_train = pd.concat([groups["GA"][1], groups["GB"][1]], axis=0)
    X_cal, y_cal = groups["GC"]
    X_ext = pd.concat([groups["GD"][0], groups["GE"][0]], axis=0)
    y_ext = pd.concat([groups["GD"][1], groups["GE"][1]], axis=0)

    train = SplitBundle("GA+GB", X_train.to_numpy(), y_train.to_numpy(), len(y_train))
    cal = SplitBundle("GC", X_cal.to_numpy(), y_cal.to_numpy(), len(y_cal))
    external = SplitBundle("GD+GE", X_ext.to_numpy(), y_ext.to_numpy(), len(y_ext))

    pre_groups = {
        tag: (groups[tag][0].to_numpy(), groups[tag][1].to_numpy())
        for tag in ["GA", "GB", "GC"]
    }
    factories = make_model_factories()
    summaries = []
    detailed = {}
    for name, factory in factories.items():
        res = evaluate_model(
            name, factory(), factory, train, cal, external, pre_groups
        )
        detailed[name] = res
        summaries.append(
            {
                "model": name,
                "calibration": res["calibration"],
                "external": res["external"],
            }
        )

    primary = detailed["hgb"]
    logo = leave_one_group_out(groups)
    post_ta = post_ta_transfer(groups)

    FIG_DIR.mkdir(parents=True, exist_ok=True)
    plot_parity(primary, FIG_DIR / "fig1_parity_external.png")
    plot_baseline_bars(summaries, FIG_DIR / "fig2_baselines.png")
    plot_residuals_vs_dol(
        X_ext.reset_index(drop=True),
        np.array(primary["predictions"]["y_true"]),
        np.array(primary["predictions"]["y_pred"]),
        FIG_DIR / "fig3_residuals_vs_dol.png",
    )
    plot_sec_proxy(
        np.array(primary["predictions"]["y_true"]),
        np.array(primary["predictions"]["y_pred"]),
        FIG_DIR / "fig4_sec_proxy.png",
    )

    # Drop bulky prediction vectors from the published JSON; keep paths to figures.
    for name in detailed:
        detailed[name] = {
            "model": detailed[name]["model"],
            "calibration": detailed[name]["calibration"],
            "external": detailed[name]["external"],
        }

    logo_mae = [f["mae_V"] for f in logo["folds"]]
    payload = {
        "product": "chlor-alkali",
        "repo": "inno-Khalij-Arvand-ChlorAlkali-PVC-Digital-Twin-System-",
        "maturity_level": 5,
        "maturity_statement": (
            "Maturity level 5 — validated prototype for chlor-alkali membrane-cell "
            "voltage / energy-intensity soft-sensing on real public plant tables "
            "(Sukantowong 2022 Chula ETD deposit), with held-out conformal calibration "
            "and external post-turnaround groups GD+GE, plus leave-one-group-out. "
            "Not Arvand plant deployment; not closed-loop electrolysis control; "
            "PVC autoclave fouling not claimed from this public dataset."
        ),
        "run_utc": datetime.now(timezone.utc).isoformat(),
        "dataset": {
            "id": "sukantowong2022-chlor-alkali-membrane-cell",
            "citation_doi": "10.58837/chula.the.2022.52",
            "source_repo": (
                "https://github.com/MACHINE11051/Thesis-ANN-Chlor-Alkali-Kittapas-Sukantowong"
            ),
            "manifest": str(MANIFEST.relative_to(ROOT)),
            "licence_note": json.loads(MANIFEST.read_text(encoding="utf-8"))["licence"],
            "kappa_sec_proxy": {
                "value": KAPPA_KWH_PER_TONNE_PER_V,
                "definition": "SEC_proxy = kappa * CV; CE/η not available in public tables",
            },
        },
        "protocol": {
            "train_groups": ["GA", "GB"],
            "calibration_group": "GC",
            "external_groups": ["GD", "GE"],
            "features": FEATURE_COLS,
            "target": "CV",
            "nominal_conformal_coverage": NOMINAL_COVERAGE,
            "n_train": train.n,
            "n_calibration": cal.n,
            "n_external": external.n,
        },
        "baselines_and_models": summaries,
        "primary_model": "hgb",
        "primary_external": primary["external"],
        "leave_one_group_out": {
            "folds": logo["folds"],
            "macro_mae_V": float(np.mean(logo_mae)),
            "macro_mae_std_V": float(np.std(logo_mae)),
            "macro_coverage": float(np.mean([f["empirical_coverage"] for f in logo["folds"]])),
        },
        "post_turnaround_transfer": post_ta,
        "figures": [
            "results/figures/fig1_parity_external.png",
            "results/figures/fig2_baselines.png",
            "results/figures/fig3_residuals_vs_dol.png",
            "results/figures/fig4_sec_proxy.png",
        ],
        "limits": [
            "Public deposit covers membrane-cell voltage, not Arvand DCS or PVC autoclave fouling.",
            "SEC is a Faraday-style proxy from CV; current efficiency is unavailable.",
            "No SPDX licence on the GitHub deposit; thesis copyright remains with Chulalongkorn University.",
            "Conformal coverage is approximate under post-turnaround distribution shift.",
            "Results do not authorise closed-loop cell control or membrane replacement decisions.",
        ],
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_JSON.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"primary_external": payload["primary_external"], "logo_macro_mae_V": payload["leave_one_group_out"]["macro_mae_V"]}, indent=2))
    print(f"Wrote {RESULTS_JSON}")


if __name__ == "__main__":
    main()
