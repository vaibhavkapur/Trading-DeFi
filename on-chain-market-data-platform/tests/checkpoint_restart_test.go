package tests

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"testing"

	"on-chain-market-data-platform/src/adapters"
	"on-chain-market-data-platform/src/domain"
	"on-chain-market-data-platform/src/service"
)

func TestRestartFromCheckpointMatchesUninterruptedRun(t *testing.T) {
	tmpDir := t.TempDir()
	cpPath := filepath.Join(tmpDir, "checkpoint.json")

	src, err := adapters.LoadFixtureSource(fixturePath("reference_chain.json"))
	if err != nil {
		t.Fatalf("load fixture: %v", err)
	}
	cfg := service.Config{
		ConfigVersion:          "1.0.0",
		ChainID:                1,
		SourceType:             "fixture",
		FixturePath:            fixturePath("reference_chain.json"),
		StatePath:              cpPath,
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 4,
		MaxReorgDepth:          12,
		StrictABI:              true,
	}

	// Clean uninterrupted baseline
	cleanIdx, _ := service.NewIndexer(cfg, adapters.NewMemoryStore(), adapters.NoopPublisher{}, io.Discard)
	cleanRep, err := cleanIdx.IngestFromSource(context.Background(), src, 0, false)
	if err != nil {
		t.Fatalf("clean run: %v", err)
	}

	// Phase 1: ingest only first 2 blocks (100, 101) and "crash"
	store := adapters.NewFileCheckpointStore(cpPath)
	idx1, err := service.NewIndexer(cfg, store, adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		t.Fatalf("idx1 init: %v", err)
	}
	if idx1.ResumedFromCheckpoint() {
		t.Fatalf("expected fresh start on phase 1")
	}
	rep1, err := idx1.IngestFromSource(context.Background(), src, 2, false)
	if err != nil {
		t.Fatalf("phase 1 ingest: %v", err)
	}
	if rep1.Checkpoint.LastBlockNumber != 101 {
		t.Fatalf("expected phase 1 head=101, got %d", rep1.Checkpoint.LastBlockNumber)
	}

	// Phase 2: restart brand-new Indexer from disk checkpoint and replay full stream
	idx2, err := service.NewIndexer(cfg, store, adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		t.Fatalf("idx2 restart: %v", err)
	}
	if !idx2.ResumedFromCheckpoint() {
		t.Fatalf("expected idx2 to resume from disk checkpoint")
	}
	rep2, err := idx2.IngestFromSource(context.Background(), src, 0, false)
	if err != nil {
		t.Fatalf("phase 2 ingest: %v", err)
	}

	if rep2.Diagnostics.DuplicateBlocksSkipped != 2 {
		t.Fatalf("expected 2 already-indexed blocks skipped idempotently, got %d", rep2.Diagnostics.DuplicateBlocksSkipped)
	}
	if rep2.Checkpoint.LastBlockNumber != cleanRep.Checkpoint.LastBlockNumber || rep2.Checkpoint.LastBlockHash != cleanRep.Checkpoint.LastBlockHash {
		t.Fatalf("restarted checkpoint head mismatch: got #%d %s, want #%d %s",
			rep2.Checkpoint.LastBlockNumber, rep2.Checkpoint.LastBlockHash, cleanRep.Checkpoint.LastBlockNumber, cleanRep.Checkpoint.LastBlockHash)
	}

	bClean, _ := json.Marshal(cleanRep.CanonicalSwaps)
	bRestart, _ := json.Marshal(rep2.CanonicalSwaps)
	if string(bClean) != string(bRestart) {
		t.Fatalf("restarted canonical swaps differ from clean run:\nclean=%s\nrestart=%s", string(bClean), string(bRestart))
	}
	aggClean, _ := json.Marshal(cleanRep.PoolAggregates)
	aggRestart, _ := json.Marshal(rep2.PoolAggregates)
	if string(aggClean) != string(aggRestart) {
		t.Fatalf("restarted pool aggregates differ from clean run")
	}
}

func TestReorgAcrossCheckpointRestartBoundary(t *testing.T) {
	tmpDir := t.TempDir()
	cpPath := filepath.Join(tmpDir, "reorg_cp.json")
	src, err := adapters.LoadFixtureSource(fixturePath("reorg_scenario.json"))
	if err != nil {
		t.Fatalf("load reorg fixture: %v", err)
	}
	cfg := service.Config{
		ConfigVersion:          "1.0.0",
		ChainID:                1,
		SourceType:             "fixture",
		FixturePath:            fixturePath("reorg_scenario.json"),
		StatePath:              cpPath,
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 5,
		MaxReorgDepth:          6,
		StrictABI:              true,
	}

	store := adapters.NewFileCheckpointStore(cpPath)
	// Phase 1: ingest fork A (blocks 200, 201A, 202A) and stop
	idx1, _ := service.NewIndexer(cfg, store, adapters.NoopPublisher{}, io.Discard)
	rep1, err := idx1.IngestFromSource(context.Background(), src, 3, false)
	if err != nil {
		t.Fatalf("phase 1: %v", err)
	}
	if rep1.Checkpoint.LastBlockNumber != 202 || rep1.Diagnostics.ReorgCount != 0 {
		t.Fatalf("unexpected phase 1 state: head=%d reorgs=%d", rep1.Checkpoint.LastBlockNumber, rep1.Diagnostics.ReorgCount)
	}

	// Phase 2: restart from checkpoint and apply remaining stream (fork B triggers reorg across restart!)
	idx2, err := service.NewIndexer(cfg, store, adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		t.Fatalf("restart: %v", err)
	}
	rep2, err := idx2.IngestFromSource(context.Background(), src, 0, false)
	if err != nil {
		t.Fatalf("phase 2: %v", err)
	}
	if rep2.Diagnostics.ReorgCount != 1 || rep2.Diagnostics.CanonicalSwaps != 3 || rep2.Diagnostics.OrphanedSwaps != 2 {
		t.Fatalf("reorg across restart mismatch: %+v", rep2.Diagnostics)
	}
}

func TestCorruptCheckpointDetection(t *testing.T) {
	tmpDir := t.TempDir()
	cpPath := filepath.Join(tmpDir, "corrupt_cp.json")
	src, _ := adapters.LoadFixtureSource(fixturePath("reference_chain.json"))
	cfg := service.Config{
		ConfigVersion:          "1.0.0",
		ChainID:                1,
		SourceType:             "fixture",
		FixturePath:            fixturePath("reference_chain.json"),
		StatePath:              cpPath,
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 4,
		MaxReorgDepth:          12,
		StrictABI:              true,
	}
	store := adapters.NewFileCheckpointStore(cpPath)
	idx1, _ := service.NewIndexer(cfg, store, adapters.NoopPublisher{}, io.Discard)
	if _, err := idx1.IngestFromSource(context.Background(), src, 2, false); err != nil {
		t.Fatalf("seed checkpoint: %v", err)
	}

	// 1. Tamper with checkpoint SHA-256 checksum
	raw, err := os.ReadFile(cpPath)
	if err != nil {
		t.Fatalf("read checkpoint: %v", err)
	}
	var env map[string]any
	if err := json.Unmarshal(raw, &env); err != nil {
		t.Fatalf("unmarshal checkpoint: %v", err)
	}
	env["sha256"] = "0000000000000000000000000000000000000000000000000000000000000000"
	badBytes, err := json.MarshalIndent(env, "", "  ")
	if err != nil {
		t.Fatalf("marshal tampered checkpoint: %v", err)
	}
	if err := os.WriteFile(cpPath, badBytes, 0o644); err != nil {
		t.Fatalf("write tampered checkpoint: %v", err)
	}

	_, err = service.NewIndexer(cfg, store, adapters.NoopPublisher{}, io.Discard)
	if !errors.Is(err, domain.ErrCheckpointCorrupt) {
		t.Fatalf("expected ErrCheckpointCorrupt for tampered checksum, got %v", err)
	}

	// 2. Truncated/malformed JSON checkpoint
	if err := os.WriteFile(cpPath, []byte("{truncated"), 0o644); err != nil {
		t.Fatalf("write truncated checkpoint: %v", err)
	}
	_, err = service.NewIndexer(cfg, store, adapters.NoopPublisher{}, io.Discard)
	if !errors.Is(err, domain.ErrCheckpointCorrupt) {
		t.Fatalf("expected ErrCheckpointCorrupt for truncated JSON, got %v", err)
	}
}
