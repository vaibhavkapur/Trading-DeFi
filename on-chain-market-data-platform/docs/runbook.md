# Operator & Developer Runbook

## 1. Local Setup & Verification

```bash
cd on-chain-market-data-platform

# Verify toolchain versions (Go 1.27+ and Python 3.9+ stdlib only)
go version
python3 --version

# Run full validation pipeline (vet, race tests, demo, benchmark, oracle)
bash scripts/run_all_checks.sh
```

## 2. Short Demo Walkthrough

1. **Run the deterministic demo:**
   ```bash
   go run ./src/cmd/indexer demo --out-dir reports
   ```
   This executes four deterministic scenarios and writes raw outputs under `reports/`:
   - `reference_run.json` — 5-block Uniswap V2/V3 canonical chain
   - `reorg_run.json` — 2-block reorg rollback (`201A/202A` orphaned by `201B/202B/203B`) + duplicate log dedup
   - `abi_decimals_run.json` — 0-decimal and 24-decimal exact formatting + ABI mismatch diagnostics
   - `checkpoint_restart_run.json` — partial ingest (2 blocks) -> reload from disk -> complete remaining blocks with zero duplicates
2. **Verify against the independent Python reference oracle:**
   ```bash
   python3 scripts/reference_oracle.py \
     --fixture data/fixtures/reference_chain.json \
     --actual reports/reference_run.json \
     --expected data/fixtures/expected_reference.json \
     --out reports/oracle_comparison.json
   ```
3. **Launch the replayable query API & freshness dashboard:**
   ```bash
   go run ./src/cmd/indexer serve --config config/reorg_scenario.json
   ```
   Then open `http://127.0.0.1:8081/dashboard` or query JSON endpoints:
   - `GET /health`
   - `GET /api/v1/swaps?pool=0xb4e16d0168e52d35cacd2c6185b44281ec28c9dc`
   - `GET /api/v1/swaps?include_orphaned=true`
   - `GET /api/v1/liquidity`
   - `GET /api/v1/blocks`
   - `GET /api/v1/reorgs`
   - `GET /api/v1/metrics`

## 3. Diagnostic Counters & Freshness Signals

Query `GET /api/v1/metrics` (or `go run ./src/cmd/indexer query --kind metrics`):
- **`freshness.block_lag`**: Must return to `0` at steady state; growing lag indicates RPC stall or decode bottleneck.
- **`freshness.completeness_ratio`**: Expected `1.0` (100%); `< 1.0` indicates unrecovered missing blocks.
- **`diagnostics.missing_block_gaps`**: Non-zero indicates out-of-order or missing blocks from upstream source.
- **`diagnostics.abi_mismatch_errors` / `decode_errors`**: Non-zero indicates ABI registry drift or malformed contract logs.
- **`diagnostics.reorg_count`**: Expected low frequency; inspect `/api/v1/reorgs` for common ancestor and rolled-back block hashes.

## 4. Failure Modes & Recovery Procedures

| Failure Symptom / Error | Cause | Recovery Steps |
|---|---|---|
| `CONFIG_READ_ERROR` / `CONFIG_INVALID` | Missing or malformed config file, or live DB/Kafka flag enabled in offline mode | Pass a valid `--config config/default.json`; ensure `kafka_enabled: false` and `postgres_enabled: false`. |
| `MISSING_BLOCK_GAP` (`ErrMissingBlock`) | Upstream source skipped block `head + 1` | Canonical head is preserved uncorrupted. Backfill missing block `head + 1` from upstream RPC/fixture and resume ingestion; duplicate blocks are skipped idempotently. |
| `ABI_VERSION_MISMATCH` / `PAYLOAD_LENGTH_MISMATCH` (`ErrABIMismatch`) | Pool upgraded or misregistered ABI version | In `strict_abi: true`, ingestion halts atomically before committing the block. Update `PoolMetadata.abi_version` and register the new decoder version, then rerun from checkpoint. For diagnostic triage, run with `strict_abi: false` to log per-event errors while advancing headers. |
| `REORG_DEPTH_EXCEEDED` / `FINALIZED_REORG_REJECTED` | Upstream fork deeper than `max_reorg_depth` or below `finalized_block` | Treat as critical chain anomaly or misconfigured RPC node. Verify upstream node consensus, inspect `/api/v1/reorgs`, and if an intentional historical resync is required, archive the old checkpoint and rerun with `--fresh`. |
| `CHECKPOINT_CHECKSUM_MISMATCH` / `CHECKPOINT_JSON_CORRUPT` (`ErrCheckpointCorrupt`) | Disk corruption or tampered checkpoint file | Engine refuses to silently reset state. Restore the last known good checkpoint backup or remove the corrupt file and replay cleanly from the versioned source with `ingest --fresh`. |
