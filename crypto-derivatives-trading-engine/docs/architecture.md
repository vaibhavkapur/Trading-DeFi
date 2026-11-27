# Architecture — Crypto Derivatives Trading Engine

## 1. Overview

The Crypto Derivatives Trading Engine simulates linear perpetual futures positions, scheduled funding accrual, maintenance margin evaluation, liquidation state transitions, and auditable double-entry reconciliation with deterministic SQLite replay.

The codebase strictly separates **pure domain math and accounting** from **venue/fixture adapters**, **persistence/replay**, and **CLI/reporting orchestration**.

## 2. Component Diagram

```mermaid
flowchart LR
    A["Versioned Config\n(config/*.json)"] --> E
    B["Fixtures & Mock Venue\n(adapters/venue.py)"] -->|"Canonical Domain Events\n(exact int token units + finality)"| E
    S["Seeded Stress Generator\n(scenarios.py)"] --> E

    subgraph Core["Pure Domain Layer (I/O-Free)"]
        E["PerpetualEngine\n(domain/engine.py)"]
        M["Models & Validation\n(domain/models.py, errors.py)"]
        P["Decimal & TokenAmount\n(domain/precision.py)"]
        E --- M
        E --- P
    end

    E -->|"Immutable Ledger +\nEvent Stream + Hashes"| DB["SQLiteAuditStore\n(storage/sqlite_store.py)"]
    DB -->|"Deterministic Replay"| E
    E -->|"SimulationResult +\nReconciliationReport"| R["Reports & CLI\n(cli.py, reports/)"]
    O["Independent Reference Oracle\n(oracle.py)"] -.->|"Cross-Verification\n(0 tolerance)"| R
```

## 3. Data Flow and State Transitions

### 3.1 Event Processing Pipeline
1. **Adapter Decoding (`adapters/venue.py`)**: Raw JSON fixtures or mock feeds are validated for `schema_version`, exact integer token base units (`raw_units`, `decimals`), and explicit `finality` state (`PENDING`, `CONFIRMED`, `FINALIZED`, `REORGED`). Binary JSON floats are rejected immediately (`ERR_FLOAT_REJECTED`).
2. **Timestamp & Idempotency Guard (`domain/engine.py`)**: Enforces monotonic epoch-millisecond timestamps (`ERR_NON_MONOTONIC_TIMESTAMP`), ignores duplicate `event_id` records with structured diagnostics, and deduplicates funding accrual strictly on `(symbol, timestamp_ms)` (`DIAG_DUPLICATE_FUNDING`).
3. **Accounting State Mutation**:
   - **Collateral transfers**: Held in `pending_collateral` until `FINALIZED` (under default policy); `REORGED` transfers are dropped and counted.
   - **Trade fills**: Validated against `lot_size`, `tick_size`, and atomic pre-trade initial margin (`projected_equity >= required_im`) before mutating state. Supports open, scale-in (weighted average entry), partial close (preserving entry price), full close, and direction flip.
   - **Funding accrual**: Enforces scheduled timestamp alignment (`timestamp_ms % funding_interval_ms == 0`) and `|funding_rate| <= max_funding_rate`. Applies linear funding cashflow `-size * multiplier * basis_price * funding_rate` symmetrically across all open accounts.
4. **Margin & Liquidation State Machine**:

```mermaid
stateDiagram-v2
    [*] --> HEALTHY
    HEALTHY --> MARGIN_WARNING: equity <= warning_factor * MM
    MARGIN_WARNING --> HEALTHY: equity > warning_factor * MM
    HEALTHY --> LIQUIDATING: equity <= MM (price gap)
    MARGIN_WARNING --> LIQUIDATING: equity <= MM
    LIQUIDATING --> LIQUIDATED: post-liquidation wallet >= 0
    LIQUIDATING --> INSOLVENT_SHORTFALL: post-liquidation wallet < 0
    LIQUIDATED --> HEALTHY: collateral deposit (flat)
    INSOLVENT_SHORTFALL --> HEALTHY: insurance absorption + deposit
```

## 4. Core Accounting Invariants

All invariants are verified programmatically by `PerpetualEngine.reconcile()`:

1. **Wallet Identity**:
   $$\text{wallet\_balance} = \text{deposits} - \text{withdrawals} + \sum \text{rPnL} + \sum \text{funding} - \sum \text{trade\_fees} - \sum \text{liq\_fees} + \sum \text{insurance\_absorption}$$
2. **Append-Only Ledger Conservation**:
   $$\text{wallet\_balance} = \sum_{e \in \text{ledger}(\text{account})} e.\text{amount}$$
3. **Equity Identity**:
   $$\text{equity} = \text{wallet\_balance} + \sum_{s} \text{size}_s \cdot M_s \cdot (P_{\text{mark},s} - P_{\text{entry},s})$$
4. **Long/Short Funding Symmetry**:
   Because `ROUND_HALF_EVEN` is strictly odd ($\text{round}(-x) = -\text{round}(x)$), equal-and-opposite positions on the same contract at any funding timestamp satisfy:
   $$\text{Funding}_{\text{long}} + \text{Funding}_{\text{short}} = 0$$
5. **Deterministic Replay**:
   Replaying persisted contracts and `run_events` from `SQLiteAuditStore` produces byte-identical `state_hash` and `ledger_hash`.

## 5. Design Trade-Offs and Limitations

- **Single-process deterministic Python + `Decimal` vs Rust**: Python's standard library (`decimal`, `sqlite3`, `unittest`) provides zero-dependency offline reproducibility and exact fixed-point decimal semantics at ~10k+ events/sec for research and verification workloads, trading raw microsecond matching-engine latency for auditability and portability.
- **Simplified liquidation & insurance model**: Positions are closed in full at current mark price upon maintenance margin breach, with optional insurance fund bad-debt absorption. Real-venue tiered maintenance margin brackets, partial liquidation ladders, auto-deleveraging (ADL), and orderbook slippage impact are intentionally out of scope.
- **Linear perpetuals only**: Inverse (coin-margined) and quanto contracts are explicitly rejected (`ERR_UNSUPPORTED_CONTRACT_TYPE`).
