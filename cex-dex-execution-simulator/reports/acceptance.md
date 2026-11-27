# Acceptance Verification Report — CEX-DEX Execution Simulator

> **Data provenance note:** All numerical outputs below are measured directly from offline synthetic fixtures in `data/fixtures/` executed on this environment. They represent educational/research simulation observations, **not** live market spreads or actionable trading profit.

## 1. Runtime Environment & Reproducibility Metadata

- **Package version:** `0.1.0` (schema `1.0.0`)
- **Python version:** `3.9.6`
- **Platform:** `macOS-26.5.1-arm64-arm-64bit`
- **Reference input SHA-256:** `4148c52637fa894d93744265bf99af067b9fde1a78510cc528be905e4b9b5a9e`
- **Default config SHA-256:** `607d3fa47c0345034950edac12f3203653266f27b4684b73b483a6d06af782af`
- **Reference logical output SHA-256:** `c92901d739a25e1ae03c91c9ce754cac678b0c44781b71ccac406562757f9922`
- **Optional `simpy` backend:** Not run (optional extra `simpy` not installed in offline environment; `stdlib_heap` scheduler verified)
- **Optional `polars` exporter:** Not run (optional extra `polars` not installed in offline environment; JSON/dict comparison verified)

## 2. Acceptance Criteria Mapping

| Criterion (from `plan.md`) | Status | Evidence |
|---|---|---|
| All legs reconcile or remain explicitly unresolved | **PASS** (`True`) | Verified across all 7 scenarios in `reports/demo_comparison.json` and `tests/test_core_domain.py` |
| Report net cost including settlement and gas | **PASS** | Hand-calculated oracle exact match (`tolerance=0` atomic units) in `reports/reference_baseline.json` (CEX fee `2.0000` USDC, DEX LP fee `5.9996` USDC, gas `6.0000` USDC, settlement delay `36000 ms`) |
| No fill beyond available liquidity | **PASS** | `tests/test_core_domain.py::test_cex_never_fills_beyond_available_liquidity`, `test_dex_never_fills_beyond_pool_reserves_and_enforces_slippage`, and `boundary_exact_liquidity_exhaustion` |
| No negative available inventory | **PASS** (`True`) | `tests/test_inventory_invariants.py`, `invalid/negative_inventory.json` (`INSUFFICIENT_INVENTORY`), and `boundary/zero_available_inventory.json` |
| One leg rejects, chain reorg, and delayed confirmation | **PASS** | `one_leg_reject`, `delayed_confirmation_and_reorg`, `reorg_with_recovery` in `tests/test_core_domain.py` |
| Stale quotes and decimal mismatch | **PASS** | `stale_quotes` (`STALE_QUOTE` rejection) and `invalid/decimal_mismatch.json` (`DECIMAL_MISMATCH`) in `tests/test_integration_scenarios.py` |
| Reproducibility (versioned inputs + fixed seed) | **PASS** (`det=True`, `stoch=True`) | Bit-for-bit identical `logical_output_sha256` on rerun; 20-trial stochastic seed `20260401` matches identically (`reports/stochastic_sensitivity.json`) |
| Operational review (missing config, unsupported inputs) | **PASS** | `missing_config` -> `CONFIG_ERROR`; `unsupported_venue` -> `UNSUPPORTED_INPUT`; CLI exits non-zero (`2`) with structured JSON on `stderr` |
| Unit & integration test suite | **PASS** (21 tests, 0 failures, 0 errors) | `python3 -m unittest discover -s tests -v` |
| No live keys, real orders, customer data, or proprietary artifacts | **PASS** | Pure offline mock/file adapters; zero network/wallet dependencies |

## 3. Measured Synthetic Scenario Comparison (`reports/demo_comparison.json`)

| Scenario | Reconciled | Unresolved | Avg Settlement Delay | Fees (USDC) | Gas (USDC) | Net Quote PnL (USDC) | Net Execution Shortfall (USDC) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `reference_atomic_arb` | 1/1 | 0 | 36000 ms | 7.9995 | 6.0000 | 5.8023 | -5.8023 |
| `reorg_with_recovery` | 1/1 | 0 | 60000 ms | 7.9995 | 18.0000 | -6.1976 | 6.1976 |
| `one_leg_reject` | 0/1 | 1 | 24000 ms | 5.9701 | 7.5000 | -44.0691 | 44.0691 |
| `delayed_confirmation_and_reorg` | 0/2 | 2 | 18000 ms | 15.9213 | 18.0000 | -23.9810 | 23.9810 |
| `stale_quotes` | 1/2 | 0 | 18000 ms | 7.9995 | 6.0000 | 5.8023 | -5.8023 |
| `boundary_exact_liquidity_exhaustion` | 0/1 | 1 | 36000 ms | 5.9438 | 6.0000 | -3564.1938 | 3564.1938 |
| `boundary_zero_available_inventory` | 1/2 | 0 | 18000 ms | 7.9995 | 6.0000 | 5.8023 | -5.8023 |

## 4. Fixed-Seed Stochastic Sensitivity (`reports/stochastic_sensitivity.json`)

- **Base scenario:** `reference_atomic_arb`
- **Config:** `stochastic-delay-stress-v1` (`seed=20260401`, `num_trials=20`)
- **Reorg trials triggered:** `1` / `20`
- **Mean / Max settlement delay:** `46200 ms` / `84000 ms`
- **Mean gas cost:** `8.5595 USDC`
- **Mean / Min / Max net quote PnL:** `3.2428` / `1.2213` / `6.3867 USDC`

## 5. Untested / Optional Capabilities

- **`simpy` optional scheduler backend:** Not run (optional extra `simpy` not installed in offline environment; `stdlib_heap` scheduler verified).
- **`polars` optional DataFrame exporter:** Not run (optional extra `polars` not installed in offline environment; JSON/dict comparison verified).
- **Rust optional acceleration:** Out of scope for this Python prototype; pure Python integer math runs all 7 scenarios + 20 Monte Carlo trials in well under 1 second.
- **Live CEX/DEX execution, mempool RPCs, funded wallets:** Explicitly excluded by project scope.
