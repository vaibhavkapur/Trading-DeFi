# Operator & Developer Runbook

## 1. Environment Verification

```bash
cd stablecoin-depeg-risk-engine
python3 --version   # Requires Python >= 3.9
PYTHONPATH=src python3 -m stablecoin_depeg_risk.cli validate-config
```

Expected output: JSON payload with `"status": "valid"`, `config_version`, supported stablecoins, and loaded alert rule count.

## 2. Running the Reproducible Demo

```bash
python3 scripts/run_demo.py
```

Outputs generated under `reports/`:
- `demo_run_summary.json` — High-level metrics, diagnostic counters, and runtime provenance.
- `baseline_comparison.json` — Engine vs. independent hand-calculated oracle comparison.
- `indicators_output.json` & `indicators_timeline.csv` — Multi-window indicator snapshots.
- `alerts_output.json` — Evidence-linked alerts and suppressed transient events.
- `stress_results.json` — Redemption and contagion stress results (`seed = 20261127`).
- `backtest_report.json` — Confusion matrix and false-alert rate on labelled fixtures.
- `dashboard.html` — Standalone evidence-linked HTML risk dashboard.
- `risk_engine.sqlite` — Persisted SQLite run database supporting deterministic replay.

## 3. Running Validation & CI Checks

```bash
bash scripts/validate.sh
```

This executes four gates:
1. Configuration & alert rule schema validation.
2. Full `unittest` suite (contracts, reference oracle, stale/manipulated/missing venues, spike vs. sustained integration, redemption stress & boundaries, labelled backtest, API controller & dashboard).
3. Two consecutive end-to-end demo executions.
4. `diff -u` verification proving deterministic output identity across runs.

## 4. Replay & Audit Procedure

To verify that a persisted run reproduces bit-for-bit identical indicators and alerts:

```bash
PYTHONPATH=src python3 -m stablecoin_depeg_risk.cli replay --run-id run_8bf4211b258c2e7e
```

Exit code `0` confirms `exact_match: true`. Exit code `2` indicates drift (e.g., configuration or rule modification since the original run).

## 5. Local Dashboard & REST API

```bash
PYTHONPATH=src python3 -m stablecoin_depeg_risk.cli serve --host 127.0.0.1 --port 8000
```

Available endpoints:
- `GET /` — Evidence-linked HTML risk dashboard
- `GET /health` — Service health, schema version, active API backend, persisted run count
- `GET /api/v1/runs` & `GET /api/v1/runs/{run_id}` — Persisted run metadata & artifacts
- `GET /api/v1/risk/{stablecoin}` — Latest snapshot & recent alerts for an asset
- `GET /api/v1/indicators?stablecoin=USDC` — Indicator snapshots
- `GET /api/v1/alerts?stablecoin=USDC` — Evidence-linked alerts
- `GET /api/v1/stress-tests` — Redemption & contagion stress results
- `GET /api/v1/backtest` — Latest labelled alert backtest report

## 6. Diagnostics & Recovery Procedures

| Failure Symptom | Diagnostic Signal | Recovery Action |
|---|---|---|
| Missing or corrupt config | CLI exits `1` with `ERR_MISSING_CONFIG` JSON on stderr | Restore `config/default_config.json` or `config/alert_rules.json` from version control and re-run `validate-config`. |
| Invalid input schema or float units | `ContractValidationError` with `ERR_INVALID_TYPE`, `ERR_INVALID_TIMESTAMP`, or `ERR_INCONSISTENT_STATE` | Fix upstream adapter serialization to emit exact integers and timezone-aware UTC timestamps (`Z` suffix). |
| `DEGRADED_DATA` regime & `INSUFFICIENT_FRESH_QUORUM` alert | `fresh_venue_count < min_fresh_venues`, `stale_venues` or `unfinalized_venues` populated in alert evidence | Inspect venue adapter connectivity/clock sync. **Do not** raise `max_price_age_seconds` blindly to silence alerts; restore fresh finalized feeds first. |
| SQLite database locked or corrupted | `sqlite3.DatabaseError` on demo/replay | Archive the corrupt `.sqlite` file, initialize a clean DB path via `--db`, and re-run ingestion/demo from versioned input fixtures. |
| Restart / rerun idempotency | Re-running `scripts/run_demo.py` against an existing SQLite DB | Deterministic `run_id`, `snapshot_id`, `alert_id`, and `result_id` keys use `INSERT OR REPLACE`, making reruns idempotent without duplicate rows. |
