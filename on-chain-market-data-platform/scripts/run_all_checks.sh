#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "=== [1/5] go vet ==="
go vet ./...

echo "=== [2/5] go test -v -race ==="
go test -v -race -count=1 ./tests/... ./src/...

echo "=== [3/5] End-to-end deterministic demo ==="
go run ./src/cmd/indexer demo --out-dir reports

echo "=== [4/5] Deterministic throughput benchmark ==="
go run ./src/cmd/indexer benchmark --blocks 1000 --events-per-block 10 --seed 42 --out reports/benchmark_results.json

echo "=== [5/5] Independent Python reference oracle verification ==="
python3 scripts/reference_oracle.py \
  --fixture data/fixtures/reference_chain.json \
  --actual reports/reference_run.json \
  --expected data/fixtures/expected_reference.json \
  --out reports/oracle_comparison.json

echo "All checks passed."
