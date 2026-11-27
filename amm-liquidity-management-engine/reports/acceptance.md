# Acceptance Report — AMM Liquidity Management Engine

**Schema Version:** `1.0.0`  
**Verified Environment:** Python `3.9.6` on macOS (zero external runtime dependencies; see `requirements.lock`)  
**Verification Date:** 2026-11-27

## 1. Test and Validation Matrix Evidence

| Test Area | Required Scenario | Status | Automated Evidence | Raw Artifact |
|---|---|---|---|---|
| Domain correctness | Price crosses range boundaries | **PASS** | `tests/test_pool_swaps_and_boundaries.py::TestPoolSwapsAndBoundaries::test_price_crosses_lower_and_upper_range_boundaries` and `test_tick_crossing_active_liquidity_conservation` | `reports/scenario_validation_report.json` (`scenarios.boundary_crossing`) |
| Integration and resilience | Zero fee and no price change scenarios | **PASS** | `tests/test_integration_scenarios.py::TestIntegrationScenarios::test_zero_fee_scenario` and `test_no_price_change_zero_swaps_and_roundtrip` | `reports/scenario_validation_report.json` (`scenarios.zero_fee_roundtrip`) |
| Boundary and failure behavior | Token decimal and rounding precision | **PASS** | `tests/test_decimal_precision_and_rebalance_costs.py::TestDecimalPrecisionAndRebalanceCosts::test_wbtc8_usdc6_asymmetric_decimal_fixture`, `test_zero_decimal_vs_18_decimal_and_dust_rejection`, and `tests/test_math_clmm.py::test_protocol_favorable_rounding_direction` | `reports/scenario_validation_report.json` (`scenarios.decimal_precision_wbtc_usdc`) |
| Reproducibility | Versioned inputs/config and fixed seed (`seed=42`) | **PASS** | `tests/test_integration_scenarios.py::test_policy_comparison_and_replay_determinism` and CLI `verify-replay` (`status: deterministic_match`) | `reports/policy_comparison_report.json` |
| Operational review | Missing config, invalid inputs, unsupported venues, rerun | **PASS** | `tests/test_validation_and_contracts.py` (8 negative fixture cases + adapter errors) and `tests/test_cli_and_operational.py` (exit code `2` with structured JSON errors) | `data/fixtures/invalid_inputs.json` |

## 2. Project-Specific Acceptance Criteria

| Acceptance Criterion | Status | Evidence & Measured Observation |
|---|---|---|
| Position balances reconcile to reference fixtures | **PASS** | `reference-hand-calculated-v1` (18/18 decimals, `L=1000`, `[-600, 600]`, 2 swaps) reconciled against independent continuous `Decimal` analytical oracle with max absolute deviation `8.27e-19` human tokens (< 1 wei; tolerance `1e-6`). Evidence: `reports/reference_baseline.json`, `test_reference_hand_calculated_fixture_reconciliation`. |
| Report fee income and loss vs hold benchmark | **PASS** | `EvaluationMetrics` and `PositionSnapshot` report `total_fee_income_token1`, `final_hodl_value_token1`, `final_impermanent_loss_token1`, `net_pnl_token1`, and `pnl_vs_hodl_token1` at every step and in policy summary tables. Evidence: `reports/policy_comparison_report.json`. |
| All rebalances include modeled costs | **PASS** | Every `RebalanceEvent` records explicit `gas_cost_token1`, `swap_cost_token1`, and `total_cost_token1 == gas + swap`. Verified conservation (`val_before - val_after ≈ swap_cost`) across both `compound_fees=False` and `compound_fees=True` in `test_rebalance_value_conservation_and_fee_compounding_no_double_count`. |
| All required test scenarios pass in supported environment | **PASS** | `python3 -m unittest discover -s tests -v`: **23 tests passed, 0 failed, 0 skipped** (`0.354s`). All 5 canonical fixtures passed `amm_engine.cli validate`. |
| README documents setup, demo, validation, assumptions, and limitations | **PASS** | Documented in `README.md`, `docs/runbook.md`, `docs/architecture.md`, `docs/contracts.md`, and `docs/integration.md`, explicitly distinguishing synthetic fixture observations from live yields. |
| No real transactions, customer data, credentials, or proprietary artifacts | **PASS** | Verified zero live RPC calls, zero funded wallets, zero credentials, zero external runtime dependencies, and strictly offline/mock adapters. |

## 3. Measured Summary Results (Synthetic Fixtures)

### Reference Baseline (`reference-hand-calculated-v1`)
- Run ID: `run-991a0d9ef498` (see `reports/reference_baseline.json`)
- Max absolute balance difference vs. continuous analytical oracle: `8.274192642122087989400272035E-19` human tokens (tolerance: `1e-6`)
- Swap 1 fee (`0.30%` of `10 TKA`): `0.030000` TKA; Swap 2 fee (`0.30%` of `10 TKB`): `0.030000` TKB

### Policy Comparison (`weth-usdc-policy-comparison-seed42`, 120 hourly swaps)
- Configuration: `config/default_simulation.json` (`seed=42`, initial capital `$100,000`, gas `280k + 120k @ 25 gwei`, native ETH `$2,000`, swap fee `5 bps`, slippage `2 bps`)
- Measured deterministic outputs (`reports/policy_comparison_report.json`):

| Policy | Rebalances | In-Range % | Fee Income (USDC) | Rebalance Cost (USDC) | IL vs HODL (USDC) | Net P&L (USDC) | P&L vs HODL (USDC) | Run ID |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `passive_narrow_1200` | 0 | 95.8% | 256.33 | 0.00 | -22.69 | 750.91 | 233.64 | `run-935a28d20402` |
| `periodic_every_24_steps` | 5 | 78.3% | 218.37 | 239.81 | -16,821.12 | -16,208.75 | -16,702.76 | `run-3eab35847906` |
| `threshold_edge_100pct` | 2 | 98.3% | 268.33 | 104.24 | -6,341.53 | -5,598.47 | -6,113.20 | `run-ff8f3cfdb397` |
| `threshold_proactive_80pct` | 2 | 100.0% | 271.09 | 94.75 | -4,183.57 | -3,433.78 | -3,952.48 | `run-6fc930a02a81` |

## 4. Explicitly Untested / Out-of-Scope Capabilities

| Capability | Status | Rationale |
|---|---|---|
| Optional Rust math acceleration kernel | **Not implemented / Not run** | Optional per `plan.md`; Python exact integer implementation executes 23 tests in `0.35s` with < 1 wei accuracy |
| Optional Solidity testnet deployment / Foundry tests | **Not implemented / Not run** | Optional per `plan.md`; `forge`/`solc` not installed in local environment and testnet execution excluded from offline prototype |
| Live mainnet RPC indexing & real-time mempool/MEV ordering | **Explicitly out of scope** | Excluded by `plan.md`; live venues are explicitly rejected (`UNSUPPORTED_VENUE`) |
| Multi-pool routing and cross-venue CEX-DEX hedging | **Not implemented** | Deferred to sibling `Trading-DeFi` projects via documented adapter interfaces (`docs/integration.md`) |
