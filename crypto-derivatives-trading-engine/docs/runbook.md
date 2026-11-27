# Operator & Developer Runbook

## 1. Environment Setup (Zero External Dependencies)

Prerequisites: Python 3.9+ with built-in `sqlite3` and `decimal` (standard library).

```bash
cd crypto-derivatives-trading-engine
python3 --version
```

No `pip install` or network access is required to run tests, demos, CLI simulations, or report generation.

## 2. Quick Demo Walkthrough

Run all canonical scenarios (hand-calculated reference, price-gap/shortfall/duplicate-funding integration, and partial-close/multiplier boundary), persist to SQLite, and verify deterministic replay:

```bash
python3 scripts/run_demo.py
```

Run an individual scenario via CLI:

```bash
PYTHONPATH=src python3 -m crypto_derivatives.cli run \
  --fixture data/fixtures/reference_hand_calc.json \
  --config config/default.json \
  --sqlite reports/cli_audit.sqlite \
  --output reports/cli_last_run.json
```

Replay a persisted run from SQLite and verify exact hash identity:

```bash
PYTHONPATH=src python3 -m crypto_derivatives.cli replay \
  --sqlite reports/cli_audit.sqlite \
  --run-id <RUN_ID_FROM_OUTPUT>
```

## 3. Validation and Report Regeneration

Run the complete automated test suite:

```bash
python3 -m unittest discover -s tests -v
```

Regenerate all raw machine-readable reports (`reports/*.json`) and acceptance summary:

```bash
python3 scripts/generate_reports.py
```

## 4. Diagnostics and Recovery Procedures

Structured JSON logs are emitted on `stderr` (configurable via `--log-level INFO|WARNING|DEBUG`). Diagnostic counters are also embedded in every `SimulationResult.counters`.

| Symptom / Error Code | Cause | Recovery Action |
|---|---|---|
| `ERR_CONFIG_NOT_FOUND` / `ERR_CONFIG_INVALID_JSON` | Missing or malformed config path | Verify `--config` points to a valid `config/*.json` matching schema `1.0.0`. CLI exits with code `1` (never silently succeeds). |
| `ERR_FLOAT_REJECTED` | Input fixture contains binary JSON float | Quote numeric values as exact strings (e.g., `"50000.00"`) and integers for `raw_units`. |
| `ERR_NON_MONOTONIC_TIMESTAMP` | Out-of-order event stream | Sort canonical events by `timestamp_ms` ascending before ingestion, or inspect upstream feed clock skew. |
| `ERR_UNSCHEDULED_FUNDING_TIMESTAMP` | Funding timestamp not aligned to `funding_interval_ms` | Align funding events to UTC interval boundaries (`ts % interval == 0`), or disable strict check explicitly in config if replaying non-standard venues. |
| `DIAG_DUPLICATE_FUNDING` (warning counter > 0) | Duplicate funding delivery for same `(symbol, timestamp_ms)` | Safe by design: engine ignores duplicate without double-charging. Inspect upstream feed for duplicate broadcasts. |
| `DIAG_COLLATERAL_HELD` (counter > 0) | Deposit arrived with `PENDING` or `CONFIRMED` finality | Emit subsequent transfer event with `finality="FINALIZED"` once chain finality is reached. |
| `ERR_RUN_NOT_FOUND` during replay | Unknown `run_id` or wrong SQLite file | Inspect available runs via `sqlite3 <db> "SELECT run_id, scenario_id FROM simulation_runs;"`. |
| Replay hash mismatch (exit code `2`) | Config override changed precision/policy or DB tampered | Re-run replay without `override_config` and verify `config_hash` matches `simulation_runs.config_hash`. |
