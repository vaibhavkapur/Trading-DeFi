# AMM Liquidity Management Engine

Deterministic concentrated-liquidity AMM (CLMM) simulation and range-policy evaluation prototype. Implements exact fixed-point integer position math (Q64.96 `sqrtPriceX96`, Q128.128 fee growth), multi-tick swap replay, impermanent loss vs. HODL benchmarking, and Passive / Periodic / Threshold range policies with modeled rebalance gas and swap costs.

> **Scope & Disclaimer:** Educational and research prototype for offline simulation only. Makes **no claim of sustainable yield**. Live capital, funded wallets, production RPC credentials, and real customer records are strictly out of scope.

## Core Capabilities

- **Exact CLMM Math (`src/amm_engine/math_clmm.py`):** Arbitrary-precision integer Q64.96 price math, tick-to-sqrt-price conversion, protocol-favorable rounding (`round_up` on mint, `round_down` on burn/fees), exact `compute_swap_step`, and an independent `Decimal` analytical oracle.
- **Swap Replay & Inventory Accounting (`src/amm_engine/pool.py`):** Multi-tick swap execution with Uniswap v3 tick-crossing `feeGrowthOutside` flipping, active liquidity conservation, out-of-range fee freezing, and HODL benchmark tracking.
- **Range Policies & Rebalance Cost Model (`src/amm_engine/policies.py`, `src/amm_engine/engine.py`):** Apples-to-apples comparison of `passive`, `periodic`, and `threshold` range policies with explicit burn/mint/swap gas costs and inventory realignment fee + slippage accounting.
- **Separated Offline Adapters (`src/amm_engine/adapters/`):** JSON fixture loader, deterministic seeded synthetic swap generator, and mock Uniswap v3 log normalizer with explicit `ChainFinality` enforcement.

## Quickstart

Requires **Python 3.9+** (zero third-party runtime dependencies).

```bash
cd amm-liquidity-management-engine

# 1. Run full test suite (unit, integration, boundary, CLI)
python3 -m unittest discover -s tests -v

# 2. Run end-to-end demo (reference baseline + policy comparison + raw JSON reports)
python3 scripts/run_demo.py

# 3. Verify bit-exact replay determinism via CLI
PYTHONPATH=src python3 -m amm_engine.cli verify-replay --config config/default_simulation.json
```

## Example Output (Measured on Synthetic Fixture `seed=42`)

Measured from `python3 scripts/run_demo.py` on `data/fixtures/policy_comparison_path.json` (synthetic 120-step WETH/USDC 0.05% pool, `$100,000` initial capital, `$20` gas per rebalance + 5 bps swap fee + 2 bps slippage):

| Policy | Type | Initial Val | Fee Income | Rebal Cost | IL vs HODL | Net P&L | P&L vs HODL | In-Range % | Rebalances | Run ID |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| passive_narrow_1200 | passive | 100,000.00 | 256.33 | 0.00 | -22.69 | 750.91 | 233.64 | 95.8% | 0 | `run-935a28d20402` |
| periodic_every_24_steps | periodic | 100,000.00 | 218.37 | 239.81 | -16,821.12 | -16,208.75 | -16,702.76 | 78.3% | 5 | `run-3eab35847906` |
| threshold_edge_100pct | threshold | 100,000.00 | 268.33 | 104.24 | -6,341.53 | -5,598.47 | -6,113.20 | 98.3% | 2 | `run-ff8f3cfdb397` |
| threshold_proactive_80pct | threshold | 100,000.00 | 271.09 | 94.75 | -4,183.57 | -3,433.78 | -3,952.48 | 100.0% | 2 | `run-6fc930a02a81` |

> **Interpretation (Synthetic Fixture Observation):** On this mean-reverting synthetic path, active policies achieved higher in-range uptime (`98.3%–100.0%`) and higher gross fee income (`$268–$271` vs. `$256`), but rebalancing near local price lows crystallized path-dependent impermanent loss (rebalancing loss / LVR) plus `$95–$240` of gas and swap costs, illustrating why fee APR alone does not imply positive net return vs. HODL.

## Project Layout

- `src/amm_engine/` — Pure domain math, pool state machine, policies, engine, reporting, CLI, and offline adapters
- `config/` — Versioned simulation configuration (`default_simulation.json`)
- `data/fixtures/` — Deterministic valid, boundary, synthetic, and invalid fixtures
- `tests/` — Unit, integration, boundary/precision, and operational CLI tests
- `scripts/` — Fixture generator (`generate_fixtures.py`) and end-to-end demo (`run_demo.py`)
- `docs/` — [architecture.md](docs/architecture.md), [contracts.md](docs/contracts.md), [integration.md](docs/integration.md), [runbook.md](docs/runbook.md), [ADR-0001](docs/adr/0001-exact-fixed-point-clmm-and-adapter-boundary.md)
- `reports/` — [acceptance.md](reports/acceptance.md) and versioned raw JSON outputs (`reference_baseline.json`, `policy_comparison_report.json`, `scenario_validation_report.json`)

## Assumptions & Known Limitations

- **Synthetic vs. live data:** All bundled fixtures are deterministic synthetic or hand-calculated research fixtures; no live on-chain RPC or historical mainnet archive data is bundled.
- **No adversarial ordering:** MEV, JIT liquidity attacks, and sandwich ordering are omitted unless explicitly encoded in a custom swap fixture.
- **External realignment swap:** Inventory realignment during rebalances uses modeled fee and slippage parameters rather than mutating the simulated pool's price path, preserving identical market paths across compared policies.
- **Optional extensions not implemented:** Rust acceleration kernel and Solidity testnet deployment (marked optional in `plan.md`) are explicitly not implemented and noted as not run in `reports/acceptance.md`.
