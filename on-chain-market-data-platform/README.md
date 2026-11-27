# On-Chain Market Data Platform

Educational and research prototype that indexes, ABI-decodes, normalizes, and serves on-chain DEX swap and liquidity events with canonical-chain tracking, chain reorganization (reorg) rollback, atomic checkpoint restart, replayable historical queries, and a freshness dashboard.

> **Scope & Safety Notice:** Offline, mock, and synthetic fixture prototype only. No live capital, funded wallets, real customer records, production credentials, or proprietary artifacts are used. Live PostgreSQL clusters, Kafka brokers, and mainnet RPC endpoints are explicitly out of scope for offline verification.

## Core Capabilities

- **Checkpointed block/log ingestion & ABI decoding (`src/domain/abi.go`, `src/domain/keccak.go`):** Pure-Go Keccak-256 event signature verification and exact 32-byte EVM ABI decoding for Uniswap V2 (`Swap`, `Mint`, `Burn`) and Uniswap V3 (`Swap`, `Mint`, `Burn`), including signed `int256`/`int24` two's-complement math and strict ABI version validation.
- **Exact-unit normalization with provenance (`src/domain/normalizer.go`):** Exact integer base units (`*big.Int` base-10 strings) and exact fixed-point decimal formatting (`0..36` decimals, zero floating-point rounding) with complete chain/block/tx/log/ABI/finality lineage.
- **Canonical-chain tracking & reorg rollback (`src/domain/canonical.go`):** Detects duplicate logs, duplicate blocks, missing-block gaps, and chain forks; atomically rolls back orphaned blocks/events and recomputes exact pool aggregates while enforcing `max_reorg_depth` and finalized-block immutability.
- **Replayable historical queries & freshness dashboard (`src/api/server.go`):** Deterministic ordered query API (`/api/v1/swaps`, `/api/v1/liquidity`, `/api/v1/blocks`, `/api/v1/reorgs`, `/api/v1/aggregates`, `/api/v1/metrics`) plus an HTML freshness/completeness dashboard (`/dashboard`).
- **Independent Python reference oracle (`scripts/reference_oracle.py`):** Independently decodes raw ABI hex fixtures in Python 3 stdlib and cross-checks Go engine outputs with 0-discrepancy tolerance.

## Project Layout

```text
on-chain-market-data-platform/
├── go.mod                          # Pinned Go toolchain (zero third-party Go deps)
├── Makefile                        # Build, test, demo, benchmark, oracle targets
├── plan.md                         # Original implementation plan
├── config/                         # Versioned JSON runtime configs
├── data/fixtures/                  # Deterministic ABI-encoded test fixtures & expected outputs
├── sql/schema.sql                  # Reference PostgreSQL DDL (optional external adapter)
├── src/
│   ├── domain/                     # Pure I/O-free ABI, validation, normalization & reorg engine
│   ├── adapters/                   # FixtureSource, EthereumJSONRPCSource, FileCheckpointStore, Publisher
│   ├── service/                    # Config validation & checkpointed Indexer orchestrator
│   ├── api/                        # HTTP replayable query API & HTML freshness dashboard
│   └── cmd/indexer/                # CLI entrypoint (ingest, query, serve, demo, benchmark)
├── tests/                          # Unit, integration, and checkpoint-restart regression tests
├── scripts/                        # Fixture generator, Python reference oracle, full check runner
├── docs/                           # Architecture, ADR-0001, contracts, integration, runbook
└── reports/                        # Acceptance report and raw machine-readable outputs
```

## Quickstart & Validation

**Prerequisites:** Go `1.27+` and Python `3.9+` (standard libraries only; no external package downloads required).

```bash
cd on-chain-market-data-platform

# 1. Run full validation suite (vet, race tests, demo, benchmark, Python oracle)
bash scripts/run_all_checks.sh

# Or via Make:
make verify
```

### Individual CLI Commands

```bash
# Run end-to-end deterministic demo and write raw JSON reports to reports/
go run ./src/cmd/indexer demo --out-dir reports

# Run checkpointed ingestion against a specific config
go run ./src/cmd/indexer ingest --config config/default.json --fresh

# Query persisted canonical swaps from CLI
go run ./src/cmd/indexer query --config config/default.json --kind swaps --token USDC

# Serve replayable HTTP API and freshness dashboard (http://127.0.0.1:8080/dashboard)
go run ./src/cmd/indexer serve --config config/default.json

# Run deterministic synthetic benchmark
go run ./src/cmd/indexer benchmark --blocks 1000 --events-per-block 10 --seed 42 --out reports/benchmark_results.json
```

### Example Demo Output

```text
Demo completed successfully.
  Reference chain : head=#104 swaps=3 liquidity=4 completeness=100.00%
  Reorg scenario  : head=#203 reorgs=1 orphaned_blocks=2 canonical_swaps=3 orphaned_swaps=2
  ABI & decimals  : valid_edge_swaps=1 abi_mismatch_errors=2 decode_errors=2
  Checkpoint rstrt: part1_head=#101 -> resumed=true -> final_head=#104 matches_clean=true
Benchmark (1000 blocks, 10000 events, seed=42): 67.92 ms | 14724 blocks/s | 147237 events/s | completeness=100.00% | lag=0
Oracle verification PASSED (0 discrepancies): 3 swaps, 4 liquidity events, 2 pools.
```

## Measured Results vs. Synthetic Fixtures & Targets

All measurements below were observed on `go1.27.1` (`darwin/arm64`) using deterministic synthetic offline fixtures (not live mainnet RPC or external PostgreSQL/Kafka clusters):

| Metric / Check | Source | Observed Result | Raw Artifact |
|---|---|---|---|
| Reference oracle parity | Synthetic fixture (`reference_chain.json`) | **0 discrepancies** (3 swaps, 4 liquidity events, 2 pools) | [oracle_comparison.json](reports/oracle_comparison.json) |
| 2-block reorg rollback | Synthetic fixture (`reorg_scenario.json`) | **Exact state restored** (2 blocks & 2 swaps orphaned; 1 duplicate log skipped) | [reorg_run.json](reports/reorg_run.json) |
| ABI mismatch & edge decimals | Synthetic fixture (`abi_mismatch_and_decimals.json`) | **0-dec & 24-dec exact**; 2 ABI mismatches detected | [abi_decimals_run.json](reports/abi_decimals_run.json) |
| Checkpoint restart parity | Disk atomic checkpoint (`FileCheckpointStore`) | **Exact parity** (`matches_clean_run: true`, 2 blocks skipped idempotently) | [checkpoint_restart_run.json](reports/checkpoint_restart_run.json) |
| Throughput & completeness | Synthetic in-memory benchmark (`seed=42`, 1,000 blks / 10,000 swaps) | **14,724 blocks/s**, **147,237 events/s**, **100.00% completeness**, **0 block lag** (67.92 ms) | [benchmark_results.json](reports/benchmark_results.json) |

## Documentation & Evidence

- [Acceptance Evidence Report](reports/acceptance.md) — Maps every acceptance criterion to passing tests and raw outputs
- [Architecture & Trade-offs](docs/architecture.md) — Component diagram, data flow, and state invariants
- [ADR-0001: Canonical Chain & Exact Units](docs/adr/0001-canonical-chain-and-exact-units.md)
- [Data Contracts](docs/contracts.md) — Input/output schemas, units, finality states, ABI versions, and errors
- [Integration Guide](docs/integration.md) — Adapter boundaries and sibling `Trading-DeFi` interfaces
- [Operator & Developer Runbook](docs/runbook.md) — Validation, diagnostics, and failure recovery steps

## Assumptions, Limitations & Provenance

- **Dependency licenses:** Uses only the Go standard library (BSD-3-Clause) and Python 3 standard library (PSF License). Zero third-party packages are downloaded or vendored.
- **Fixture provenance:** All blocks, hashes, addresses, and ABI payloads in `data/fixtures/` are synthetically generated by [scripts/generate_fixtures.py](scripts/generate_fixtures.py) with deterministic constants. Standard Uniswap V2/V3 event signatures follow public Solidity ABI specifications.
- **Known limitations (untested / out of scope):**
  - Live PostgreSQL persistence (`postgres_enabled: true`) is intentionally disabled in offline mode; reference DDL is provided in [sql/schema.sql](sql/schema.sql).
  - Live Kafka broker streaming (`kafka_enabled: true`) is intentionally disabled; local `JSONLTopicPublisher` and `NoopPublisher` adapters implement the sink contract.
  - Live Ethereum mainnet/testnet RPC network calls are not executed in offline CI; `EthereumJSONRPCSource` is validated against an in-process mock JSON-RPC 2.0 handler.
  - Multi-hop cross-chain reorg correlation and archival pruned-state backfills beyond `max_reorg_depth` are outside scope.
