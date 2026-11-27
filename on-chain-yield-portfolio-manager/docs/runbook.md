# Operator & Developer Runbook

## 1. Local Setup (Clean Checkout)

No external network access or third-party packages are required to run the core library, CLI, demo, benchmarks, or test suite.

```bash
cd on-chain-yield-portfolio-manager
python3 --version   # Requires Python >= 3.9
```

Optional editable install (if using a virtual environment):

```bash
python3 -m pip install -e .
# Optional extras:
# python3 -m pip install -e ".[polars,dev]"
```

## 2. Standard Commands

### Run Full Test Suite

```bash
python3 -m unittest discover -s tests -v
```

(Or with pytest if installed: `PYTHONPATH=src pytest -v`.)

### Run End-to-End Demo & Refresh Reports

```bash
PYTHONPATH=src python3 -m yield_pm demo
# Or via helper script:
python3 scripts/run_demo.py
```

Writes machine-readable artifacts into `reports/`:
- `reports/reference_baseline_result.json`
- `reports/demo_run_output.json`
- `reports/paper_proposal_latest.json`
- `reports/raw_adapter_normalization.json`

### Validate a Fixture & Config

```bash
PYTHONPATH=src python3 -m yield_pm validate \
  --fixture data/fixtures/synthetic_lending_markets.json \
  --config config/default.json
```

### Run Standalone Allocation

```bash
PYTHONPATH=src python3 -m yield_pm allocate \
  --fixture data/fixtures/synthetic_lending_markets.json \
  --config config/conservative.json
```

### Run Reproducibility & Latency Benchmark

```bash
PYTHONPATH=src python3 -m yield_pm benchmark
# Or:
python3 scripts/run_benchmark.py
```

Writes `reports/benchmark_results.json`.

## 3. Diagnostics & Replay Verification

Every `demo` or `allocate` output contains:
- `run_id`: deterministic hash of proposal + stress outcomes
- `proposal.proposal_id`, `proposal.input_digest`, `proposal.config_digest`: SHA-256 content digests
- `runtime_metadata`: Python version, OS platform, `polars_available`, `seed`, `config_id`, `config_digest`
- `diagnostics.counters` & `diagnostics.events`: structured counts (`markets_received`, `markets_allocated`, `markets_excluded`, `stress_scenarios_evaluated`, `stress_scenarios_with_unredeemable_balances`, `paper_actions_generated`)

To verify replay reproducibility:
1. Run `PYTHONPATH=src python3 -m yield_pm demo --reports-dir /tmp/replay_a`
2. Run `PYTHONPATH=src python3 -m yield_pm demo --reports-dir /tmp/replay_b`
3. Run `diff -u /tmp/replay_a/demo_run_output.json /tmp/replay_b/demo_run_output.json` (must produce zero diff).

## 4. Failure Modes & Recovery Steps

All CLI failures exit with code `2` and print a structured JSON error payload on `stderr` (never silent success).

| Error Code | Meaning | Recovery Action |
|---|---|---|
| `ERR_MISSING_CONFIG` / `ERR_MALFORMED_CONFIG` | Config file missing or invalid JSON | Verify `--config` path points to a valid `schema_version = "1.0.0"` config (e.g., `config/default.json`) |
| `ERR_LIVE_EXECUTION_FORBIDDEN` | `execution_mode` was not `"PAPER_ONLY"` | Set `"execution_mode": "PAPER_ONLY"`; live execution is disabled in this prototype |
| `ERR_ORACLE_MISSING` / `ERR_ORACLE_STALE` | Market snapshot lacks a fresh oracle quote | Refresh snapshot oracle timestamp within `max_oracle_staleness_sec`, or inspect why the feed went stale before re-running |
| `ERR_FINALITY_INSUFFICIENT` | Snapshot block finality is `safe` or `pending` | Wait for finalized snapshot state (`finality: "finalized"`) before generating proposals |
| `ERR_INFEASIBLE_BOUNDS` | `min_idle_reserve_bps > max_idle_reserve_bps` | Fix idle reserve bounds in config so `min_idle_reserve_bps <= max_idle_reserve_bps` |
| `ERR_INFEASIBLE_CAPACITY` | Active concentration/risk/pause caps prevent reaching minimum required deployment | Inspect `error.details.excluded_markets` and `min_deployable_units`; either relax `max_idle_reserve_bps` (hold more idle cash) or expand eligible markets |
| `ERR_INFEASIBLE_PINNED_POSITIONS` | Existing paused/locked balances exceed `max_deployable_units` | Cannot immediately rebalance out of paused venues; escalate to risk review and rerun stress analysis |
