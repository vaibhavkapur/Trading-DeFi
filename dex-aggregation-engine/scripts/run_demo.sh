#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BIN="${DEX_AGG_BIN:-$ROOT/target/release/dex-agg}"
if [[ ! -x "$BIN" ]]; then
  echo "[build] Building release binary..."
  cargo build --release --offline
fi

mkdir -p reports

echo "[1/6] Simulating hand-calculated constant-product reference..."
"$BIN" simulate \
  --fixture data/fixtures/hand_calculated.json \
  --config config/default.json \
  --oracle --tolerance-bps 0 \
  --out reports/hand_calculated_sim.json >/dev/null

echo "[2/6] Simulating full V2+V3 multi-hop split-route reference..."
"$BIN" simulate \
  --fixture data/fixtures/reference_scenario.json \
  --config config/default.json \
  --out reports/reference_scenario_sim.json >/dev/null

echo "[3/6] Simulating small-graph exhaustive oracle comparison..."
"$BIN" simulate \
  --fixture data/fixtures/small_graph_oracle.json \
  --config config/oracle_check.json \
  --oracle --tolerance-bps 1 \
  --out reports/small_graph_oracle_sim.json >/dev/null

echo "[4/6] Simulating decimal-mismatch scenario (0/6/8/18 decimals)..."
"$BIN" simulate \
  --fixture data/fixtures/decimal_mismatch.json \
  --config config/default.json \
  --out reports/decimal_mismatch_sim.json >/dev/null

echo "[5/6] Running deterministic latency & reproducibility benchmark..."
"$BIN" benchmark \
  --fixture data/fixtures/reference_scenario.json \
  --config config/default.json \
  --iterations 50 \
  --out reports/benchmark_reference.json >/dev/null

echo "[6/6] Verifying deterministic replay and independent Python exact-math verifier..."
"$BIN" replay \
  --report reports/reference_scenario_sim.json \
  --fixture data/fixtures/reference_scenario.json
python3 scripts/verify_reference.py

echo "[done] All demo reports generated under reports/ and verified."
