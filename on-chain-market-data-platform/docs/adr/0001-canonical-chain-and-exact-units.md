# ADR-0001: Canonical-Chain State Machine and Exact Integer Token Units

- **Status:** Accepted
- **Date:** 2026-11-27
- **Project:** On-Chain Market Data Platform (`on-chain-market-data-platform`)

## Context

On-chain market data pipelines face two recurring sources of silent financial corruption:
1. **Chain reorganizations and duplicate log deliveries**, which can double-count swap volume or leave orphaned trades in historical candles and liquidity aggregates.
2. **Floating-point precision loss**, especially across tokens with heterogeneous decimals (e.g., 0-decimal tokens, 6-decimal USDC, 8-decimal WBTC, 18-decimal WETH, and 24-decimal synthetic assets) and 256-bit EVM integer widths (`uint256`, `int256`, `uint160` `sqrtPriceX96`).

## Decision

1. **Isolate canonical-chain state accounting in a pure, I/O-free domain package (`src/domain`).**
   - `ChainEngine` owns block lineage (`blocksByHash`, `canonicalByNumber`), log deduplication (`seenLogKeys`), finality classification (`PROVISIONAL`, `SAFE`, `FINALIZED`, `ORPHANED`), and audited reorg rollback (`ReorgRecord`).
   - All I/O (fixtures, Ethereum JSON-RPC, disk checkpoints, HTTP serving) lives strictly in `src/adapters`, `src/service`, and `src/api`.
2. **Use exact arbitrary-precision integers (`math/big.Int`) and base-10 string serialization at all boundaries.**
   - Raw amounts (`amount_in_raw`, `amount_out_raw`, `amount0_raw`, `amount1_raw`, `sqrt_price_x96`, `liquidity_after`) are emitted as exact base-10 integer strings.
   - Human-readable decimal amounts (`amount_in_decimal`, etc.) are computed using pure integer division (`QuoRem` against `10^decimals`) with explicit support for `0 <= decimals <= 36` and explicit rejection (`ErrUnsupportedDecimals`) outside that range.
3. **Require atomic checksum-verified snapshots for checkpoint restarts.**
   - `FileCheckpointStore` wraps serialized `EngineSnapshot` payloads in a SHA-256 envelope written via `tmp` + `fsync` + atomic `rename`, failing loudly with `ErrCheckpointCorrupt` on tampering or partial writes.

## Consequences

- **Positive:**
  - Deterministic, byte-identical replay across clean runs, checkpoint restarts, and independent Python oracle verification (0-discrepancy tolerance).
  - Reorg rollbacks restore exact canonical state and aggregates with zero residual orphaned volume.
  - Zero third-party Go dependencies; builds and runs completely offline.
- **Negative / Limitations:**
  - Snapshot size grows linearly with indexed history in the local file store; high-volume production deployments require implementing the `StateStore` interface against the provided PostgreSQL schema (`sql/schema.sql`).
  - Downstream consumers expecting JSON numbers must parse base-10 decimal/integer strings explicitly.
