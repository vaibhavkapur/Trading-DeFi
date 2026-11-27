# Acceptance Evidence Report — Crypto Derivatives Trading Engine

**Engine Version:** `0.1.0`  
**Schema Version:** `1.0.0`  
**Config Baseline:** `config/default.json` (`config_hash = b6084c298f444a7278f4d04ba1818026621be4fa8c7c6ae7b7edebd8405d041b`)  
**Observed Runtime Environment:** Python `3.9.6`, `macOS-26.5.1-arm64-arm-64bit` (`arm64`), stdlib `decimal` + `sqlite3`

> **Data provenance note:** All numerical results below distinguish **actual observed execution measurements** (test counts, SHA-256 hashes, discrepancies, latency/throughput) from **synthetic input fixtures** (hand-calculated deterministic scenarios and fixed-seed jump-diffusion stress paths). No live market data, customer records, real wallets, or credentials were used.

## 1. Acceptance Criteria Mapping (Plan Section 5)

| Acceptance Criterion | Status | Observed Evidence | Raw Artifact |
|---|---|---|---|
| Funding and ledger reconcile at configured precision (`quote_decimals=8`, `tolerance=0.00000000`) | **PASS** | `0.00000000` wallet/component, wallet/ledger, and equity discrepancies across all scenarios; exact `0.00000000` net funding across matched long/short accounts; `0.00000000` discrepancy vs independent reference oracle (`oracle.py`). | `reports/reference_baseline.json`, `reports/integration_scenarios.json` |
| Liquidation triggers match reference policy | **PASS** | Closed-form boundary test (`test_liquidation_trigger_matches_closed_form_oracle_boundary`) confirms `MARGIN_WARNING` above $P_{\text{liq}} = 47368.42105263$ and `LIQUIDATED` at breach. Price-gap scenario (`integration_gap_shortfall_dup_funding`) transitions `acct_long` (`HEALTHY -> LIQUIDATING -> INSOLVENT_SHORTFALL`) at `$42,000.00` (`P_liq = 46368.42105263`), booking `$210.00` liquidation fee and `$2,260.00` insurance shortfall with exact reconciliation. | `reports/integration_scenarios.json`, `tests/test_integration_scenarios.py` |
| Replay deterministic | **PASS** | SQLite replay verified (`replay_verified=true`) across all fixture scenarios (`run_1d323740ec0bee13`, `run_14b728975f240f3a`, `run_35e900ab07bb1179`) and repeated seeded stochastic runs (`seed=42`, 48 steps) producing identical `state_hash` (`744617d6...6a77d3`) and `ledger_hash` (`1fca3610...843742`). | `reports/benchmark_results.json`, `reports/acceptance_summary.json` |
| All required test scenarios pass in supported environment | **PASS** | `14 / 14` automated tests passed (`0` failures, `0` errors, `0` skipped) in `0.021s` via `python3 -m unittest discover -s tests -v`. | `reports/acceptance_summary.json` |
| README documents setup, demo, validation, assumptions, and limitations | **PASS** | Documented in `README.md`, `docs/architecture.md`, `docs/contracts.md`, `docs/integration.md`, `docs/runbook.md`, and `docs/adr/0001-decimal-accounting-and-ledger-architecture.md`. | `README.md`, `docs/` |
| No real transactions, customer data, credentials, or proprietary artifacts | **PASS** | Offline mock adapters only; `VenueAdapter.submit_live_order()` raises `ERR_LIVE_TRADING_DISABLED`; all fixtures synthetic. | `tests/test_boundaries_and_operations.py` |

## 2. Test & Validation Matrix Coverage (Plan Section 4)

| Test Area | Required Scenario | Automated Tests | Observed Result |
|---|---|---|---|
| Domain correctness | Long/short funding symmetry | `test_reference_hand_calculated_fixture_matches_oracle`, `test_long_short_funding_symmetry_positive_and_negative_rates`, `test_funding_index_price_basis_policy` | Exact `0.00000000` sum across positive, negative, fractional, and zero funding rates; matches `oracle_funding_cashflow` at `0` tolerance. |
| Integration and resilience | Price gaps, margin shortfall, and duplicate funding | `test_price_gap_margin_shortfall_and_duplicate_funding_fixture`, `test_liquidation_trigger_matches_closed_form_oracle_boundary`, `test_reorged_collateral_and_non_absorbed_bad_debt_policy` | Duplicate funding ignored (`duplicate_funding_ignored=1`), pending finality held (`collateral_pending_finality=1`), reorged deposit dropped (`collateral_reorged=1`), price-gap bad debt `$2,260.00` absorbed and reconciled. |
| Boundary and failure behavior | Partial close and contract multiplier | `test_boundary_partial_close_multiplier_fixture`, `test_position_flip_realizes_pnl_and_resets_entry`, `test_insufficient_initial_margin_rejection_is_atomic`, `test_invalid_fixtures_fail_explicitly` | Fractional (`0.1`) and large (`10`) multipliers, weighted average entry (`3075.00`), entry preservation on partial close, atomic IMR rollback (`state_hash` unchanged), explicit typed errors for invalid inputs. |
| Reproducibility | Same versioned inputs/configuration and fixed seed | `test_stochastic_seeded_reproducibility_and_replay`, `scripts/generate_reports.py` | Repeated runs with `seed=42` yield identical `state_hash` (`744617d6a68c97544a06dcf07d7c92fe0a315204814db1f9e12e4e96466a77d3`) and `ledger_hash`. |
| Operational review | Missing config, unsupported inputs, restart/rerun | `test_operational_missing_config_and_live_trading_guardrail`, `test_cli_run_replay_and_missing_config_exit_code` | Missing config exits `1` with JSON `ERR_CONFIG_NOT_FOUND` (no silent success); SQLite CLI replay exits `0` with verified hash match. |

## 3. Observed Micro-Benchmark (Synthetic Seeded Stream)

Measured on `macOS-26.5.1-arm64` / Python `3.9.6` using `seed=7` (`567` synthetic events: collateral deposits, trades, 500 hourly mark/index price ticks, and 62 scheduled 8-hour funding events):

- **Elapsed time (observed):** `18.31 ms`
- **Throughput (observed):** `30,967.5 events/sec`
- **Ledger entries generated:** `69`
- **Post-benchmark reconciliation:** `passed = true` (`tolerance = 0.00000000`)

## 4. Explicitly Untested / Out-of-Scope Capabilities

The following capabilities were **not run / not implemented** by design (consistent with Plan Section 1):

- **PostgreSQL storage backend:** Not tested; SQLite (`sqlite3`) is the verified persistence and replay backend in this environment.
- **Inverse (coin-margined) and quanto perpetual contracts:** Explicitly unsupported (`ERR_UNSUPPORTED_CONTRACT_TYPE`).
- **Venue-specific liquidation engines:** Tiered maintenance margin brackets, partial liquidation ladders, auto-deleveraging (ADL), and orderbook slippage impact models are out of scope.
- **Live exchange API / funded wallet integration:** Permanently disabled (`ERR_LIVE_TRADING_DISABLED`).
