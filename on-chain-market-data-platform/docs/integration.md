# Integration & Adapter Boundaries

## 1. Internal Adapter Boundaries

This platform keeps all protocol, transport, and storage concerns behind narrow Go interfaces in `src/adapters/`:

| Interface | File | Offline Implementation | Optional External Target |
|---|---|---|---|
| `BlockSource` | `src/adapters/source.go` | `FixtureSource`, `EthereumJSONRPCSource` (tested via mock HTTP transport) | Permitted Ethereum JSON-RPC 2.0 archive/full node |
| `StateStore` | `src/adapters/store.go` | `FileCheckpointStore` (atomic SHA-256 JSON), `MemoryStore` | PostgreSQL using [sql/schema.sql](../sql/schema.sql) |
| `EventPublisher` | `src/adapters/publisher.go` | `NoopPublisher`, `JSONLTopicPublisher` | Apache Kafka / Redpanda topic producer (disabled by default) |

## 2. Reusable Interfaces Across `Trading-DeFi` Sibling Projects

Paths below were verified in this repository; integration is designed via **independent JSON/HTTP contracts** (no copied implementations or cross-language tightly coupled imports):

1. **`amm-liquidity-management-engine/src/amm_engine/models.py`**
   - **Shared data conventions:** `SCHEMA_VERSION = "1.0.0"`, exact integer base units (`raw_amount: int`), `sqrt_price_x96` (Q64.96 integer), `TokenSpec(symbol, decimals, address)`, and explicit `ChainFinality` (`FINALIZED`, `SAFE`).
   - **Integration path:** `amm-liquidity-management-engine` can consume `GET /api/v1/swaps?finality=FINALIZED` and `GET /api/v1/liquidity?finality=FINALIZED` directly as historical pool swap/tick/liquidity feeds, mapping `sqrt_price_x96`, `tick`, `amount_in_raw`, and `amount_out_raw` without float conversion.
2. **`cex-dex-execution-simulator/src/cex_dex_sim/__init__.py`**
   - **Shared data conventions:** `SCHEMA_VERSION = "1.0.0"`, exact integer token units, explicit decimal validation, and finality states.
   - **Integration path:** `cex-dex-execution-simulator` can replay canonical DEX execution timelines from `GET /api/v1/swaps?from_block=X&to_block=Y` and inspect `GET /api/v1/reorgs` to model DEX settlement/reorg risk alongside CEX quotes.
3. **`crypto-derivatives-trading-engine/`**
   - **Shared data conventions:** Versioned JSON configs (`config/default.json`, `config/strict_finality.json`) and seeded deterministic scenarios.
   - **Integration path:** Can consume `GET /api/v1/swaps` and `GET /api/v1/aggregates` as spot reference DEX feeds with explicit finality filtering (`SAFE` or `FINALIZED`).

## 3. Compatibility & Non-Goals

- **No proprietary code:** Zero dependencies on external proprietary systems or confidential artifacts.
- **No funded wallets or signing keys:** Read-only market data indexing only.
- **Optional PostgreSQL / Kafka:** Setting `postgres_enabled: true` or `kafka_enabled: true` in config intentionally returns an explicit error (`UNSUPPORTED_IN_OFFLINE_MODE`) until a separate production deployment review wires live drivers and credentials.
