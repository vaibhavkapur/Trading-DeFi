# Trading DeFi

Seven independent projects use synthetic on-chain and market fixtures to index DEX events, simulate concentrated-liquidity positions, route multi-venue swaps, model cross-venue CEX-DEX execution, account for linear perpetuals, allocate lending yield under risk limits, and monitor stablecoin depeg risk. Five projects use Python, the DEX aggregation engine uses Rust, and the on-chain market data platform uses Go.

## Getting started

Start with the AMM Liquidity Management Engine. Its offline demo requires Python 3.9 or later and uses the standard library.

```bash
git clone https://github.com/vaibhavkapur/Trading-DeFi.git
cd Trading-DeFi/amm-liquidity-management-engine
python3 -m unittest discover -s tests -v
python3 scripts/run_demo.py
```

The demo compares passive, periodic, and threshold concentrated-liquidity range policies on a seeded synthetic WETH/USDC swap path and writes versioned JSON outputs under `reports/`. Open the [checked-in acceptance report](amm-liquidity-management-engine/reports/acceptance.md) for the measured baseline and policy breakdown. Each project has its own dependencies, demo, and validation commands. Run them from that project's directory.

## Projects

- [On-Chain Market Data Platform](on-chain-market-data-platform/) — Indexes and ABI-decodes Uniswap V2 and V3 swap and liquidity events in Go, handles chain reorgs and checkpoint restarts, and serves replayable historical queries with an independent Python reference oracle.
- [AMM Liquidity Management Engine](amm-liquidity-management-engine/) — Simulates concentrated-liquidity positions with exact Q64.96 integer math, multi-tick swap replay, impermanent loss benchmarking, and gas-aware range rebalancing policies.
- [DEX Aggregation Engine](dex-aggregation-engine/) — Finds gas-aware multi-hop and split routes across constant-product and concentrated-liquidity pools in Rust, checks small graphs against an exhaustive oracle, and verifies atomic execution with an independent Python exact-math verifier.
- [CEX-DEX Execution Simulator](cex-dex-execution-simulator/) — Models cross-venue order book walks, AMM swaps, confirmation delays, chain reorgs, and pending-settlement inventory accounting in a discrete-event simulator.
- [Crypto Derivatives Trading Engine](crypto-derivatives-trading-engine/) — Accounts for linear perpetual positions, scheduled funding, maintenance margin, and liquidation shortfalls with exact `Decimal` arithmetic and SQLite event-sourced replay.
- [On-Chain Yield Portfolio Manager](on-chain-yield-portfolio-manager/) — Evaluates constrained DeFi lending allocations in exact integer base units, models withdrawal liquidity stress scenarios, and produces deterministic approval-bound paper rebalance proposals.
- [Stablecoin Depeg Risk Engine](stablecoin-depeg-risk-engine/) — Tracks stablecoin peg deviations, AMM liquidity depth, cross-venue dispersion, and reserve attestation freshness with persistence-gated alerts, contagion stress testing, and an evidence-linked dashboard.

Each project README links to its architecture, data contracts, operator runbook, and validation evidence.
