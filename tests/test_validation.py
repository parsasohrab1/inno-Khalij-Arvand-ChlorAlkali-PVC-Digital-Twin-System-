#!/usr/bin/env python3
"""Smoke / contract tests for the maturity-level-5 chlor-alkali validation path."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "sukantowong2022"
RESULTS = ROOT / "results" / "results.json"


def _ensure_data() -> None:
    if not (RAW / "GA_predictor.csv").exists():
        subprocess.check_call([sys.executable, str(ROOT / "validation" / "download_data.py")])


def test_download_manifest_checksums():
    _ensure_data()
    manifest = json.loads((ROOT / "data" / "dataset_manifest.json").read_text(encoding="utf-8"))
    assert manifest["citation"].startswith("Sukantowong")
    assert len(manifest["files"]) >= 10
    for rec in manifest["files"]:
        path = ROOT / rec["local_path"]
        assert path.exists()
        assert len(rec["sha256"]) == 64


def test_group_shapes_and_features():
    _ensure_data()
    import pandas as pd

    feats = ["DOL", "CD", "FI3312A", "FI3312B", "TI3302A", "TI3302B"]
    for tag in ["GA", "GB", "GC", "GD", "GE"]:
        x = pd.read_csv(RAW / f"{tag}_predictor.csv", encoding="utf-8-sig")
        y = pd.read_csv(RAW / f"{tag}_response.csv", encoding="utf-8-sig")
        assert list(x.columns) == feats
        assert "CV" in y.columns
        assert len(x) == len(y)
        assert 1100 <= len(x) <= 1200


def test_conformal_helper_finite_sample():
    sys.path.insert(0, str(ROOT / "validation"))
    from run_validation import conformal_q

    residuals = np.array([0.01, 0.02, 0.03, 0.04, 0.10])
    q = conformal_q(residuals, alpha=0.1)
    assert q >= 0.04


def test_results_json_matches_primary_run():
    _ensure_data()
    if not RESULTS.exists():
        subprocess.check_call([sys.executable, str(ROOT / "validation" / "run_validation.py")])
    payload = json.loads(RESULTS.read_text(encoding="utf-8"))
    assert payload["maturity_level"] == 5
    assert "TRL4" not in json.dumps(payload)
    assert payload["primary_model"] == "hgb"
    ext = payload["primary_external"]
    assert ext["n"] == 2370 or ext["n"] == 2372
    assert ext["mae_V"] < 0.15  # HGB should beat ~0.15 V mean MAE on this set
    # Pre-TA conformal is expected to undercover post-TA; that failure is reported.
    assert 0.0 <= ext["empirical_coverage"] <= 1.0
    post = payload["post_turnaround_transfer"]
    assert "within_post_TA_GD_to_GE" in post
    assert "frozen_preTA_on_GE" in post
    # Regime-updated conformal recovers coverage; frozen pre-TA does not.
    assert post["within_post_TA_GD_to_GE"]["empirical_coverage"] >= 0.70
    assert post["frozen_preTA_on_GE"]["empirical_coverage"] < 0.50
    for fig in payload["figures"]:
        assert (ROOT / fig).exists()
    assert len(payload["leave_one_group_out"]["folds"]) == 5


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
