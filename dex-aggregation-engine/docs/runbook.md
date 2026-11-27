# Operator & Developer Runbook

## 1. Prerequisites

- Rust toolchain (`rustc` + `cargo`, tested on `rustc 1.99.0` / `cargo 1.99.0`, edition `2021`).
- Python 3 (`python3`, tested on `3.9.6`) for the independent arbitrary-precision reference verifier (`scripts/verify_reference.py`).
- No internet access, funded wallets, or external services required.

## 2. Setup and Build

```bash
cd dex-aggregation-engine
cargo build --release --offline
```

*(If running in a clean environment without pre-cached crates, omit `--offline` once to populate the local Cargo cache.)*

## 3. Running Validation Tests

```bash
cargo test --offline
```

Test suites executed:
- `tests/domain_and_math.rs`: U256/U512 exactness, hand-calculated V2 reference, V3 multi-tick crossing in both directions, token decimal mismatches (0/6/8/18), depleted liquidity & dust rejections, input/config validation.
- `tests/integration_and_execution.rs`: stale reserve filtering, stale pool between quote & execution, partial route failure atomic rollback, quote expiry (timestamp & block), min-out slippage guard, gas-aware split collapsing, seeded reserve-drift stress test.
- `tests/oracle_and_boundaries.rs`: exhaustive small-graph oracle comparison on `small_graph_oracle.json` and `reference_scenario.json`, plus narrow-V3 split-leg boundary scenario.
- `tests/cli_and_operational.rs`: missing config, invalid fixture non-zero exits, and end-to-end `simulate` -> `replay` determinism.

## 4. Reproducible End-to-End Demo

Run the full demo, benchmark, replay check, and independent Python exact-math verification in one command:

```bash
./scripts/run_demo.sh
```

Individual CLI commands:

```bash
# Quote only
./target/release/dex-agg quote \
  --fixture data/fixtures/reference_scenario.json \
  --config config/default.json

# Quote + atomic execution simulation + exhaustive oracle check
./target/release/dex-agg simulate \
  --fixture data/fixtures/small_graph_oracle.json \
  --config config/oracle_check.json \
  --oracle --tolerance-bps 1 \
  --out reports/small_graph_oracle_sim.json

# Verify deterministic replay against a saved report
./target/release/dex-agg replay \
  --report reports/reference_scenario_sim.json \
  --fixture data/fixtures/reference_scenario.json

# Benchmark latency and determinism
./target/release/dex-agg benchmark \
  --fixture data/fixtures/reference_scenario.json \
  --config config/default.json \
  --iterations 50 \
  --out reports/benchmark_reference.json

# Independent Python exact-integer cross-check
python3 scripts/verify_reference.py
```

## 5. Diagnostics & Recovery Procedures

| Symptom / Error | Diagnostic Signal | Recovery Action |
|---|---|---|
| `failed to read config ...` | Non-zero exit (`1`), explicit path on stderr | Supply a valid `--config` JSON path (e.g., `config/default.json`) or omit `--config` to use built-in defaults. |
| `validation error [ZERO_AMOUNT_IN]` or `INVALID_*` | Structured error code on stderr | Fix input fixture/config against `docs/contracts.md` schema bounds. |
| `no viable route found` | Inspect `diagnostics.pools_skipped_stale`, `pools_skipped_finality`, `pools_skipped_depleted` | Refresh pool snapshots (`updated_at_ms`, `updated_at_block`), verify `min_finality` policy, or increase `max_hops` if multi-hop liquidity exists. |
| `quote 'qt-...' expired` | `QuoteExpired` on execution | Re-quote against the latest `ChainState` before re-submitting execution. |
| `minimum output guard triggered` | `SlippageExceeded` on execution | State was atomically preserved; re-quote against updated reserves or review `max_slippage_bps` / `min_amount_out`. |
| `partial route execution failure` | `PartialRouteFailure` naming exact `leg_index`, `hop_index`, `pool_id` | State was atomically rolled back (`pre_state_checksum` preserved); exclude or refresh the failing pool and re-quote. |
| `replay mismatch` | `replay` exits non-zero showing prior vs replayed IDs | Check whether `config`, fixture JSON, or binary version changed between original run and replay. |
