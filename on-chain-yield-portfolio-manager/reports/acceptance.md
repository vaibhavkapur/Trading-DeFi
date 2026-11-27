# Acceptance Report — On-Chain Yield Portfolio Manager

**Project:** 31 of 67 (`on-chain-yield-portfolio-manager`, v0.1.0)  
**Schema Version:** `1.0.0`  
**Validation Environment:** Python `3.9.6`, `macOS-26.5.1-arm64-arm-64bit`, offline stdlib runtime (`polars_available: false`)  
**Validation Command:** `python3 -m unittest discover -s tests -v && PYTHONPATH=src python3 -m yield_pm demo && PYTHONPATH=src python3 -m yield_pm benchmark`

---

## 1. Project-Specific Acceptance Criteria Matrix

| # | Acceptance Criterion (`plan.md` §5) | Status | Verification Evidence |
|---|---|---|---|
| 1 | **All allocations within constraints** | **PASS** | Enforced by hard post-condition guard `_assert_constraints_satisfied()` in `src/yield_pm/allocator.py`; verified by `test_multi_market_allocation_satisfies_every_constraint` (`tests/test_allocator_and_conservation.py`) and `reports/demo_run_output.json` (`aave-v3` combined 4500 bps <= 4500 bps, max market 3500 bps <= 3500 bps, max pool share 1000 bps <= 1000 bps, idle 1000 bps within [1000, 5000] bps, paused `euler-frontier-usdc` excluded). |
| 2 | **Net yield includes fees and idle capital** | **PASS** | Hand-calculated oracle verified with 0 unit / 0 bps tolerance in `test_hand_calculated_reference_oracle_exact_match` (`reports/reference_baseline_result.json`: 4,200 USDC gross − 360 USDC fees − 15 USDC gas = 3,825 USDC net over 100,000 USDC including 20,000 USDC idle = 382 bps net APY). Multi-market demo (`reports/demo_run_output.json`): 604 bps gross -> 528 bps net after 533.68 USDC fees, 91.00 USDC gas, and 100,000 USDC idle cash. |
| 3 | **Stress results show unredeemable balances** | **PASS** | Verified by `test_stress_withdrawals_expose_unredeemable_balances_and_reason_codes` (`tests/test_stress_and_proposals.py`) and `reports/demo_run_output.json`: all 4 stress scenarios explicitly report per-market and aggregate `total_unredeemable_units` (`73.75k`, `501.27k`, `167.67k`, `676.33k` USDC) with explicit reason codes (`PAUSED`, `ORACLE_MISSING`, `LIQUIDITY_EXHAUSTED`, `TX_CAP`, `PRINCIPAL_LOSS_HAIRCUT`). |
| 4 | **All required test scenarios pass (or unavailable deps marked not run)** | **PASS** | All **23/23** unit and integration tests pass in `0.290s` covering every scenario in the `plan.md` §4 matrix (see Section 2 below). Unavailable optional dependency (`polars`) is explicitly documented as **Not Run** in Section 4 below. |
| 5 | **README documents setup, demo, validation, assumptions, limitations, and distinguishes observations vs. synthetic fixtures** | **PASS** | Documented in `README.md`, `docs/runbook.md`, `docs/architecture.md`, `docs/contracts.md`, and `docs/integration.md`. |
| 6 | **No real transactions, customer data, credentials, or proprietary artifacts** | **PASS** | Static inspection confirms zero wallet/RPC/signing libraries, `execution_mode == "PAPER_ONLY"` enforced by `validate_run_config()`, all fixtures synthetic with explicit provenance, and zero secrets/PII. |

---

## 2. Test and Validation Matrix Mapping (`plan.md` §4)

| Test Area | Required Scenario | Automated Tests & Evidence | Outcome |
|---|---|---|---|
| **Domain correctness** | Rate shock, paused withdrawal, missing oracle | `tests/test_yield_domain.py`: `test_hand_calculated_reference_oracle_exact_match`, `test_rate_shock_downside_and_kink_spike`, `test_paused_withdrawal_blocks_redemption_and_raises_when_strict`, `test_missing_oracle_blocks_withdrawal_and_raises_when_strict`, `test_compounding_increases_yield_and_optimizes_manual_compound_gas`, `test_epoch_tx_cooldown_and_liquidity_caps` | **PASS** (0 unit diff vs oracle) |
| **Integration and resilience** | Rounding and portfolio conservation | `tests/test_allocator_and_conservation.py`: `test_rounding_and_portfolio_conservation_across_odd_and_prime_balances`, `test_multi_market_allocation_satisfies_every_constraint`; `reports/demo_run_output.json` (`conservation_delta_units: 0`) | **PASS** (`0` base units lost across all prime/odd balances) |
| **Boundary and failure behavior** | Infeasible allocation | `tests/test_allocator_and_conservation.py`: `test_infeasible_allocation_inverted_idle_bounds`, `test_infeasible_allocation_caps_too_tight_for_deployment`, `test_infeasible_allocation_all_markets_paused`, `test_infeasible_allocation_pinned_position_exceeds_deployable_cap` | **PASS** (explicit `InfeasibleAllocationError` + diagnostic details) |
| **Reproducibility** | Same versioned inputs/config & fixed seed | `tests/test_stress_and_proposals.py`: `test_reproducibility_identical_logical_output_across_reruns`; `reports/benchmark_results.json` (`all_deterministic: true`, `all_conserved: true` across 9 seeded runs) | **PASS** (byte-identical JSON & SHA-256 digests) |
| **Operational review** | Missing config, unsupported inputs, rerun | `tests/test_adapters_and_validation.py` + `tests/test_stress_and_proposals.py::test_cli_demo_validate_and_error_exit_codes` (exit code `2` with structured JSON stderr on missing config, live execution mode, unsupported schema, pending finality, float units) | **PASS** (no silent success) |

---

## 3. Measured Benchmark Summary (`reports/benchmark_results.json`)

Measured on `Python 3.9.6` (`macOS-26.5.1-arm64`), `config/default.json` (`config_digest: 88e8f9f6...`), 5,000,000 USDC synthetic portfolio across 3 fixed seeds (`20260401`, `20260402`, `20260403`):

| Market Count | Seed | Elapsed (ms) | Deterministic Replay | Conservation Delta | Net APY (bps) |
|---:|---:|---:|:---:|---:|---:|
| 8 | 20260401 | 7.043 | `true` | 0 | 521 |
| 8 | 20260402 | 0.597 | `true` | 0 | 691 |
| 8 | 20260403 | 0.603 | `true` | 0 | 541 |
| 25 | 20260401 | 1.500 | `true` | 0 | 708 |
| 25 | 20260402 | 1.303 | `true` | 0 | 711 |
| 25 | 20260403 | 1.372 | `true` | 0 | 732 |
| 50 | 20260401 | 2.340 | `true` | 0 | 752 |
| 50 | 20260402 | 2.306 | `true` | 0 | 714 |
| 50 | 20260403 | 2.253 | `true` | 0 | 747 |

*(First-iteration timing of 7.043 ms includes one-time `Decimal` / `platform` warmup; steady-state 50-market allocation + paper proposal completes in ~2.3 ms.)*

---

## 4. Explicitly Untested / Out-of-Scope Capabilities

| Capability | Status | Reason |
|---|---|---|
| Optional `polars` DataFrame materialization (`TabularExportAdapter.to_polars_dataframe`) | **NOT RUN (dependency absent)** | `polars` is an optional extra not installed in the offline Python 3.9.6 environment (`polars_available: false`); fallback `to_rows()` and explicit `ERR_POLARS_NOT_INSTALLED` error path ARE tested and passing. |
| `pytest` runner execution | **NOT RUN (dependency absent)** | Standard library `unittest` ran all 23 tests; `pyproject.toml` includes `[tool.pytest.ini_options]` for environments with `pytest` installed. |
| Live RPC ingestion, wallet signing, mainnet/testnet execution | **OUT OF SCOPE / DISABLED** | Explicitly prohibited by `plan.md` scope and enforced by `execution_mode == "PAPER_ONLY"`. |
| Endogenous pool-rate impact optimization & cross-asset swap routing | **OUT OF SCOPE** | Documented prototype limitation in `docs/architecture.md` and `README.md`. |
