package service

import (
	"context"
	"encoding/json"
	"io"
	"runtime"
	"sync"
	"time"

	"on-chain-market-data-platform/src/adapters"
	"on-chain-market-data-platform/src/domain"
)

// RuntimeInfo records deterministic environment metadata in all generated reports.
type RuntimeInfo struct {
	GoVersion     string `json:"go_version"`
	GOOS          string `json:"goos"`
	GOARCH        string `json:"goarch"`
	ConfigVersion string `json:"config_version"`
	SchemaVersion string `json:"schema_version"`
}

// RunReport is the machine-readable output of an ingestion run.
type RunReport struct {
	RunType         string                            `json:"run_type"`
	SourceID        string                            `json:"source_id"`
	Runtime         RuntimeInfo                       `json:"runtime"`
	Checkpoint      domain.Checkpoint                 `json:"checkpoint"`
	Freshness       domain.FreshnessMetrics           `json:"freshness"`
	Diagnostics     domain.Diagnostics                `json:"diagnostics"`
	PoolAggregates  map[string]domain.PoolAggregate   `json:"pool_aggregates"`
	Reorgs          []domain.ReorgRecord              `json:"reorgs"`
	CanonicalSwaps  []domain.NormalizedSwap           `json:"canonical_swaps"`
	CanonicalLiq    []domain.NormalizedLiquidityEvent `json:"canonical_liquidity_events"`
	BlockResults    []domain.BlockIngestResult        `json:"block_results"`
	Errors          []string                          `json:"errors,omitempty"`
}

// LogEntry is a structured JSON diagnostic log line.
type LogEntry struct {
	Level       string `json:"level"`
	Event       string `json:"event"`
	ChainID     uint64 `json:"chain_id"`
	BlockNumber uint64 `json:"block_number,omitempty"`
	BlockHash   string `json:"block_hash,omitempty"`
	Action      string `json:"action,omitempty"`
	Detail      string `json:"detail,omitempty"`
}

// Indexer coordinates checkpoint loading, block ingestion, atomic checkpointing, and thread-safe queries.
type Indexer struct {
	mu                sync.RWMutex
	cfg               Config
	engine            *domain.ChainEngine
	store             adapters.StateStore
	publisher         adapters.EventPublisher
	logOut            io.Writer
	sourceLatestBlock uint64
	lastElapsedMs     int64
	resumedFromDisk   bool
}

// NewIndexer initializes an Indexer, restoring persisted state if a checkpoint exists.
func NewIndexer(cfg Config, store adapters.StateStore, pub adapters.EventPublisher, logOut io.Writer) (*Indexer, error) {
	if err := ValidateConfig(cfg); err != nil {
		return nil, err
	}
	if store == nil {
		store = adapters.NewMemoryStore()
	}
	if pub == nil {
		pub = adapters.NoopPublisher{}
	}
	if logOut == nil {
		logOut = io.Discard
	}

	snap, found, err := store.Load()
	if err != nil {
		return nil, err
	}
	var eng *domain.ChainEngine
	resumed := false
	if found {
		eng, err = domain.RestoreFromSnapshot(*snap)
		if err != nil {
			return nil, err
		}
		resumed = true
	} else {
		eng, err = domain.NewChainEngine(cfg.EngineConfig())
		if err != nil {
			return nil, err
		}
	}

	return &Indexer{
		cfg:             cfg,
		engine:          eng,
		store:           store,
		publisher:       pub,
		logOut:          logOut,
		resumedFromDisk: resumed,
	}, nil
}

func (idx *Indexer) ResumedFromCheckpoint() bool {
	idx.mu.RLock()
	defer idx.mu.RUnlock()
	return idx.resumedFromDisk
}

func (idx *Indexer) log(entry LogEntry) {
	entry.ChainID = idx.cfg.ChainID
	b, err := json.Marshal(entry)
	if err == nil {
		_, _ = idx.logOut.Write(append(b, '\n'))
	}
}

// IngestFromSource pulls metadata and blocks from a BlockSource and applies them with checkpointing.
// If stopAfterN > 0, stops after applying that many blocks (useful for checkpoint restart simulation).
func (idx *Indexer) IngestFromSource(ctx context.Context, src adapters.BlockSource, stopAfterN int, continueOnError bool) (RunReport, error) {
	idx.mu.Lock()
	defer idx.mu.Unlock()

	tokens, pools := src.Metadata()
	for _, t := range tokens {
		if err := idx.engine.RegisterToken(t); err != nil {
			return RunReport{}, err
		}
	}
	for _, p := range pools {
		if err := idx.engine.RegisterPool(p); err != nil {
			return RunReport{}, err
		}
	}

	blocks, err := src.FetchBlocks(ctx)
	if err != nil {
		return RunReport{}, err
	}
	latest, err := src.LatestBlockNumber(ctx)
	if err == nil {
		idx.sourceLatestBlock = latest
	}

	start := time.Now()
	results := make([]domain.BlockIngestResult, 0, len(blocks))
	errs := make([]string, 0)
	processedThisRun := 0

	for _, blk := range blocks {
		if stopAfterN > 0 && processedThisRun >= stopAfterN {
			break
		}
		res, applyErr := idx.engine.ApplyBlock(blk)
		if applyErr != nil {
			idx.log(LogEntry{
				Level:       "ERROR",
				Event:       "block_apply_failed",
				BlockNumber: blk.Number,
				BlockHash:   blk.Hash,
				Detail:      applyErr.Error(),
			})
			if !continueOnError {
				return idx.buildReport("ingest", src.SourceID(), results, append(errs, applyErr.Error()), time.Since(start)), applyErr
			}
			errs = append(errs, applyErr.Error())
			continue
		}

		if err := idx.store.Save(idx.engine.Snapshot()); err != nil {
			return RunReport{}, err
		}
		if err := idx.publisher.PublishBlockResult(res); err != nil {
			return RunReport{}, err
		}

		idx.log(LogEntry{
			Level:       "INFO",
			Event:       "block_indexed",
			BlockNumber: res.BlockNumber,
			BlockHash:   res.BlockHash,
			Action:      res.Action,
		})
		results = append(results, res)
		processedThisRun++
	}

	elapsed := time.Since(start)
	idx.lastElapsedMs = elapsed.Milliseconds()
	if idx.lastElapsedMs == 0 {
		idx.lastElapsedMs = 1
	}
	return idx.buildReport("ingest", src.SourceID(), results, errs, elapsed), nil
}

func (idx *Indexer) buildReport(runType, sourceID string, results []domain.BlockIngestResult, errs []string, elapsed time.Duration) RunReport {
	ms := elapsed.Milliseconds()
	if ms <= 0 {
		ms = 1
	}
	var refNow int64
	if blks := idx.engine.CanonicalBlocks(); len(blks) > 0 {
		refNow = int64(blks[len(blks)-1].Timestamp)
	}
	return RunReport{
		RunType:  runType,
		SourceID: sourceID,
		Runtime: RuntimeInfo{
			GoVersion:     runtime.Version(),
			GOOS:          runtime.GOOS,
			GOARCH:        runtime.GOARCH,
			ConfigVersion: idx.cfg.ConfigVersion,
			SchemaVersion: idx.cfg.SchemaVersion,
		},
		Checkpoint:     idx.engine.Checkpoint(),
		Freshness:      idx.engine.ComputeFreshness(idx.sourceLatestBlock, refNow, ms),
		Diagnostics:    idx.engine.Diagnostics(),
		PoolAggregates: idx.engine.PoolAggregates(),
		Reorgs:         idx.engine.Reorgs(),
		CanonicalSwaps: idx.engine.QuerySwaps(domain.QueryFilter{}),
		CanonicalLiq:   idx.engine.QueryLiquidity(domain.QueryFilter{}),
		BlockResults:   results,
		Errors:         errs,
	}
}

// Read-only thread-safe query methods for API and CLI

func (idx *Indexer) QuerySwaps(f domain.QueryFilter) []domain.NormalizedSwap {
	idx.mu.RLock()
	defer idx.mu.RUnlock()
	return idx.engine.QuerySwaps(f)
}

func (idx *Indexer) QueryLiquidity(f domain.QueryFilter) []domain.NormalizedLiquidityEvent {
	idx.mu.RLock()
	defer idx.mu.RUnlock()
	return idx.engine.QueryLiquidity(f)
}

func (idx *Indexer) AllBlocks() []domain.BlockRecord {
	idx.mu.RLock()
	defer idx.mu.RUnlock()
	return idx.engine.AllBlocks()
}

func (idx *Indexer) Reorgs() []domain.ReorgRecord {
	idx.mu.RLock()
	defer idx.mu.RUnlock()
	return idx.engine.Reorgs()
}

func (idx *Indexer) PoolAggregates() map[string]domain.PoolAggregate {
	idx.mu.RLock()
	defer idx.mu.RUnlock()
	return idx.engine.PoolAggregates()
}

func (idx *Indexer) Metrics() (domain.FreshnessMetrics, domain.Diagnostics, domain.Checkpoint) {
	idx.mu.RLock()
	defer idx.mu.RUnlock()
	var refNow int64
	if blks := idx.engine.CanonicalBlocks(); len(blks) > 0 {
		refNow = int64(blks[len(blks)-1].Timestamp)
	}
	ms := idx.lastElapsedMs
	if ms <= 0 {
		ms = 1
	}
	return idx.engine.ComputeFreshness(idx.sourceLatestBlock, refNow, ms), idx.engine.Diagnostics(), idx.engine.Checkpoint()
}
