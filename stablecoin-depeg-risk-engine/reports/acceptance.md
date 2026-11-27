# Acceptance Evidence Report — Stablecoin Depeg Risk Engine

**Run Date (UTC):** 2026-11-27  
**Schema Version:** `1.0.0`  
**Config Version:** `2026.11.1`  
**Fixed Seed:** `20261127`  
**Verified Runtimes:** Python `3.9.6` (`/usr/bin/python3`) and Python `3.12.15` (`uv` cpython-3.12) on `macOS-26.5.1-arm64`  
**Active Verified Backends:** `stdlib-csv`, `stdlib-http`, `sqlite3`, `unittest`

> All numerical results below are **measured outputs** on deterministic **synthetic fixtures** in `data/fixtures/`, not live market observations or issuer solvency assessments.

---

## 1. Project-Specific Acceptance Criteria Matrix

| # | Acceptance Criterion (`plan.md` §5) | Status | Measured Evidence & Artifact Links |
|---|---|---|---|
| 1 | Alerts include source timestamp and evidence | **PASS** | All `9` emitted alerts in [alerts_output.json](alerts_output.json) and quorum alerts in `tests/test_domain_indicators.py` carry explicit UTC `source_timestamp`, `evaluation_timestamp`, deterministic `alert_id`, and structured `evidence` (`snapshot_id`, `fresh_observations`, `stale_observations`, `fresh_pools`, `attestation_ref`). Verified by `TestIntegrationScenarios.test_temporary_price_spike_suppressed_while_sustained_deviation_alerts` and `TestDomainIndicatorsEdgeCases.test_all_stale_sources_fail_quorum_never_fallback_to_stale`. |
| 2 | No stale price treated as fresh | **PASS** | `normalize_price_observations` rejects any quote with `age > 60s` or future skew `> 5s` as `ObservationStatus.STALE`. In `edge_cases.json -> stale_source`, the stale `$0.91` quote is excluded (`stale_prices_rejected = 1`) and consensus remains `> $0.9990`. In `all_stale_quorum_failure`, `consensus_price_usd = None`, `risk_regime = DEGRADED_DATA`, and `INSUFFICIENT_FRESH_QUORUM` fires with zero fallback to stale prices. |
| 3 | Report false-alert rate on labelled fixtures | **PASS** | Measured on 12-window `data/fixtures/labelled_backtest.json` ([backtest_report.json](backtest_report.json)): `TP = 3`, `FP = 0`, `TN = 9`, `FN = 0`, **False-Alert Rate (FPR) = `0.00%`**, Precision = `100.0%`, Recall = `100.0%`, `F1 = 1.0`, transient spikes suppressed = `6`. Verified by `TestApiAndBacktest.test_labelled_backtest_reports_zero_false_alert_rate`. |
| 4 | All required test scenarios pass in supported environment, or unavailable dependencies marked not run | **PASS** | `bash scripts/validate.sh` exited `0`: `21/21` runnable unit/integration/boundary/API-controller tests passed on both Python `3.9.6` and `3.12.15`; `1` loopback socket client test explicitly skipped due to sandbox socket restriction; optional online extras (`polars`, `fastapi`, `pytest`) explicitly marked **Not Run** in Section 3 below. |
| 5 | README documents setup, demo, validation, assumptions, limitations; distinguishes observations vs synthetic fixtures | **PASS** | Documented in [README.md](../README.md) and [docs/runbook.md](../docs/runbook.md), with explicit scope banners in [dashboard.html](dashboard.html) and every `RedemptionStressResult` / `RiskIndicatorSnapshot`. |
| 6 | No real transactions, customer data, credentials, or proprietary artifacts | **PASS** | Codebase, fixtures, configs, logs, and reports contain only synthetic mock data and original code; zero funded wallets, API keys, or external network calls. |

---

## 2. Test and Validation Matrix (`plan.md` §4)

| Test Area | Required Scenario | Automated Test / Command | Measured Result |
|---|---|---|---|
| Reference baseline | Minimal deterministic fixture vs. independent hand-calculated oracle | `tests/test_reference_oracle.py` & [baseline_comparison.json](baseline_comparison.json) | `27/27` fields within tolerance (`abs_diff = 0.0` across all numeric fields; composite risk score `14.488095`). |
| Domain correctness | Stale source, manipulated outlier source, missing venue, unfinalized on-chain | `tests/test_domain_indicators.py` (5 tests) | `5/5 PASS`: stale quote rejected, all-stale fails quorum cleanly, spoofed `$0.85` print quarantined (`manipulated_outliers_quarantined = 1`), missing venues tracked (`coverage = 0.5`), unconfirmed block rejected. |
| Integration & resilience | Temporary price spike vs. sustained deviation | `tests/test_integration_scenarios.py` & [alerts_output.json](alerts_output.json) | `2/2 PASS`: 1-window 80 bps spike suppressed (`0` alerts on `w02_temporary_spike`); sustained windows emit `9` evidence-linked alerts; SQLite replay `exact_match = true`. |
| Boundary & failure behavior | Synthetic redemption stress & extreme boundaries | `tests/test_stress_and_boundaries.py` & [stress_results.json](stress_results.json) | `4/4 PASS`: monotonic stress (`19.60 bps` -> `326.52 bps` -> `3133.50 bps`), contagion (`DAI > USDT`), `ZERO_LIQUID_RESERVES` / `RAIL_COMPLETELY_FROZEN` / `INSOLVENCY_BOUNDARY_BREACHED` flags handled cleanly, invalid ranges raise `ContractValidationError`. |
| Reproducibility | Same versioned inputs/config & fixed seed (`20261127`) | `scripts/validate.sh` (`diff -u` of two full demo runs) + `test_fixed_seed_monte_carlo_reproducibility` | `0`-byte diff across repeated full runs; identical `run_id` (`run_8bf4211b258c2e7e`), `snapshot_id`, `alert_id`, and Monte Carlo quantiles. |
| Operational review | Missing config, invalid types/units, restart/rerun idempotency | `tests/test_contracts_and_validation.py` (7 tests) + `cli.py validate-config` | `7/7 PASS`: explicit `ERR_MISSING_CONFIG`, `ERR_INVALID_TYPE`, `ERR_INVALID_TIMESTAMP`, `ERR_INCONSISTENT_STATE`, `ERR_UNSUPPORTED_ASSET`; idempotent SQLite `INSERT OR REPLACE` reruns. |

---

## 3. Explicitly Untested / Offline-Unavailable Capabilities

The following optional capabilities are implemented in code but **not executed** in this offline, network-restricted validation environment:

| Capability | Reason Not Run | Verification Path in Online/Local Host Environment |
|---|---|---|
| `polars` tabular acceleration (`adapters/dataframe.py`) | `polars` wheel not installed in offline sandbox | `pip install -e ".[polars]"` and re-run `python3 scripts/run_demo.py`; confirm `tabular_export_backend: "polars-..."` in `reports/indicators_output.json`. |
| `fastapi` ASGI application (`api/app.py -> create_fastapi_app`) | `fastapi`/`uvicorn`/`httpx` not installed in offline sandbox | `pip install -e ".[api,dev]"` and verify via FastAPI `TestClient` against all `/api/v1/*` routes. |
| Live loopback HTTP client test (`test_live_http_server_endpoints_if_permitted`) | Sandbox blocks outbound TCP `connect()` (`PermissionError: [Errno 1]`) | Run `PYTHONPATH=src python3 -m unittest tests/test_api_and_backtest.py` on an unrestricted local developer host or GitHub Actions CI runner. (All route handlers and HTML rendering were verified directly in-process via `RiskApiController`.) |
| Live CEX/DEX/on-chain RPC feeds | Explicitly out of scope per `plan.md` §1 | Requires separate production adapter implementation and security/risk review. |
