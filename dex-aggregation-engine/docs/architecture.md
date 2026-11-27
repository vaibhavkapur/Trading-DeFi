# Architecture — DEX Aggregation Engine

## 1. Component Overview

The engine is structured as an offline, deterministic Rust library (`dex_aggregation_engine`) and CLI (`dex-agg`) with strict separation between exact arithmetic, protocol/venue adapters, graph routing/split optimization, atomic execution simulation, and I/O.

```mermaid
flowchart LR
    CLI["CLI & I/O (src/main.rs, src/io/)"] --> VAL["Domain & Validation (src/domain/)"]
    VAL --> ROUTER["Bounded Graph Router & Split Optimizer (src/routing/)"]
    VAL --> ORACLE["Exhaustive Small-Graph Oracle (src/routing/oracle.rs)"]
    VAL --> SIM["Atomic Execution Simulator (src/execution/)"]
    ROUTER --> REG["AdapterRegistry (src/adapters/)"]
    ORACLE --> REG
    SIM --> REG
    REG --> CP["ConstantProductAdapter"]
    REG --> CL["ConcentratedLiquidityAdapter"]
    CP --> MATH["Exact Math & U256/U512 (src/math/)"]
    CL --> MATH
    ROUTER --> MATH
    SIM --> MATH
```

## 2. Data Flow

1. **Ingestion & Validation (`src/io/`, `src/domain/`)**
   - Loads `EngineConfig` and `ScenarioFixture` JSON files.
   - Enforces schema version (`1.0.0`), unique token/pool IDs, valid token decimals (`0..=36`), valid fee bounds (`fee_ppm < 1_000_000`), strictly ascending tick arrays on concentrated-liquidity pools, and non-zero swap inputs.
   - Normalizes tokens and pools into deterministic `BTreeMap` collections inside `MarketState` with a SHA-256 `state_checksum()`.
2. **Pool Filtering & Diagnostics (`src/routing/mod.rs`)**
   - Evaluates each pool against `ChainState` and `EngineConfig`:
     - Finality gate (`pool.finality >= config.min_finality`)
     - Timestamp staleness gate (`0 <= chain.timestamp_ms - pool.updated_at_ms <= max_staleness_ms`)
     - Block lag gate (`0 <= chain.block_number - pool.updated_at_block <= max_block_lag`)
     - Non-zero reserve / active liquidity check
   - Records structured counters (`pools_skipped_stale`, `pools_skipped_finality`, `pools_skipped_depleted`) and `DiagnosticEvent` records without silent drops.
3. **Bounded Graph Search & Split-Route Optimization (`src/routing/mod.rs`)**
   - Discovers simple paths (no repeated tokens, no repeated pools) from `token_in` to `token_out` up to `max_hops` using deterministic DFS.
   - Probes each path at both 100% of `amount_in` and `1 / split_granularity` so narrow concentrated-liquidity ranges that cannot absorb 100% of a large trade alone still remain eligible split legs.
   - Ranks and truncates to `max_candidate_paths`.
   - Evaluates:
     - Best single-path routes.
     - Exact 2-way split grid across top candidate paths.
     - Up to `max_splits`-way splits via marginal net-output water-filling + coordinate-ascent chunk refinement.
   - **Shared-Pool Accounting:** Every multi-leg allocation executes legs sequentially against a cloned pool state map so shared intermediate pools never double-count liquidity.
   - Objective function maximizes `net_amount_out = gross_amount_out - gas_cost_out_units` (gas converted conservatively via ceiling division into `token_out` base units), with deterministic tie-breaking on gross output, gas units, and canonical path key.
4. **Atomic Execution Simulation (`src/execution/mod.rs`)**
   - Re-verifies quote expiry (`valid_until_ms` and `valid_until_block`), execution finality, and per-pool freshness against the execution-time `ChainState`.
   - Clones `market.pools` into a staging buffer and executes every leg and hop sequentially through `AdapterRegistry`.
   - Enforces the strict minimum-output guard (`realized_gross_out >= quote.min_amount_out`).
   - Commits staged pool states into `MarketState` **only** when every leg succeeds and passes all guards; any failure atomically reverts so `pre_state_checksum == post_state_checksum`.

## 3. Core Invariants

- **Exact Integer Boundaries:** All token reserves, swap amounts, fees, and gas costs are exact `u128`/`U256` integers (`U512` intermediate products). Zero floating-point arithmetic is used in reserve transitions, Q64.96 math, or gas conversion.
- **Conservative Rounding:** AMM outputs round **down** (`floor`), required CL inputs and gas costs round **up** (`ceil`), ensuring pool invariants ($k' \ge k$) hold and net outputs are never overstated.
- **Strict Min-Out Guard:** No successful execution receipt can ever report `realized_gross_out < min_amount_out`.
- **Atomic Rollback:** Partial leg failures, stale pool transitions, quote expiry, or slippage violations leave `MarketState` bit-for-bit unchanged.
- **Determinism:** `BTreeMap` iteration, canonical sorting, and deterministic SHA-256 IDs (`qt-*`, `ex-*`) guarantee byte-identical outputs across repeated runs on the same versioned inputs and configuration.

## 4. Key Trade-Offs

| Decision | Trade-Off | Rationale |
|---|---|---|
| Discrete `split_granularity` grid (default 20 = 5% steps) | Slight quantization vs continuous convex optimization | Handles non-convex multi-tick V3 curves, integer rounding, and discrete per-leg gas overhead accurately, and enables exact comparison against an exhaustive oracle. |
| Custom `U256`/`U512` in `src/math/uint.rs` | ~250 LOC to maintain vs external big-int crate | Zero extra dependency surface, fast offline builds, auditable exact `mul_div_floor`/`mul_div_ceil` semantics. |
| Sequential cloned-state evaluation for splits | Slightly higher per-plan CPU cost than independent leg quoting | Eliminates shared-pool liquidity double-counting when two split legs share an intermediate pool. |
| Exhaustive oracle capped at `ORACLE_MAX_PATHS = 16` | Not intended for production large graphs | Provides mathematically exact ground-truth regression verification on small graphs in milliseconds. |
