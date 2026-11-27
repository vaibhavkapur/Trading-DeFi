# Integration Boundaries, Compatibility, and Provenance

## 1. Adapter Boundaries

Protocol, venue, storage, and tabular integrations are isolated under `src/stablecoin_depeg_risk/adapters/` so core domain math never imports external SDKs or touches I/O:

| Adapter | File | Responsibility | Production Replacement Pattern |
|---|---|---|---|
| Market & Protocol Input | `adapters/fixtures.py` | Loads deterministic JSON fixtures and validates them into `RawPriceObservation`, `RawPoolDepthObservation`, `RawReserveAttestation`, and stress inputs. | Replace with read-only CEX/DEX/RPC/oracle feed adapters emitting the exact same integer-unit contracts defined in `docs/contracts.md`. |
| Persistence & Replay | `adapters/storage.py` | SQLite repository storing versioned runs, raw inputs, indicator snapshots, alerts, stress results, and backtest reports for deterministic replay. | Swap for PostgreSQL/TimescaleDB implementing the same repository methods while preserving raw input snapshots for replay. |
| Tabular Export | `adapters/dataframe.py` | Uses `polars.DataFrame` when installed; falls back to stdlib `csv` with identical column schema. | Install optional `polars` extra (`pip install -e ".[polars]"`). |
| HTTP API & Dashboard | `api/app.py` | Framework-agnostic `RiskApiController` served by stdlib `ThreadingHTTPServer` offline or optional `FastAPI` (`create_fastapi_app`). | Install optional `api` extra (`pip install -e ".[api]"`) and run behind Uvicorn/TLS reverse proxy. |

## 2. Neighboring `Trading-DeFi` Repository Interfaces

Sibling projects at the root of `Trading-DeFi`:
- `on-chain-market-data-platform/`: Natural upstream producer for finalized on-chain pool reserve snapshots and normalized CEX/DEX tick feeds matching `RawPriceObservation` and `RawPoolDepthObservation`.
- `amm-liquidity-management-engine/`: Complementary concentrated-liquidity AMM reserve simulator; could supply synthetic pool depth curves into `RawPoolDepthObservation` via a standalone translation adapter.
- `dex-aggregation-engine/`: Natural downstream consumer of `RiskIndicatorSnapshot` (`risk_regime`, `abs_peg_deviation_bps`, `quorum_met`) to halt or penalize routes involving depegging stablecoins.

Per architectural guidelines, this project keeps **zero cross-project code imports** and communicates strictly through versioned JSON/CSV/HTTP contracts (`schema_version = "1.0.0"`). No proprietary code is referenced or imported.

## 3. Dependency Licenses

| Dependency | Scope | License | Status in Offline Verification |
|---|---|---|---|
| Python Standard Library (3.9.6 & 3.12.15) | Core runtime, SQLite, HTTP, CLI, tests | PSF-2.0 | Verified |
| `polars` (`>=1.0,<2.0`) | Optional tabular extra | MIT | Not installed offline (adapter provided) |
| `fastapi` (`>=0.115,<1.0`) | Optional REST API extra | MIT | Not installed offline (adapter provided) |
| `uvicorn` (`>=0.30,<1.0`) | Optional ASGI server extra | BSD-3-Clause | Not installed offline |
| `pytest` / `httpx` | Optional dev test extras | MIT / BSD-3-Clause | Not installed offline (`unittest` verified) |

## 4. Fixture Provenance

All fixture files in `data/fixtures/` (`reference_minimal.json`, `reference_expected.json`, `edge_cases.json`, `spike_vs_sustained.json`, `synthetic_redemption_stress.json`, `labelled_backtest.json`) are **100% original synthetic datasets** authored specifically for this prototype. No proprietary vendor feeds, real customer records, or confidential issuer documents are included.
