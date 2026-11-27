# Integration Guide — CEX-DEX Execution Simulator

## 1. Adapter Boundaries

All external I/O and venue data formats live inside `src/cex_dex_sim/adapters/`. Core math (`domain/`) and discrete-event orchestration (`engine/`) never read files, inspect environment variables, or open sockets.

Structural `typing.Protocol` interfaces defined in `src/cex_dex_sim/adapters/protocols.py`:

- **`CexFeedAdapter`:** yields normalized `CexOrderBookSnapshot` records (`price_e8`, `size_base_atomic`, explicit `base_decimals`/`quote_decimals`, normalized timestamps).
- **`DexPoolAdapter`:** yields normalized `DexPoolState` snapshots (exact atomic reserves, `chain_id`, `block_number`, `lp_fee_bps`).
- **`GasOracleAdapter`:** yields `GasSnapshot` records (`gas_price_wei`, `native_price_quote_e8`).
- **`ReportExporter`:** writes `SimulationResult` payloads to JSON, CSV, or optional Polars tables.

## 2. Sibling Repository Interfaces (`Trading-DeFi`)

Sibling project directories at the root of `Trading-DeFi`:
- `on-chain-market-data-platform/`
- `dex-aggregation-engine/`
- `amm-liquidity-management-engine/`

To keep each project independently runnable, **no cross-project imports are performed**. Integrate via independent adapter wrappers conforming to `protocols.py` rather than copying math implementations:

1. **`on-chain-market-data-platform` → `DexPoolAdapter` & `GasOracleAdapter`:** feed historical archive pool reserves and block base fees directly as `dex_pool` / `gas_update` events in `schema_version = "1.0.0"`.
2. **`dex-aggregation-engine` → multi-pool routing pre-step:** produce route-level effective `DexPoolState` or quote fixtures evaluated alongside CEX L2 replay.
3. **`amm-liquidity-management-engine` → inventory rebalancing feedback:** consume `SimulationResult.inventory_final` and `exposure_history` to evaluate LP inventory hedges.

## 3. Optional Ecosystem Integrations

| Optional Package | Extra | Behavior When Installed | Fallback When Absent |
|---|---|---|---|
| `simpy>=4.1.1` | `.[simpy]` | Enables `scheduler_backend = "simpy"` (`SimPyEventScheduler`) | Default `stdlib_heap` deterministic priority-queue scheduler |
| `polars>=1.9.0` | `.[polars]` | Enables `analytics.to_polars_dataframe()` | Structured JSON/dict comparison tables (`compare_simulation_runs`) |
| `pytest>=8.3.0` | `.[dev]` | Runs `tests/` via `pytest` | Built-in `python3 -m unittest discover -s tests -v` |

## 4. Dependency Licenses & Provenance

- **Runtime core:** Python Standard Library only (PSF License).
- **Optional dependencies (not bundled):** `simpy` (MIT), `polars` (MIT), `pytest` (MIT).
- **Fixtures:** 100% original synthetic educational/research fixtures authored for this repository (`data/fixtures/`). Zero real customer data, exchange credentials, funded wallets, or proprietary artifacts.

## 5. Production Boundaries (Explicitly Disabled / Out of Scope)

Live exchange APIs, private keys, signing wallets, RPC transaction broadcast, and live order routing are **not implemented** and remain out of scope. Any future production adaptation requires separate security, key-management, legal, compliance, and risk reviews.
