# ADR 0001: Exact Decimal Accounting, Integer Token Boundaries, and Event-Sourced SQLite Ledger

- **Status:** Accepted
- **Date:** 2026-11-27
- **Project:** Crypto Derivatives Trading Engine (`crypto-derivatives-trading-engine/`)

## Context

Perpetual futures accounting requires exact conservation across collateral deposits, trade fees, realized/unrealized P&L, symmetric long/short funding payments, and liquidation/shortfall transitions. Binary IEEE-754 floating-point arithmetic introduces silent rounding drift (e.g., `0.1 + 0.2 != 0.3`) that violates ledger reconciliation invariants and breaks cross-platform replay determinism.

Additionally, protocol and chain adapters represent token balances as exact integer base units (e.g., 6-decimal USDC `raw_units`) with chain finality states (`PENDING`, `CONFIRMED`, `FINALIZED`, `REORGED`).

## Decision

1. **Pure Python Standard Library (`decimal.Decimal` + `sqlite3`)**:
   - Reject all binary `float` inputs at validation boundaries (`ERR_FLOAT_REJECTED`).
   - Quantize all booked ledger cashflows using configurable `quote_decimals` (default `8`) and `ROUND_HALF_EVEN`. Because `ROUND_HALF_EVEN` is strictly odd (`round(-x) == -round(x)`), matched long/short funding cashflows sum identically to `0.00000000`.
   - Zero third-party runtime dependencies guarantee offline reproducibility without network access or supply-chain drift.
2. **Explicit Adapter Boundary (`TokenAmount` + `FinalityState`)**:
   - Collateral transfers enter via `TokenAmount(asset, raw_units: int, decimals: int)` and convert losslessly to `Decimal` (`quote_decimals >= settlement_decimals`).
   - Only `FINALIZED` transfers settle into account margin under the default policy; `REORGED` transfers are explicitly dropped and counted.
3. **Append-Only Ledger + Event-Sourced SQLite Replay**:
   - Every balance mutation is posted atomically via `_post_ledger(...)`, guaranteeing `wallet_balance == sum(ledger_entries)` by construction and verified independently by `reconcile()`.
   - `SQLiteAuditStore` persists `simulation_runs`, `run_contracts`, `run_events`, and `ledger_entries`, enabling deterministic replay verified by SHA-256 `state_hash` and `ledger_hash`.

## Consequences

- **Positive**: Zero-discrepancy reconciliation (`0.00000000`), exact long/short funding symmetry, bit-identical deterministic replay across runs, and trivial clean-checkout setup.
- **Negative / Trade-offs**: Single-threaded Python `Decimal` throughput (~10k+ events/sec) is suited for research, risk validation, and offline simulation rather than ultra-low-latency production matching engines. A future production engine could port the pure domain layer to Rust (`rust_decimal` / fixed-point `i128`) using this implementation and its JSON fixtures as the reference oracle.
