#!/usr/bin/env python3
"""Download the public chlor-alkali membrane-cell dataset deposited with Sukantowong (2022).

Source: https://github.com/MACHINE11051/Thesis-ANN-Chlor-Alkali-Kittapas-Sukantowong
Thesis / DOI: 10.58837/chula.the.2022.52
Licence note: no SPDX file in the deposit; thesis is Copyright Chulalongkorn University;
the author publicly linked the GitHub CSV deposit for research reuse. We download at run
time, record SHA-256, and cite the thesis. Do not treat as Arvand / client plant data.
"""

from __future__ import annotations

import hashlib
import json
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "sukantowong2022"
MANIFEST = ROOT / "data" / "dataset_manifest.json"

BASE = (
    "https://raw.githubusercontent.com/MACHINE11051/"
    "Thesis-ANN-Chlor-Alkali-Kittapas-Sukantowong/main"
)

# Full-feature temporal groups (pre/post turnaround) used for held-out validation.
FILES = [
    "GA_predictor.csv",
    "GA_response.csv",
    "GB_predictor.csv",
    "GB_response.csv",
    "GC_predictor.csv",
    "GC_response.csv",
    "GD_predictor.csv",
    "GD_response.csv",
    "GE_predictor.csv",
    "GE_response.csv",
    "AA_CD_FB_HD_T.csv",
    "AA_response.csv",
]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download_one(name: str) -> dict:
    url = f"{BASE}/{name}"
    dest = RAW / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=120) as resp:
        payload = resp.read()
    dest.write_bytes(payload)
    return {
        "file": name,
        "url": url,
        "bytes": len(payload),
        "sha256": sha256_bytes(payload),
        "local_path": str(dest.relative_to(ROOT)),
    }


def main() -> None:
    records = [download_one(name) for name in FILES]
    manifest = {
        "dataset_id": "sukantowong2022-chlor-alkali-membrane-cell",
        "title": (
            "Parameters optimization in Chlor-Alkali ion-exchange membrane "
            "electrolysis process with artificial neural network — deposited CSVs"
        ),
        "citation": (
            "Sukantowong, K. (2022). Parameters optimization in Chlor-Alkali "
            "ion-exchange membrane electrolysis process with artificial neural "
            "network. Chulalongkorn University Theses and Dissertations (Chula ETD). "
            "https://doi.org/10.58837/chula.the.2022.52"
        ),
        "source_repo": (
            "https://github.com/MACHINE11051/Thesis-ANN-Chlor-Alkali-Kittapas-Sukantowong"
        ),
        "licence": (
            "No SPDX licence file in the GitHub deposit; thesis Copyright "
            "Chulalongkorn University; author-linked public research deposit. "
            "Academic citation required; not redistributed as Arvand plant data."
        ),
        "download_utc": datetime.now(timezone.utc).isoformat(),
        "features": {
            "DOL": "days on line (membrane ageing proxy)",
            "CD": "current density (kA/m^2)",
            "FI3312A": "feed brine flow (m3/h tag)",
            "FI3312B": "feed caustic flow (m3/h tag)",
            "TI3302A": "cell temperature A (degC)",
            "TI3302B": "cell temperature B (degC)",
            "CV": "cell voltage (V) — response / energy-intensity soft-sensor target",
        },
        "groups": {
            "GA": "pre-turnaround bias-reduced group A",
            "GB": "pre-turnaround bias-reduced group B",
            "GC": "pre-turnaround bias-reduced group C",
            "GD": "post-turnaround bias-reduced group D (external)",
            "GE": "post-turnaround bias-reduced group E (external)",
        },
        "files": records,
    }
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Downloaded {len(records)} files into {RAW}")
    print(f"Manifest: {MANIFEST}")


if __name__ == "__main__":
    main()
