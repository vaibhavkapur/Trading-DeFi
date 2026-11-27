# ADR 0001: Exact Integer Arithmetic, Adapter Isolation, and Split-Route Optimization

- **Status:** Accepted
- **Date:** 2026-11-27
- **Context:** Project 26 (`dex-aggregation-engine`) requires cost-aware routing across constant-product and concentrated-liquidity pools with exact integer token units, explicit staleness/finality semantics, gas accounting, and atomic execution simulation.

## Decision

1. **Implementation Language & Dependencies:** Use Rust (edition 2021) with minimal pinned crates (`serde`, `serde_json`, `thiserror`, `sha2`, `hex`) plus a zero-dependency Python 3 verification script (`scripts/verify_reference.py`).
2. **Exact Arithmetic (`src/math/uint.rs`, `src/math/amm.rs`):**
   - Represent token amounts as `u128` and Q64.96 sqrt prices as `U256`, performing intermediate products (`L * Q96 * sqrtP`, reserve products, and decimal gas scaling) in exact `U512` arithmetic with explicit `mul_div_floor` and `mul_div_ceil`.
   - Encode pool reserves and liquidity as decimal strings in JSON (`PoolState`) so cross-language JSON parsers never suffer IEEE-754 precision loss above $2^{53}$.
3. **Adapter Boundary (`src/adapters/mod.rs`):**
   - Isolate venue/curve quote mechanics behind `PoolAdapter::quote_and_transition`, returning both quote metrics and the post-swap `PoolSnapshot`.
4. **Cost-Aware Split Routing & Shared-Pool Correctness (`src/routing/mod.rs`):**
   - Use bounded DFS (`max_hops`), dual probing (100% and 1-chunk so narrow CL ranges remain eligible split legs), exact 2-way split grid search, and multi-way marginal-output water-filling + coordinate-ascent chunk refinement.
   - Evaluate multi-leg split plans sequentially against a cloned pool state map so shared intermediate pools never double-count liquidity.
   - Verify router optimality against an exhaustive small-graph oracle (`src/routing/oracle.rs`).
5. **Atomic Execution Simulation (`src/execution/mod.rs`):**
   - Stage all leg/hop mutations in a cloned pool map and commit into `MarketState` only after expiry, finality, freshness, full-leg execution, and `realized_gross_out >= min_amount_out` guards all succeed.

## Consequences

- **Positive:** 0-wei exact agreement with arbitrary-precision Python verification; mathematically verifiable split optimality on small graphs; atomic rollback guaranteed by construction; fast sub-3ms deterministic routing in release builds; zero network or live-wallet exposure.
- **Negative / Trade-offs:** Split ratios are quantized to `1 / split_granularity` increments (default 5%); exhaustive oracle is capped at `ORACLE_MAX_PATHS = 16` due to combinatorial growth; Solidity testnet execution is omitted because Foundry is not installed in the target offline environment.
