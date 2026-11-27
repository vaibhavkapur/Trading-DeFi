# Integration Guide — Trading-DeFi Ecosystem

## 1. Adapter Boundaries

This project keeps all protocol, venue, and persistence integrations outside `src/crypto_derivatives/domain/`:

- **Inbound feed boundary**: `VenueAdapter` (`src/crypto_derivatives/adapters/venue.py`) exposes `load_contracts() -> List[ContractSpec]` and `load_events() -> List[DomainEvent]`.
  - Built-in offline implementations: `MockVenueAdapter` (in-memory) and `FixtureScenarioAdapter` (versioned JSON files).
  - Live execution guardrail: `VenueAdapter.submit_live_order()` unconditionally raises `UnsupportedFeatureError(code="ERR_LIVE_TRADING_DISABLED")`.
- **Outbound persistence boundary**: `SQLiteAuditStore` (`src/crypto_derivatives/storage/sqlite_store.py`) persists runs, raw canonical events, and immutable ledger entries and provides `replay_run(run_id)` for deterministic verification.
- **Exact unit conversion boundary**: All external token transfers enter as `TokenAmount(asset, raw_units: int, decimals: int)` with explicit `FinalityState` (`PENDING`, `CONFIRMED`, `FINALIZED`, `REORGED`) and `chain_id` / `block_number` / `tx_hash`.

## 2. Reusable Interfaces for Neighboring `Trading-DeFi` Projects

Sibling project directories in this repository:
- `on-chain-market-data-platform/`: Can feed normalized mark/index price streams and funding observations into `PriceTick` and `FundingRateEvent` via a thin adapter implementing `VenueAdapter` (without importing internal modules across projects).
- `cex-dex-execution-simulator/`: Simulated execution fills can be converted directly into `TradeFill` records and fed into `PerpetualEngine` to evaluate downstream margin impact, funding carry, and liquidation risk.
- `stablecoin-depeg-risk-engine/`: Collateral haircut or depeg stress scenarios can be coupled externally by scaling collateral valuations or emitting collateral transfer events through `MockVenueAdapter`.

> **Isolation rule:** Each project remains independently runnable with zero cross-project imports. All integrations should use the versioned JSON schema (`1.0.0`) or `VenueAdapter` interface rather than copying domain code.

## 3. Dependency and License Inventory

| Component | Version | License | Scope |
|---|---|---|---|
| Python Standard Library (`decimal`, `sqlite3`, `unittest`, `json`, `hashlib`, `dataclasses`, `logging`, `argparse`) | Python >= 3.9 (verified on 3.9.6) | PSF License 2.0 | Runtime & test |
| `pytest` (optional test runner) | >= 7.0 | MIT | Optional dev only |
| Original engine source, fixtures, and docs | `0.1.0` | MIT | Project code |

All fixtures are 100% synthetic and hand-crafted for educational/research verification. No external market data dumps, customer records, API keys, wallet credentials, or proprietary artifacts exist anywhere in this repository.
