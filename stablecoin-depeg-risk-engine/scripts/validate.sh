#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"
export PYTHONPATH="$PROJECT_DIR/src"

echo "[1/4] Validating configuration..."
python3 -m stablecoin_depeg_risk.cli validate-config

echo "[2/4] Running unit, integration, boundary, and API test suite..."
python3 -m unittest discover -s tests -p "test_*.py" -v

echo "[3/4] Running reproducible end-to-end demo..."
python3 scripts/run_demo.py > /tmp/depeg_demo_run_1.json
python3 scripts/run_demo.py > /tmp/depeg_demo_run_2.json

echo "[4/4] Verifying deterministic reproducibility across repeated runs..."
diff -u /tmp/depeg_demo_run_1.json /tmp/depeg_demo_run_2.json
echo "All validation checks passed."
