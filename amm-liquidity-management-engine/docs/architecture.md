# Architecture — AMM Liquidity Management Engine

## 1. Architectural Boundaries

The engine enforces strict separation between **I/O & venue normalization** (`adapters/`, `cli.py`, `reporting.py`) and **pure deterministic domain math & state transitions** (`math_clmm.py`, `pool.py`, `policies.py`, `engine.py`).

```mermaid
flowchart LR
    subgraph Adapters["Boundary & I/O Layer (Offline / Mock)"]
        JF["JsonFixtureAdapter"]
        UV3["UniswapV3MockAdapter"]
        SYN["SyntheticSwapGenerator"]
    end

    subgraph Validation["Contract Validation"]
        VAL["validation.py\n(schema, ticks, finality, hash)"]
    end

    subgraph Core["Pure Domain Core (Zero I/O, Exact Integer Math)"]
        MATH["math_clmm.py\n(Q64.96, Q128.128, SwapMath)"]
        POOL["pool.py\n(ConcentratedLiquidityPool)"]
        POL["policies.py\n(Passive, Periodic, Threshold,\nInventory Realignment)"]
        ENG["engine.py\n(Orchestrator, Diagnostics, P&L)"]
    end

    subgraph Outputs["Reporting & CLI"]
        REP["reporting.py\n(Versioned JSON + Markdown)"]
        CLI["cli.py\n(validate, compare, verify-replay)"]
    end

    JF --> VAL
    UV3 --> VAL
    SYN --> VAL
    VAL --> ENG
    ENG --> POOL
    ENG --> POL
    POOL --> MATH
    POL --> MATH
    ENG --> REP
    CLI --> JF
    CLI --> ENG
    CLI --> REP
```

## 2. Swap Replay & Rebalance Data Flow

```mermaid
sequenceDiagram
    participant Adapter as Fixture / Venue Adapter
    participant Engine as Simulation Engine
    participant Pool as ConcentratedLiquidityPool
    participant Policy as Policy Evaluator

    Adapter->>Engine: Validated PoolConfig + SwapEvent[]
    Engine->>Pool: mint_position(pos-0, initial_range, L0)
    Engine->>Engine: Capture Step-0 Snapshot & Initial HODL Value

    loop For each SwapEvent
        Engine->>Pool: apply_swap(event)
        Pool->>Pool: Step across initialized ticks,\nupdate sqrtPriceX96, flip feeGrowthOutside,\naccrue feeGrowthGlobalX128
        Pool-->>Engine: SwapExecutionResult (amounts, fee, ticks_crossed)
        Engine->>Policy: evaluate_policy(step, tick, current_range)
        alt Rebalance triggered
            Engine->>Pool: burn_position + collect_fees
            Engine->>Policy: realign_inventory_for_range(cost_model)
            Engine->>Pool: mint_position(pos-k, new_range, L_new)
            Engine->>Engine: Record RebalanceEvent (gas + swap costs)
        end
        Engine->>Engine: Capture PositionSnapshot (inventory, fees, IL, Net P&L)
    end
```

## 3. Core Invariants

1. **Exact integer boundary accounting:** Every token balance (`amount0`, `amount1`, `unallocated_*`, `tokens_owed_*`, `collected_fees_*`) is a non-negative Python `int` representing atomic base units.
2. **Zero floating-point state transitions:** Core pool math (`math_clmm.py`, `pool.py`) never uses IEEE-754 `float`. Square-root prices use Q64.96 fixed-point integers (`sqrt_price_x96`); fee accumulators use Q128.128 modular uint256 integers.
3. **Protocol-favorable rounding:**
   - Minting / depositing rounds required token amounts **up** (`round_up=True`).
   - Burning / withdrawing rounds returned token amounts **down** (`round_up=False`).
   - Accrued fees owed round **down** (`floor`).
   - Therefore, mint-then-burn at unchanged price satisfies `returned <= deposited`.
4. **Tick-crossing liquidity and fee isolation:**
   - Crossing an initialized tick flips `fee_growth_outside` modulo $2^{256}$ and applies $\pm \Delta L_{\text{net}}$ to `active_liquidity`.
   - When the pool tick is outside `[tick_lower, tick_upper)`, the position's `fee_growth_inside` remains strictly frozen regardless of trading volume outside the range.
5. **P&L conservation without double counting:**
   - Realignment swap fees and slippage reduce token balances directly at rebalance time and are tracked in `swap_cost_token1`.
   - Native gas costs (`gas_cost_token1`) are paid externally in quote-equivalent units and deducted from `net_value_token1`.
   - If `compound_fees=True`, collected fees move from `cash_fees` into LP inventory without being double-counted in `net_value_token1`.
   - At every step: `net_pnl_token1 == net_value_token1 - initial_value_token1` and `pnl_vs_hodl_token1 == net_value_token1 - hodl_value_token1`.

## 4. Trade-Offs and Limitations

- **TickMath implementation:** Uses 80-digit `decimal.Decimal` (`~265` bits) with `@lru_cache` and exact 21-step binary search for inverse ticks rather than hardcoded bit-shift magic constants. This guarantees exact last-bit Q64.96 precision and zero off-by-one boundary bugs at negligible CPU cost for offline simulation.
- **Single-pool offline scope:** Adversarial ordering (MEV/JIT sandwiching), cross-pool routing, flash loans, and live chain RPC execution are intentionally excluded unless separately modeled.
- **Realignment execution model:** Rebalance swaps are modeled via an explicit deterministic fee + slippage parameter (`RebalanceCostModel`) rather than routing back through the simulated pool's own curve, keeping the underlying external market price path identical across compared policies.
