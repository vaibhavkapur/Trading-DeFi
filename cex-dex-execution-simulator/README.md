# CEX-DEX Execution Simulator

An offline discrete-event educational and research simulator for comparing hypothetical cross-venue CEX and DEX execution, confirmation delays, chain reorgs, pending settlements, inventory risk, and net execution shortfall.

> **Disclaimer / Scope Boundary:** This is an independently developed offline research prototype using synthetic fixtures and mock providers. **Simulated spreads are NOT actionable trading profit.** No live exchange keys, wallets, RPC broadcasts, customer records, or production credentials are included.

## Core Capabilities

- **Normalized Event Clocks & Quote Contracts:** Normalizes multi-venue timestamps (`s`, `ms`, `us`) with per-venue clock skew offsets into deterministic canonical millisecond ordering and unified `VenueQuote` snapshots.
- **Exact Integer Token Math:** Performs all CEX L2 order book walks (FOK/IOC, depth caps, conservative bps fees) and DEX constant-product AMM swaps (Uniswap V2 integer formula, LP fees, gas in native + quote units) using exact integer atomic units.
- **Inventory & Finality Accounting:** Separates `available`, `reserved`, `pending_in`, and `pending_out` balances per `(venue, asset)` with a strict non-negative available invariant (`available >= 0`), explicit on-chain finality states (`PENDING_MEMPOOL` → `INCLUDED_UNCONFIRMED` → `CONFIRMED` → `FINALIZED` / `REORGED` / `DROPPED` / `FAILED`), and explicit reconciliation (`RECONCILED` or `UNRESOLVED_*`).
- **Deterministic & Fixed-Seed Stochastic Replay:** Zero-dependency Python 3.9+ core with optional `simpy` scheduler and `polars` DataFrame extras; SHA-256 input/config/output fingerprinting and isolated fixed-seed Monte Carlo sensitivity.

## Repository Layout

```text
cex-dex-execution-simulator/
├── plan.md                     # Original project implementation plan
├── pyproject.toml              # Package manifest & optional extras (simpy, polars, dev)
├── config/                     # Versioned deterministic & stochastic configs
├── data/fixtures/              # Valid (with hand-calculated oracle), invalid, & boundary fixtures
├── src/cex_dex_sim/
│   ├── domain/                 # Pure exact-int units, clock, CEX/DEX math, inventory, reconciliation
│   ├── engine/                 # Discrete-event scheduler, ExecutionSimulator, analytics
│   ├── adapters/               # Protocol boundaries, offline JSON loader, stochastic generator
│   └── cli.py                  # CLI: run, compare, stochastic, validate
├── tests/                      # Unit, integration, boundary, & reproducibility tests
├── scripts/                    # Reproducible demo & acceptance evidence generator
├── docs/                       # Architecture, ADR-0001, data contracts, integration, runbook
└── reports/                    # Versioned machine-readable outputs & acceptance report
```

## Quickstart

Run directly from a clean checkout using Python 3.9+ (no network or third-party dependencies required for core execution):

```bash
cd cex-dex-execution-simulator

# 1. Run all unit, integration, boundary, and reproducibility tests
python3 -m unittest discover -s tests -v

# 2. Run the multi-scenario research demo
python3 scripts/run_demo.py

# 3. Run full acceptance verification and regenerate reports/
python3 scripts/run_acceptance.py

# 4. Run a single fixture via the CLI
PYTHONPATH=src python3 -m cex_dex_sim run \
  --fixture data/fixtures/valid/reference_atomic_arb.json \
  --config config/default.json \
  --quiet
```

## Example Demo Output (Synthetic Fixtures)

Measured from `scripts/run_demo.py` on `config/default.json` (all values synthetic offline fixtures):

- **`reference_atomic_arb`** (hand-calculated oracle): `1/1` reconciled, `36000 ms` settlement delay, `7.9995` USDC fees (`2.0000` CEX + `5.999590` DEX LP), `6.0000` USDC gas, `+5.802390` USDC simulated net quote PnL (`0` atomic diff vs. hand-calculated oracle).
- **`reorg_with_recovery`**: `1` chain reorg rolled back cleanly and recovered after a gas spike (`60 gwei`), increasing settlement delay to `60000 ms` and gas to `18.0000` USDC, flipping simulated net PnL to `-6.197610` USDC.
- **`one_leg_reject`**: CEX FOK order rejected for insufficient depth while DEX finalized, leaving explicit `UNRESOLVED_ONE_LEG` status and `-1.0 ETH` unhedged residual marked to market.
- **`delayed_confirmation_and_reorg`**: Demonstrates explicit `UNRESOLVED_REORGED` and `UNRESOLVED_PENDING_FINALITY` states when reorgs fail to recover or confirmations exceed `settlement_timeout_ms`.
- **`stale_quotes`**: Rejects stale quotes (`STALE_QUOTE` when `age_ms > 2000 ms`) and reconciles cleanly once fresh snapshots arrive.

## Documentation & Acceptance Evidence

- [Architecture & Diagrams](docs/architecture.md)
- [ADR-0001: Exact Integer Units & Zero-Dep Core](docs/adr/ADR-0001-exact-integer-units-and-zero-dep-core.md)
- [Input/Output Data Contracts & Error Codes](docs/contracts.md)
- [Integration Boundaries & Licenses](docs/integration.md)
- [Operator & Developer Runbook](docs/runbook.md)
- [Acceptance Report (Measured Results)](reports/acceptance.md)
- [Reference Oracle Baseline JSON](reports/reference_baseline.json)
- [Demo Comparison JSON](reports/demo_comparison.json)
- [Stochastic Sensitivity JSON](reports/stochastic_sensitivity.json)

## Assumptions & Known Limitations

- **AMM model:** Implements Uniswap V2 constant-product (`x * y = k`) pools; concentrated liquidity (Uniswap V3 tick math) and MEV sandwich ordering are not modeled.
- **No live execution:** Offline replay and synthetic perturbation only; real mempool dynamics, exchange rate limits, and withdrawal bridge delays beyond configured constants are simplified.
- **Optional packages:** `simpy` and `polars` integrations are optional extras and explicitly reported as not run when absent in offline environments (`reports/acceptance.md`).
- **Synthetic fixtures vs. empirical data:** Measured outputs in `reports/` reflect deterministic synthetic fixtures and fixed-seed trials, not empirical market backtests or profit targets.
