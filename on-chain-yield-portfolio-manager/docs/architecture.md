# Architecture — On-Chain Yield Portfolio Manager

## 1. Design Goals & Boundaries

The On-Chain Yield Portfolio Manager is an offline research prototype designed to compare hypothetical DeFi lending allocations under liquidity, concentration, and protocol risk constraints.

Core architectural boundaries:

1. **Adapter / Domain Isolation:** Protocol-specific payload normalization (`src/yield_pm/adapters.py`) is strictly separated from pure domain math (`yield_model.py`, `allocator.py`, `stress.py`, `proposal.py`). Core domain modules perform **zero I/O** and operate exclusively on immutable typed dataclasses.
2. **Exact Integer Token Units at All Boundaries:** Token quantities are represented as exact Python `int` base units (e.g., `1_000_000` = 1.000000 USDC for 6-decimal assets). Floating-point arithmetic is prohibited in state accounting. Intermediate rate/compounding math uses 34-digit `decimal.Decimal` with conservative directional rounding.
3. **Explicit Chain & Finality State:** Every `LendingMarketSnapshot` carries a `ChainContext` (`chain_id`, `chain_name`, `block_number`, `block_timestamp_utc`, `finality`). Non-finalized states (`safe`, `pending`) are rejected when `require_finalized=True`.
4. **Paper-Only Execution Guardrail:** The engine only produces approval-bound `PaperProposal` artifacts (`status="PENDING_APPROVAL"`, `execution_mode="PAPER_ONLY"`, `live_execution_disabled=True`). No wallet, private key, RPC broadcaster, or signing library exists in this codebase.

## 2. Component Diagram

```mermaid
flowchart LR
    subgraph Inputs["Versioned Offline Inputs"]
        CFG["config/*.json\n(RunConfig & Constraints)"]
        FIX["data/fixtures/*.json\n(Synthetic & Raw Venue Snapshots)"]
        SCN["data/fixtures/stress_scenarios.json\n(Deterministic Shocks)"]
    end

    subgraph Adapters["Boundary Adapters (src/yield_pm/adapters.py)"]
        SA["SyntheticFixtureAdapter"]
        AA["AaveV3SyntheticAdapter\n(RAY 1e27 -> bps)"]
        CA["CompoundV3SyntheticAdapter\n(WAD/s 1e18 -> bps)"]
        VA["ERC4626VaultSyntheticAdapter\n(Vault caps & exit fees)"]
        TA["TabularExportAdapter\n(Optional Polars / stdlib rows)"]
    end

    subgraph Validation["Contract Layer (validation.py)"]
        VAL["Schema, Integer Units,\nFinality & Oracle Freshness"]
    end

    subgraph Core["Pure Domain Core (Zero I/O)"]
        YM["yield_model.py\nKinked APR, Compounding,\nFees & Gas"]
        AL["allocator.py\nConstrained Allocator &\nConservation Guard"]
        ST["stress.py\nWithdrawal Waterfall &\nUnredeemable Balances"]
        PR["proposal.py\nContent-Addressed\nPaperProposal"]
    end

    subgraph Outputs["Orchestration & Reports"]
        ENG["engine.py & cli.py\nDiagnostics & Replay"]
        REP["reports/*.json &\nreports/acceptance.md"]
    end

    FIX --> SA & AA & CA & VA
    CFG & SA & AA & CA & VA & SCN --> VAL
    VAL --> YM --> AL
    AL --> ST
    AL & ST --> PR
    PR --> ENG --> REP
    ENG --> TA
```

## 3. Data Flow

1. **Ingestion & Normalization:** Adapters read versioned JSON fixtures or raw protocol-shaped payloads, convert ray/wad rates and EVM gas units into integer basis points and quote-asset base units, and emit canonical `LendingMarketSnapshot` and `PortfolioBalance` objects.
2. **Contract Validation:** `validation.py` enforces schema version (`1.0.0`), non-negative integer amounts, asset decimal parity, `total_borrow_units <= total_supply_units`, finality state, and oracle freshness/availability.
3. **Yield Evaluation (`yield_model.py`):** Evaluates horizon gross yield (discrete compounding or simple), protocol fees, action gas, and manual compounding gas optimization.
4. **Constrained Allocation (`allocator.py`):** Screens out paused, over-utilized, over-risk-tier, or below-min-APY markets; computes tightest binding caps across market weight, protocol concentration, pool share, and supply cap; ranks deterministically by risk-adjusted net APY; allocates exact integer units; and enforces post-condition invariants and exact principal conservation.
5. **Stress Evaluation (`stress.py`):** Applies scenario rate shocks, utilization spikes, liquidity haircuts, pauses, missing oracles, gas multipliers, and principal-loss haircuts; runs an idle-first, lowest-exit-cost redemption waterfall; and quantifies exact unredeemable balances and shortfall per market.
6. **Paper Proposal (`proposal.py`):** Orders `WITHDRAW` actions before `DEPOSIT` actions, computes deterministic SHA-256 content digests (`input_digest`, `config_digest`, `proposal_id`), attaches policy checks and stress warnings, and marks the output `PENDING_APPROVAL` / `PAPER_ONLY`.

## 4. Core Invariants

- **Exact Principal Conservation:** `sum(entry.target_units) + target_idle_units == portfolio.total_units` (`conservation_delta_units == 0`). Zero dust is dropped or invented.
- **Conservative Cost Rounding:** Gross yields round `FLOOR`; protocol fees, exit fees, and gas costs round `CEILING`.
- **Idle Capital Dilution:** Portfolio net APY uses full `total_portfolio_units` (deployed + idle) as the denominator and subtracts all protocol fees, exit fees, and gas costs.
- **Deterministic Replay:** Identical versioned inputs, configuration, and seeds produce byte-identical `run_id`, `proposal_id`, and JSON outputs.
- **No Silent Success on Failure:** Missing configs, invalid schemas, stale/missing oracles, unfinalized blocks, and infeasible constraints raise typed `YieldPMError` exceptions and return CLI exit code `2`.

## 5. Key Trade-offs

- **Greedy Risk-Adjusted Water-Filling vs. Continuous LP/QP Solver:** Chosen for deterministic exact-integer behavior, zero external native solver dependencies, transparent binding-constraint attribution, and sub-millisecond runtime. Trade-off: does not jointly optimize non-linear slippage or dynamic rate impact from the portfolio's own marginal deposit size (documented as a prototype limitation).
- **Zero-Dependency Python Core + Optional Polars Adapter:** Guarantees reproducible offline execution across clean Python >=3.9 environments while preserving an opt-in Polars DataFrame export path when `polars` is installed (see [ADR-0002](adr/0002-zero-dependency-core-and-optional-polars.md)).
