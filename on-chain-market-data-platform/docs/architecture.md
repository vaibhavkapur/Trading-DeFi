# Architecture — On-Chain Market Data Platform

## 1. Component Architecture

Protocol and I/O adapters are strictly separated from pure domain math, ABI decoding, and canonical-chain state accounting.

```mermaid
flowchart LR
    subgraph Sources["Protocol / Source Adapters (src/adapters)"]
        FIX["FixtureSource (Offline JSON)"]
        RPC["EthereumJSONRPCSource (HTTP JSON-RPC 2.0)"]
    end

    subgraph Orchestration["Service Layer (src/service)"]
        CFG["Config Validator"]
        IDX["Checkpointed Indexer"]
    end

    subgraph Core["Pure Domain Engine (src/domain — Zero I/O)"]
        VAL["Boundary Validator"]
        ABI["Keccak-256 & ABI Decoder (V2 / V3)"]
        NORM["Exact-Unit Normalizer (big.Int)"]
        CAN["Canonical-Chain & Reorg State Machine"]
    end

    subgraph Sinks["Persistence & Serving"]
        STORE["FileCheckpointStore (Atomic SHA-256 Snapshot)"]
        PG["PostgreSQL DDL Reference (sql/schema.sql)"]
        PUB["EventPublisher (Noop / JSONL Topic)"]
        API["HTTP Query API & Freshness Dashboard (src/api)"]
    end

    FIX --> IDX
    RPC --> IDX
    CFG --> IDX
    IDX --> VAL --> ABI --> NORM --> CAN
    CAN --> STORE
    CAN -. "Optional schema" .-> PG
    IDX --> PUB
    IDX --> API
```

## 2. Ingestion & Reorg Data Flow

```mermaid
sequenceDiagram
    participant Src as BlockSource
    participant Idx as Indexer
    participant Eng as ChainEngine (domain)
    participant Store as FileCheckpointStore

    Idx->>Store: Load() checksum-verified snapshot
    Store-->>Idx: Restore ChainEngine (or fresh init)
    loop For each block in stream
        Idx->>Src: FetchBlocks()
        Idx->>Eng: ApplyBlock(rawBlock)
        Eng->>Eng: Validate headers, logs, chain_id
        alt Duplicate canonical block hash
            Eng-->>Idx: Action = DUPLICATE (idempotent no-op)
        else Missing block gap (number > head + 1)
            Eng-->>Idx: ErrMissingBlock (no state mutation)
        else Fork / Reorg detected
            Eng->>Eng: Verify common ancestor, finality & max_reorg_depth
            Eng->>Eng: Pre-decode all logs atomically
            Eng->>Eng: Mark orphaned blocks & events ORPHANED
            Eng->>Eng: Commit new canonical block & recompute finality
            Eng-->>Idx: Action = REORGED + ReorgRecord
        else Normal head extension
            Eng->>Eng: Pre-decode & deduplicate logs
            Eng->>Eng: Commit canonical block & update finality
            Eng-->>Idx: Action = EXTENDED
        end
        Idx->>Store: Save(Snapshot) atomic tmp+fsync+rename
    end
```

## 3. Core Invariants

1. **Zero Duplicate Canonical Events:** Every log is keyed by `(block_hash, tx_hash, log_index)` and every canonical event carries a deterministic `event_id = chain_id:block_hash:tx_hash:log_index:schema_version`. Replaying a block or duplicating a log inside a block is strictly idempotent.
2. **Atomic Per-Block State Transitions:** In `strict_abi = true` mode, all logs in a block are decoded and normalized *before* any canonical state mutation or rollback occurs. A decode failure never leaves half-applied block state.
3. **Exact Integer Accounting:** Token quantities never pass through IEEE-754 floating point. Base units are stored as arbitrary-precision base-10 integer strings; fixed-point decimals are computed via `big.Int.QuoRem`.
4. **Explicit Finality Progression:** Every block and normalized event carries one of four explicit states:
   - `PROVISIONAL`: `< safe_confirmations` behind canonical head.
   - `SAFE`: `>= safe_confirmations` and `< finalized_confirmations` behind head.
   - `FINALIZED`: `>= finalized_confirmations` behind head (monotonic; cannot be reorganized).
   - `ORPHANED`: Rolled back during a canonical reorganization (excluded from default canonical queries, retained for auditability when `include_orphaned=true`).
5. **Reorg Safety Bounds:** Any reorg attempting to roll back a `FINALIZED` block returns `ErrFinalizedReorg`; any reorg deeper than `max_reorg_depth` returns `ErrReorgDepthExceeded`.
6. **Aggregate Equivalence Under Rollback:** `PoolAggregates()` computes sums exclusively over canonical events, guaranteeing that rolling back fork A leaves zero residual volume or liquidity from orphaned events.

## 4. Key Trade-offs

| Decision | Chosen Approach | Trade-off / Rationale |
|---|---|---|
| Pure-Go Keccak-256 & ABI decoder | Zero external dependencies | Eliminates supply-chain and offline build friction while matching Ethereum mainnet topic0 hashes byte-for-byte. Limited to static-width DEX event layouts currently registered. |
| Atomic JSON+SHA-256 checkpoint store | Local `FileCheckpointStore` + reference `sql/schema.sql` | Enables deterministic offline restart & tamper detection without requiring a running PostgreSQL server; large multi-million-block histories should swap in the PostgreSQL `StateStore` implementation. |
| Retain orphaned events with `is_canonical=false` | Soft-orphan rollback instead of hard delete | Preserves complete audit provenance for post-reorg forensics and replayable historical analysis at the cost of modest extra storage. |
| Recomputation of pool aggregates from canonical set | Exact scan over canonical events | Guarantees 100% rollback exactness and zero drift across arbitrary reorgs; for production scale, incremental per-block delta checkpoints can replace full scans. |
