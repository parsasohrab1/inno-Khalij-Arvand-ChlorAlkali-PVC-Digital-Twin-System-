#!/usr/bin/env bash
# One-command maturity level 5 evidence path.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
python3 -m pip install -q -r requirements.txt
python3 validation/download_data.py
python3 validation/run_validation.py
python3 -m pytest tests/test_validation.py -q
echo "OK — see results/results.json and results/figures/"
