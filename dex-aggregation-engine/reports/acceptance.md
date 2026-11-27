# Acceptance Report — DEX Aggregation Engine

**Runtime environment observed:** `macos` / `aarch64` (`rustc 1.99.0`, `cargo 1.99.0`, `Python 3.9.6`, offline mode).  
**Schema version:** `1.0.0` | **Crate version:** `0.1.0`  
**Important distinction:** All pool snapshots and swap requests below are **synthetic offline fixtures** (`data/fixtures/*.json`). All numbers reported in the Evidence columns are **actual measured outputs** from running `cargo test --offline`, `./scripts/run_demo.sh`, and `python3 scripts/verify_reference.py` on this machine.

## 1. Acceptance Criteria Mapping (`plan.md` Section 5)

| # | Acceptance Criterion | Status | Verification Method & Measured Evidence |
|---|---|---|---|
| 1 | Output never below approved min-out in successful simulations | **PASS** | `AtomicExecutionSimulator::execute` enforces `total_gross_out >= quote.min_amount_out` prior to state commit (`src/execution/mod.rs`). Verified by `quote_expiry_and_min_output_guard_enforced_atomically`, `seeded_drift_stress_never_violates_min_out_and_is_reproducible` (60 deterministic seeded reserve-drift trials: every successful execution satisfied `realized_gross_out >= min_amount_out`, every failing trial preserved exact `pre_state_checksum`), and all 4 simulation reports in `reports/*_sim.json`. |
| 2 | Best route matches small oracle within stated tolerance | **PASS** | Stated tolerance: `<= 1 bps` shortfall on `net_amount_out`. Measured on `small_graph_oracle.json` (`reports/small_graph_oracle_sim.json`, 4 paths, 202 exhaustive allocations): `router_net_amount_out = 71009680896957387329` vs `oracle_net_amount_out = 71009680896957387329` (**0 wei / 0 bps shortfall**). Measured on `hand_calculated.json` (`reports/hand_calculated_sim.json`): **0 wei / 0 bps shortfall**. Verified by `tests/oracle_and_boundaries.rs` (3/3 passed, including `reference_scenario.json` and narrow-V3 split boundary). |
| 3 | Report net output and gas assumptions | **PASS** | Every `RouteQuote` and `SimulationReport` explicitly emits `gross_amount_out`, `gas_cost_out_units`, `net_amount_out`, `min_amount_out`, `price_impact_bps`, and `gas_summary` (`base_tx_gas`, `swap_gas`, `total_gas_units`, `gas_price_wei`, `gas_cost_native_wei`, `native_token_decimals`, `native_token_price_in_out_e18`). Verified exact 0-wei agreement by independent Python verifier (`scripts/verify_reference.py`) across all 4 fixture reports. |
| 4 | All required test scenarios pass in the supported environment, or unavailable dependencies explicitly marked not run | **PASS** | All **17 / 17** Rust tests pass (`tests/domain_and_math.rs`: 6, `tests/integration_and_execution.rs`: 6, `tests/oracle_and_boundaries.rs`: 3, `tests/cli_and_operational.rs`: 2). Independent Python exact-math verifier passes 4/4 fixtures with 0-wei deviation. Optional Solidity testnet deployment is explicitly marked **Not Run** in Section 4 below (Foundry not installed; out of offline scope). |
| 5 | README documents setup, demo, validation, assumptions, and limitations; distinguishes actual observations vs synthetic fixtures/targets | **PASS** | Documented in `README.md`, `docs/contracts.md`, `docs/architecture.md`, `docs/integration.md`, and `docs/runbook.md`. |
| 6 | No real transactions, customer data, credentials, or proprietary artifacts | **PASS** | 100% synthetic offline fixtures, zero network calls, zero wallet keys/RPC credentials, clean original implementation. |

## 2. Test Matrix Evidence (`plan.md` Section 4)

| Test Area | Required Scenario | Automated Tests / Scripts | Measured Result |
|---|---|---|---|
| Domain correctness | Token decimal mismatches (0, 6, 8, 18) and depleted liquidity | `domain_and_math::token_decimal_mismatches_and_gas_scaling`, `depleted_liquidity_and_dust_inputs_rejected`, `hand_calculated_constant_product_reference_exact`, `concentrated_liquidity_multi_tick_crossing_both_directions` | **PASS** (6/6); `decimal_mismatch_sim.json` verified 0-wei exact (`gross=8235532`, `gas_cost=16334`, `net=8219198` WBTC base units) |
| Integration & resilience | Stale reserve updates and partial route failure | `integration_and_execution::stale_and_depleted_pools_are_skipped_with_diagnostics`, `stale_reserve_update_between_quote_and_execution_fails_atomically`, `partial_route_failure_rolls_back_state_atomically`, `quote_expiry_and_min_output_guard_enforced_atomically`, `gas_aware_routing_collapses_split_when_gas_is_expensive` | **PASS** (6/6); partial failure on final split leg preserves exact `pre_state_checksum` across all pools |
| Boundary & failure behavior | Compare route search to exhaustive small-graph oracle | `oracle_and_boundaries::router_matches_exhaustive_oracle_on_small_graph_within_tolerance`, `router_matches_exhaustive_oracle_on_reference_scenario`, `narrow_concentrated_pool_used_as_split_leg_even_when_100pct_exhausts_range` | **PASS** (3/3); **0 bps** shortfall across all oracle tests |
| Reproducibility | Same versioned inputs/config & fixed seed (`seed=42`) | `integration_and_execution::seeded_drift_stress_never_violates_min_out_and_is_reproducible`, `cli_and_operational::cli_simulate_and_replay_roundtrip_is_deterministic`, `dex-agg replay`, `reports/benchmark_reference.json` | **PASS**; `deterministic_across_runs=true` over 50 iterations; `REPLAY_OK quote_id=qt-aeac7960b23ab0a8 execution_id=ex-c462cc435feef0ba` |
| Operational review | Missing config, unsupported/invalid inputs, replay/rerun | `domain_and_math::validation_errors_and_missing_config_rejected`, `cli_and_operational::cli_rejects_missing_config_and_invalid_fixture_with_non_zero_exit` | **PASS** (2/2); explicit error codes & non-zero exit codes, no silent success |

## 3. Summary of Raw Machine-Readable Reports (`reports/`)

| Report File | Fixture | Quote ID | Execution ID | Legs | Gross Out | Gas Cost (out units) | Net Out | Oracle Shortfall |
|---|---|---|---|---:|---:|---:|---:|---:|
| `reports/hand_calculated_sim.json` | `hand_calculated.json` | `qt-2b8aa0c62e72006b` | `ex-bf3b24709643874b` | 1 | `493579017198530649` | `1500000000000000` | `492079017198530649` | `0 bps` |
| `reports/reference_scenario_sim.json` | `reference_scenario.json` | `qt-aeac7960b23ab0a8` | `ex-c462cc435feef0ba` | 4 | `97440511986468120339` | `11590000000000000` | `97428921986468120339` | `0 bps` (tested in unit suite) |
| `reports/small_graph_oracle_sim.json` | `small_graph_oracle.json` | `qt-7283f2da35b949a5` | `ex-7fc33963ffeb7c29` | 3 | `71019780896957387329` | `10100000000000000` | `71009680896957387329` | `0 bps` (202 oracle evals) |
| `reports/decimal_mismatch_sim.json` | `decimal_mismatch.json` | `qt-4d7dd7ac958b98ef` | `ex-9f46d618881fc167` | 1 | `8235532` | `16334` | `8219198` | N/A (single path) |
| `reports/benchmark_reference.json` | `reference_scenario.json` | `qt-aeac7960b23ab0a8` | — | 4 | `97440511986468120339` | `11590000000000000` | `97428921986468120339` | Mean latency `2397 us` (50 iters, min `2030 us`, max `4621 us`, deterministic) |

## 4. Explicitly Untested / Out-of-Scope Capabilities

| Capability | Status | Reason |
|---|---|---|
| Optional Solidity testnet router contract (`forge` / `anvil`) | **Not Run (Out of Scope)** | Optional per `plan.md`; Foundry toolchain is not installed in the offline test environment. |
| Live RPC / mainnet pool state ingestion & mempool broadcast | **Disabled / Excluded** | Excluded by `plan.md` scope (offline simulation and mock pools only; no funded wallets or live execution guarantees). |
| Additional AMM invariants (Curve StableSwap, Balancer weighted, RFQ) | **Not Implemented** | Outside M1–M4 scope; `PoolAdapter` trait documents clean extension point in `docs/integration.md`. |
