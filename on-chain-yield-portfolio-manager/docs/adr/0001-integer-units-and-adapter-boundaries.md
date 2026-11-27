# ADR-0001: Exact Integer Token Units and Adapter/Core Boundaries

- **Status:** Accepted
- **Date:** 2026-04-01

## Context

On-chain lending protocols use heterogeneous fixed-point scales (e.g., Aave v3 `RAY = 10^27`, Compound v3 per-second `WAD = 10^18`, ERC-20 tokens with 6 to 18 decimals). Using IEEE-754 floating-point numbers for portfolio balances leads to silent rounding drift, broken portfolio conservation invariants, and non-reproducible diffs across platforms.

## Decision

1. Represent all token quantities (balances, liquidity, supply caps, yields, fees, gas costs) as **exact Python `int` base units** at every boundary and in all serialized inputs/outputs.
2. Represent rates, weights, and haircuts as **integer basis points (`bps`, `10_000 = 100%`)** and USD prices as **integer `1e8` fixed-point (`price_usd_e8`)**.
3. Use `decimal.Decimal` (34-digit precision) internally only for rate compounding and fractional ratios, converting back to integer token units with conservative directional rounding:
   - Yields: `ROUND_FLOOR` (never overstate return)
   - Protocol fees, exit fees, and gas costs: `ROUND_CEILING` (never understate cost)
4. Keep all venue-specific unit conversions (`RAY`, `WAD`, EVM gas -> quote units) inside `src/yield_pm/adapters.py`, strictly isolated from pure domain modules (`yield_model.py`, `allocator.py`, `stress.py`, `proposal.py`).
5. Require explicit `ChainContext` (`chain_id`, `block_number`, `finality`) on every market snapshot.

## Consequences

- **Positive:** Exact principal conservation (`conservation_delta_units == 0`) holds mathematically across arbitrary prime/odd balances; reference hand calculations match with zero-unit tolerance; domain modules are trivial to unit-test with zero I/O.
- **Trade-off:** Inputs and raw JSON outputs display raw base units (e.g., `100000000000` for `100,000 USDC`); human-readable formatting is deferred to presentation/README summaries.
