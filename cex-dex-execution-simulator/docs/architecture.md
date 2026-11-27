# Architecture — CEX-DEX Execution Simulator

## 1. Design Principles & Boundaries

The simulator strictly separates **I/O and venue adapters** from **pure domain math and state accounting**:

- **Zero live execution or credentials:** Only offline file replay and fixed-seed synthetic adapters exist. No wallet keys, network clients, or order-submission endpoints are included.
- **Exact integer token units everywhere:** All token quantities, order book sizes, AMM reserves, fees, gas costs, and inventory balances are represented as exact Python integers in atomic units (`wei` = 10¹⁸ for ETH, micro-USDC = 10⁶ for USDC). Prices use exact `1e8` fixed-point integers (`price_e8`).
- **Explicit finality and settlement state:** Off-chain CEX fills settle on venue immediately upon match, while on-chain DEX swaps progress through explicit finality states (`PENDING_MEMPOOL` → `INCLUDED_UNCONFIRMED` → `CONFIRMED` → `FINALIZED`, or `REORGED` / `DROPPED` / `FAILED`).
- **Hard invariants:**
  1. `available >= 0`, `reserved >= 0`, `pending_in >= 0`, `pending_out >= 0` for every `(venue, asset)` bucket at every transition.
  2. Neither CEX order books nor DEX AMM pools ever fill beyond available liquidity (`filled <= available_depth` and `new_k >= old_k`).
  3. Every cross-venue intent reconciles cleanly or terminates in an explicit `UNRESOLVED_*` / `REJECTED_BOTH_LEGS` state with structured reasons.

## 2. Component Diagram

```mermaid
flowchart LR
    subgraph Adapters["Adapters (I/O & Config Boundary)"]
        FA["file_adapter.py\n(JSON loader & validator)"]
        MS["mock_stochastic.py\n(Fixed-seed Monte Carlo)"]
        PR["protocols.py\n(CexFeed / DexPool / GasOracle)"]
    end

    subgraph Domain["Pure Domain Math & State (No I/O)"]
        UN["units.py\n(Exact int units & TokenRegistry)"]
        CL["clock.py\n(ClockNormalizer & event sorting)"]
        CM["cex_math.py\n(L2 book walk, FOK/IOC, fees)"]
        DM["dex_math.py\n(Uniswap V2 exact int swap & gas)"]
        IN["inventory.py\n(InventoryLedger: available >= 0)"]
        RC["reconciliation.py\n(Cross-venue status & shortfall)"]
    end

    subgraph Engine["Discrete-Event Engine & Reporting"]
        SC["scheduler.py\n(stdlib heapq / optional SimPy)"]
        SM["simulator.py\n(ExecutionSimulator)"]
        AN["analytics.py\n(Exposure, shortfall & optional Polars)"]
        CLI["cli.py\n(run / compare / stochastic / validate)"]
    end

    FA --> SM
    MS --> SM
    PR -.-> FA
    SM --> CL
    SM --> UN
    SM --> CM
    SM --> DM
    SM --> IN
    SM --> RC
    SM --> SC
    SM --> AN
    CLI --> FA
    CLI --> MS
    CLI --> AN
```

## 3. On-Chain Finality & Reorg State Machine

```mermaid
stateDiagram-v2
    [*] --> PENDING_MEMPOOL: Intent reserves DEX funds & gas
    PENDING_MEMPOOL --> DROPPED: Mempool drop
    PENDING_MEMPOOL --> FAILED: Slippage / reserve / gas reject
    PENDING_MEMPOOL --> INCLUDED_UNCONFIRMED: Included in block (1 conf)
    INCLUDED_UNCONFIRMED --> CONFIRMED: Confirmation block ticks
    CONFIRMED --> FINALIZED: Required confirmations met
    INCLUDED_UNCONFIRMED --> REORGED: Chain reorg rolls back pool & pending balances
    CONFIRMED --> REORGED: Deep reorg before finality
    REORGED --> PENDING_MEMPOOL: Reorg recovery retry (if configured within timeout)
    INCLUDED_UNCONFIRMED --> UNRESOLVED: settlement_timeout_ms exceeded
    DROPPED --> [*]
    FAILED --> [*]
    FINALIZED --> [*]
    UNRESOLVED --> [*]
```

## 4. Data Flow

1. **Validation & Clock Normalization:** `file_adapter.load_config()` and `load_scenario_fixture()` verify schema versions and hash inputs (`input_sha256`, `config_sha256`). `ClockNormalizer` converts raw venue timestamps (`s`, `ms`, `us`) with configured `clock_offsets_ms` into monotonic canonical milliseconds sorted by `(canonical_timestamp_ms, sequence_no, event_id)`.
2. **Market State Ingestion:** `cex_book`, `dex_pool`, and `gas_update` events update venue snapshots only after `TokenRegistry.validate_decimals()` confirms exact decimal alignment.
3. **Intent Evaluation:** On each `intent` event, normalized `VenueQuote` objects are recorded, quote staleness (`age_ms > quote_max_age_ms`) is checked, and outbound inventory + gas are reserved atomically via `InventoryLedger.reserve()`.
4. **Concurrent Leg Lifecycle:** CEX execution fires after `cex_latency_ms`; DEX mempool inclusion fires after `dex_inclusion_delay_blocks * block_time_ms` and progresses block-by-block toward finality unless interrupted by a `chain_reorg` or `settlement_timeout_ms`.
5. **Reconciliation & Analytics:** `reconcile_intent()` computes residual base inventory, mark-to-market value, explicit fees + gas, settlement delay, and `net_execution_shortfall_quote_atomic`. `analytics.py` computes time-weighted inventory exposure and cross-scenario comparisons.

## 5. Key Trade-Offs

- **Constant-product (Uniswap V2) vs. concentrated liquidity (Uniswap V3):** V2 exact integer math provides a clean, closed-form, hand-verifiable reference oracle for cross-venue settlement risk. V3 tick-crossing pools can be added via `dex_math` without changing the scheduler or inventory ledger.
- **Stdlib `heapq` default vs. SimPy:** Defaulting to a deterministic stdlib priority queue enables zero-dependency offline execution in any Python 3.9+ environment while keeping an optional `SimPyEventScheduler` adapter with identical scheduling semantics.
- **Conservative rounding:** Buyer quote outflows, taker/LP fees, and gas quote conversions round up (`ceil_div`), while seller quote inflows and AMM swap outputs round down (`floor`), preventing phantom simulated profit from rounding bias.
