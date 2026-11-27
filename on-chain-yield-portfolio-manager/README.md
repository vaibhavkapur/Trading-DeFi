# On-Chain Yield Portfolio Manager

Offline educational and research prototype for comparing hypothetical DeFi lending allocations under liquidity, concentration, and protocol risk constraints.

> **Execution Mode:** Strictly `PAPER_ONLY` (offline simulation and synthetic fixtures only; no funded wallets, live RPC broadcasting, customer data, or production credentials).

## Overview

The On-Chain Yield Portfolio Manager models net lending yields, discrete compounding, gas costs, withdrawal restrictions, constrained portfolio allocation, stress redemptions, and approval-bound paper rebalancing proposals.

Key design guarantees:
- **Exact integer token accounting:** All token balances, liquidity caps, fees, yields, and gas costs use exact Python `int` base units (e.g., `1_000_000` = `1.000000 USDC`) with zero-dust portfolio conservation (`conservation_delta_units == 0`).
- **Strict adapter/domain separation:** Protocol payload normalizers (`AaveV3SyntheticAdapter`, `CompoundV3SyntheticAdapter`, `ERC4626VaultSyntheticAdapter`, `SyntheticFixtureAdapter`) live in `src/yield_pm/adapters.py`, isolated from zero-I/O pure domain modules (`yield_model.py`, `allocator.py`, `stress.py`, `proposal.py`).
- **Explicit finality & oracle validation:** Rejects non-finalized states (when required), missing or stale oracles, negative/non-integer units, asset mismatches, and infeasible constraint sets with typed errors and non-zero exit codes.
- **Approval-bound paper proposals:** Generates deterministic SHA-256 content-addressed proposals (`status="PENDING_APPROVAL"`, `execution_mode="PAPER_ONLY"`, `live_execution_disabled=True`) with `WITHDRAW` actions ordered before `DEPOSIT` actions.

## Quickstart & Setup

Requires **Python >= 3.9** (zero mandatory third-party runtime dependencies; see [ADR-0002](docs/adr/0002-zero-dependency-core-and-optional-polars.md)).

```bash
cd on-chain-yield-portfolio-manager

# 1. Run full unit and integration test suite (23 tests)
python3 -m unittest discover -s tests -v

# 2. Run the reproducible end-to-end demo (writes raw JSON reports into reports/)
PYTHONPATH=src python3 -m yield_pm demo

# 3. Validate canonical fixtures against contracts
PYTHONPATH=src python3 -m yield_pm validate \
  --fixture data/fixtures/synthetic_lending_markets.json \
  --config config/default.json

# 4. Run reproducibility and latency benchmarks
PYTHONPATH=src python3 -m yield_pm benchmark
```

Optional extras (`polars` tabular export adapter and `pytest`):
```bash
python3 -m pip install -e ".[polars,dev]"
```

## Example Output (Measured on Synthetic Fixtures)

> **Distinction between fixtures and observations:** All market rates, liquidity pools, and portfolio balances below are **synthetic fixtures** (`data/fixtures/`). The numerical results, latency timings, and conservation checks below are **actual measured observations** produced by running the prototype on `Python 3.9.6` (`macOS-26.5.1-arm64`).

### 1. Hand-Calculated Reference Oracle (`reference_hand_calc.json`)

- **Portfolio:** `100,000 USDC` (`100_000_000_000` base units), 365-day horizon, 1 annual compounding period, 20% minimum idle reserve.
- **Measured vs. Hand-Calculated Oracle:** Exact match with **0 unit discrepancy** and **0 bps discrepancy** (`reports/reference_baseline_result.json`):
  - `ref-aave-usdc`: `50,000 USDC` allocated -> `2,690 USDC` net yield (`538 bps` net APY)
  - `ref-comp-usdc`: `30,000 USDC` allocated -> `1,135 USDC` net yield (`378 bps` net APY)
  - Idle reserve: `20,000 USDC` (`0` yield)
  - Portfolio net yield (after `360 USDC` fees, `15 USDC` gas, and `20,000 USDC` idle capital): `3,825 USDC` -> **`382 bps` net APY**.

### 2. Multi-Protocol Synthetic Demo (`synthetic_lending_markets.json`, `config/default.json`)

Measured run ID `run-6e565e46f9143d80` / proposal ID `prop-814e17e3913e6405` (`reports/demo_run_output.json`):

| Market | Protocol | Target (USDC) | Weight | Pool Share | Net APY | Binding Constraint / Status |
|---|---:|---:|---:|---:|---:|---|
| `morpho-steakhouse-usdc` | `morpho-blue` | 350,000.00 | 35.00% | 4.03% | 6.94% | `MAX_MARKET_WEIGHT` (35%) |
| `aave-v3-prime-usdc` | `aave-v3` | 333,333.33 | 33.33% | 10.00% | 5.47% | `MAX_POOL_SHARE` (10%) |
| `aave-v3-eth-usdc` | `aave-v3` | 116,666.67 | 11.67% | 0.27% | 4.86% | `MAX_PROTOCOL_WEIGHT` (`aave-v3` = 45%) |
| `comp-v3-eth-usdc` | `compound-v3` | 100,000.00 | 10.00% | 0.32% | 4.63% | `MIN_IDLE_RESERVE` |
| `spark-eth-usdc` | `spark-lend` | 0.00 | 0.00% | 0.00% | — | Lower risk-adjusted net APY |
| `euler-frontier-usdc` | `euler-v2` | 0.00 | 0.00% | 0.00% | — | Excluded: `MARKET_PAUSED` |
| **Idle Reserve** | — | **100,000.00** | **10.00%** | — | **0.00%** | `min_idle_reserve_bps = 1000` |

- **Conservation:** `900,000.000000 + 100,000.000000 = 1,000,000.000000 USDC` (`conservation_delta_units = 0`).
- **30-Day Yield Breakdown:** Gross `4,963.70 USDC` (`604 bps`) − Protocol Fees `533.68 USDC` − Gas `91.00 USDC` = Net **`4,339.01 USDC`** (**`528 bps` portfolio net APY** including idle capital; `460 bps` risk-adjusted).

### 3. Stress Withdrawal Results (`stress_scenarios.json`)

| Scenario | Redemption Demand | Net Redeemed (USDC) | Unredeemable Balance (USDC) | Liquidity Coverage | Primary Blockers |
|---|---:|---:|---:|---:|---|
| `rate-shock-downside` | 35% (350k) | 349,852.50 | 73,750.00 | 99.95% | `LIQUIDITY_EXHAUSTED` (Morpho) |
| `paused-withdrawal-liquidity-run` | 60% (600k) | 498,497.33 | 501,266.67 | 83.08% | `PAUSED` (Morpho), `LIQUIDITY_EXHAUSTED` |
| `missing-oracle-freeze` | 50% (500k) | 499,918.00 | 167,666.67 | 99.98% | `ORACLE_MISSING` (Compound), `TX_CAP`, `LIQUIDITY_EXHAUSTED` |
| `severe-protocol-tail-event` | 75% (750k) | 316,476.67 | 676,333.33 | 42.19% | `PAUSED`, `ORACLE_MISSING`, `PRINCIPAL_LOSS_HAIRCUT` (7k USDC) |

## Documentation & Evidence

- **Acceptance Evidence:** [reports/acceptance.md](reports/acceptance.md)
- **Architecture & Invariants:** [docs/architecture.md](docs/architecture.md)
- **Input/Output Data Contracts & Error Codes:** [docs/contracts.md](docs/contracts.md)
- **Integration Boundaries & Licenses:** [docs/integration.md](docs/integration.md)
- **Operator & Developer Runbook:** [docs/runbook.md](docs/runbook.md)
- **ADRs:** [ADR-0001](docs/adr/0001-integer-units-and-adapter-boundaries.md), [ADR-0002](docs/adr/0002-zero-dependency-core-and-optional-polars.md)
- **Raw Versioned Reports:** `reports/reference_baseline_result.json`, `reports/demo_run_output.json`, `reports/paper_proposal_latest.json`, `reports/raw_adapter_normalization.json`, `reports/benchmark_results.json`

## Assumptions & Known Limitations

- **Variable yield & protocol loss risk:** Lending APRs, borrow demand, utilization, and reward emissions are variable; smart contract exploits, bad debt, governance freezes, or stablecoin depegs can cause partial or total loss of principal.
- **Single-asset pool universe:** Each allocation run evaluates markets denominated in the portfolio's `base_asset` (e.g., USDC); cross-asset FX hedging and DEX swap slippage are out of scope.
- **Static marginal rate impact:** The greedy allocator ranks markets using snapshot APR and kinked shock models without endogenously re-solving pool utilization curves for the portfolio's own deposit delta (mitigated via `max_pool_share_bps`).
- **Optional Polars export untested in base environment:** Because `polars` is not installed in the base Python 3.9.6 offline environment (`polars_available: false`), `TabularExportAdapter.to_polars_dataframe()` is tested for its explicit `ERR_POLARS_NOT_INSTALLED` error path rather than live Polars DataFrame materialization.
- **No live execution:** Live wallet management, transaction signing, RPC broadcasting, customer records, and production credentials are intentionally excluded.
