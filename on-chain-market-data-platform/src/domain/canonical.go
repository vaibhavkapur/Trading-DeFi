package domain

import (
	"errors"
	"fmt"
	"math/big"
	"sort"
	"strings"
)

// QueryFilter defines deterministic replayable historical query filters.
type QueryFilter struct {
	ChainID         uint64
	PoolAddress     string
	TokenSymbol     string
	FromBlock       uint64
	ToBlock         uint64
	Finality        FinalityStatus
	IncludeOrphaned bool
	Offset          int
	Limit           int
}

// EngineSnapshot is a full, deterministic serializable state snapshot for checkpoint persistence and restart.
type EngineSnapshot struct {
	Config          EngineConfig                `json:"config"`
	Checkpoint      Checkpoint                  `json:"checkpoint"`
	Tokens          []TokenMetadata             `json:"tokens"`
	Pools           []PoolMetadata              `json:"pools"`
	Blocks          []BlockRecord               `json:"blocks"`
	Swaps           []NormalizedSwap            `json:"swaps"`
	LiquidityEvents []NormalizedLiquidityEvent  `json:"liquidity_events"`
	Reorgs          []ReorgRecord               `json:"reorgs"`
	Diagnostics     Diagnostics                 `json:"diagnostics"`
}

// ChainEngine is the pure, I/O-free canonical-chain state machine, ABI normalizer, and reorg rollback engine.
type ChainEngine struct {
	cfg               EngineConfig
	tokens            map[string]TokenMetadata
	pools             map[string]PoolMetadata
	blocksByHash      map[string]*BlockRecord
	canonicalByNumber map[uint64]*BlockRecord
	swapsByID         map[string]*NormalizedSwap
	liquidityByID     map[string]*NormalizedLiquidityEvent
	seenLogKeys       map[string]struct{} // blockHash:txHash:logIndex
	reorgs            []ReorgRecord
	checkpoint        Checkpoint
	diag              Diagnostics
}

// NewChainEngine creates a validated ChainEngine.
func NewChainEngine(cfg EngineConfig) (*ChainEngine, error) {
	if cfg.ChainID == 0 {
		return nil, WrapError("INVALID_CONFIG", ErrInvalidInput, "chain_id must be > 0")
	}
	if cfg.SchemaVersion == "" {
		cfg.SchemaVersion = CurrentSchemaVersion
	}
	if cfg.FinalizedConfirmations < cfg.SafeConfirmations {
		return nil, WrapError("INVALID_CONFIG", ErrInvalidInput, "finalized_confirmations must be >= safe_confirmations")
	}
	return &ChainEngine{
		cfg:               cfg,
		tokens:            make(map[string]TokenMetadata),
		pools:             make(map[string]PoolMetadata),
		blocksByHash:      make(map[string]*BlockRecord),
		canonicalByNumber: make(map[uint64]*BlockRecord),
		swapsByID:         make(map[string]*NormalizedSwap),
		liquidityByID:     make(map[string]*NormalizedLiquidityEvent),
		seenLogKeys:       make(map[string]struct{}),
		checkpoint: Checkpoint{
			ChainID:         cfg.ChainID,
			NextIngestedSeq: 1,
			SchemaVersion:   cfg.SchemaVersion,
		},
	}, nil
}

// RegisterToken validates and registers token metadata.
func (e *ChainEngine) RegisterToken(t TokenMetadata) error {
	vt, err := ValidateTokenMetadata(t)
	if err != nil {
		if errors.Is(err, ErrUnsupportedDecimals) {
			e.diag.DecimalErrors++
		}
		return err
	}
	if vt.ChainID != e.cfg.ChainID {
		return WrapError("CHAIN_ID_MISMATCH", ErrInvalidInput, fmt.Sprintf("token chain_id %d != %d", vt.ChainID, e.cfg.ChainID))
	}
	e.tokens[vt.Address] = vt
	return nil
}

// RegisterPool validates and registers pool metadata, verifying its token0/token1 exist.
func (e *ChainEngine) RegisterPool(p PoolMetadata) error {
	vp, err := ValidatePoolMetadata(p)
	if err != nil {
		return err
	}
	if vp.ChainID != e.cfg.ChainID {
		return WrapError("CHAIN_ID_MISMATCH", ErrInvalidInput, fmt.Sprintf("pool chain_id %d != %d", vp.ChainID, e.cfg.ChainID))
	}
	if _, ok := e.tokens[vp.Token0Address]; !ok {
		return WrapError("UNKNOWN_TOKEN", ErrUnknownToken, fmt.Sprintf("pool %s references unregistered token0 %s", vp.Address, vp.Token0Address))
	}
	if _, ok := e.tokens[vp.Token1Address]; !ok {
		return WrapError("UNKNOWN_TOKEN", ErrUnknownToken, fmt.Sprintf("pool %s references unregistered token1 %s", vp.Address, vp.Token1Address))
	}
	e.pools[vp.Address] = vp
	return nil
}

// ApplyBlock processes a validated raw block with canonical-chain tracking, log deduplication,
// missing-block gap detection, ABI decoding, normalization, and reorg rollback.
func (e *ChainEngine) ApplyBlock(raw RawBlock) (BlockIngestResult, error) {
	block, err := ValidateRawBlock(raw, e.cfg.ChainID)
	if err != nil {
		return BlockIngestResult{}, err
	}

	res := BlockIngestResult{
		BlockNumber: block.Number,
		BlockHash:   block.Hash,
	}

	// Idempotent duplicate block check: already canonical with same hash
	if existing, ok := e.blocksByHash[block.Hash]; ok && existing.IsCanonical {
		e.diag.DuplicateBlocksSkipped++
		res.Action = "DUPLICATE"
		return res, nil
	}

	// Determine chain transition BEFORE mutating state
	action := "EXTENDED"
	var reorgAncestor *BlockRecord

	if !e.checkpoint.HasHead {
		action = "INITIALIZED"
	} else if block.Number == e.checkpoint.LastBlockNumber+1 && block.ParentHash == e.checkpoint.LastBlockHash {
		action = "EXTENDED"
	} else if block.Number > e.checkpoint.LastBlockNumber+1 {
		e.diag.MissingBlockGaps++
		return res, WrapError(
			"MISSING_BLOCK_GAP",
			ErrMissingBlock,
			fmt.Sprintf("expected block %d after head %d, got block %d", e.checkpoint.LastBlockNumber+1, e.checkpoint.LastBlockNumber, block.Number),
		)
	} else {
		// Potential reorganization: block.Number <= LastBlockNumber OR parent mismatch at head+1
		parent, ok := e.blocksByHash[block.ParentHash]
		if !ok || !parent.IsCanonical || parent.Number+1 != block.Number {
			return res, WrapError(
				"PARENT_HASH_MISMATCH",
				ErrParentHashMismatch,
				fmt.Sprintf("block %d (%s) parent %s does not match any canonical ancestor at height %d", block.Number, block.Hash, block.ParentHash, block.Number-1),
			)
		}
		if e.checkpoint.FinalizedBlock > 0 && parent.Number < e.checkpoint.FinalizedBlock {
			return res, WrapError(
				"FINALIZED_REORG_REJECTED",
				ErrFinalizedReorg,
				fmt.Sprintf("reorg ancestor %d is below finalized block %d", parent.Number, e.checkpoint.FinalizedBlock),
			)
		}
		rollbackDepth := e.checkpoint.LastBlockNumber - parent.Number
		if rollbackDepth > e.cfg.MaxReorgDepth {
			return res, WrapError(
				"REORG_DEPTH_EXCEEDED",
				ErrReorgDepthExceeded,
				fmt.Sprintf("rollback depth %d exceeds max_reorg_depth %d", rollbackDepth, e.cfg.MaxReorgDepth),
			)
		}
		action = "REORGED"
		reorgAncestor = parent
	}

	// Pre-decode and pre-normalize all logs in this block atomically so a strict decode error
	// never leaves partial state behind.
	newSwaps := make([]NormalizedSwap, 0)
	newLiq := make([]NormalizedLiquidityEvent, 0)
	blockSeenKeys := make(map[string]struct{}, len(block.Logs))
	nextSeq := e.checkpoint.NextIngestedSeq
	var warnings []string
	dupLogs := 0

	for _, log := range block.Logs {
		e.diag.LogsSeen++
		if log.Removed {
			continue
		}
		logKey := fmt.Sprintf("%s:%s:%d", log.BlockHash, log.TransactionHash, log.LogIndex)
		if _, dup := blockSeenKeys[logKey]; dup {
			dupLogs++
			continue
		}
		if _, dup := e.seenLogKeys[logKey]; dup {
			dupLogs++
			continue
		}

		pool, knownPool := e.pools[log.Address]
		if !knownPool {
			if e.cfg.StrictABI {
				e.diag.DecodeErrors++
				return res, WrapLogError("UNKNOWN_POOL", ErrUnknownPool, block.Number, log.TransactionHash, log.LogIndex, fmt.Sprintf("pool %s not registered", log.Address))
			}
			warnings = append(warnings, fmt.Sprintf("skipped unregistered pool %s at log %d", log.Address, log.LogIndex))
			continue
		}

		decoded, decErr := DecodeLog(log, pool)
		if decErr != nil {
			e.diag.DecodeErrors++
			if errors.Is(decErr, ErrABIMismatch) {
				e.diag.ABIMismatchErrors++
			}
			if e.cfg.StrictABI {
				return res, decErr
			}
			warnings = append(warnings, decErr.Error())
			continue
		}

		tok0 := e.tokens[pool.Token0Address]
		tok1 := e.tokens[pool.Token1Address]

		switch decoded.Kind {
		case "SWAP":
			sw, nErr := NormalizeSwap(decoded, block, log, pool, tok0, tok1, e.cfg.SchemaVersion, nextSeq)
			if nErr != nil {
				e.diag.DecodeErrors++
				if errors.Is(nErr, ErrUnsupportedDecimals) {
					e.diag.DecimalErrors++
				}
				if e.cfg.StrictABI {
					return res, nErr
				}
				warnings = append(warnings, nErr.Error())
				continue
			}
			nextSeq++
			newSwaps = append(newSwaps, sw)
		case "MINT", "BURN":
			liq, nErr := NormalizeLiquidity(decoded, block, log, pool, tok0, tok1, e.cfg.SchemaVersion, nextSeq)
			if nErr != nil {
				e.diag.DecodeErrors++
				if errors.Is(nErr, ErrUnsupportedDecimals) {
					e.diag.DecimalErrors++
				}
				if e.cfg.StrictABI {
					return res, nErr
				}
				warnings = append(warnings, nErr.Error())
				continue
			}
			nextSeq++
			newLiq = append(newLiq, liq)
		}
		blockSeenKeys[logKey] = struct{}{}
	}

	// Commit phase: execute reorg rollback if needed
	if action == "REORGED" && reorgAncestor != nil {
		reorgRec := e.rollbackToAncestor(reorgAncestor, block, nextSeq)
		nextSeq++
		res.Reorg = &reorgRec
	}

	// Commit new canonical block
	blkSeq := nextSeq
	nextSeq++
	blkRec := &BlockRecord{
		ChainID:        block.ChainID,
		Number:         block.Number,
		Hash:           block.Hash,
		ParentHash:     block.ParentHash,
		Timestamp:      block.Timestamp,
		IsCanonical:    true,
		FinalityStatus: FinalityProvisional,
		IngestedSeq:    blkSeq,
		LogCount:       len(block.Logs),
	}
	e.blocksByHash[block.Hash] = blkRec
	e.canonicalByNumber[block.Number] = blkRec

	for k := range blockSeenKeys {
		e.seenLogKeys[k] = struct{}{}
	}
	for i := range newSwaps {
		sw := newSwaps[i]
		e.swapsByID[sw.EventID] = &sw
	}
	for i := range newLiq {
		liq := newLiq[i]
		e.liquidityByID[liq.EventID] = &liq
	}

	// Update checkpoint
	if !e.checkpoint.HasHead {
		e.checkpoint.HasHead = true
		e.checkpoint.FirstBlockNumber = block.Number
	}
	e.checkpoint.LastBlockNumber = block.Number
	e.checkpoint.LastBlockHash = block.Hash
	e.checkpoint.NextIngestedSeq = nextSeq

	e.diag.BlocksProcessed++
	e.diag.DuplicateLogsSkipped += uint64(dupLogs)

	// Recompute finality across canonical chain and refresh diagnostics counts
	e.recomputeFinalityAndCounts()

	res.Action = action
	res.SwapsAdded = len(newSwaps)
	res.LiquidityAdded = len(newLiq)
	res.DuplicatesSkipped = dupLogs
	res.Warnings = warnings
	return res, nil
}

func (e *ChainEngine) rollbackToAncestor(ancestor *BlockRecord, triggerBlock RawBlock, seq uint64) ReorgRecord {
	oldHeadNum := e.checkpoint.LastBlockNumber
	oldHeadHash := e.checkpoint.LastBlockHash
	orphanedHashes := make([]string, 0)
	orphanedHashSet := make(map[string]struct{})

	for h := oldHeadNum; h > ancestor.Number; h-- {
		if blk, ok := e.canonicalByNumber[h]; ok {
			blk.IsCanonical = false
			blk.FinalityStatus = FinalityOrphaned
			orphanedHashes = append(orphanedHashes, blk.Hash)
			orphanedHashSet[blk.Hash] = struct{}{}
			delete(e.canonicalByNumber, h)
		}
	}

	rolledBackEvents := 0
	for _, sw := range e.swapsByID {
		if sw.Provenance.IsCanonical {
			if _, isOrphan := orphanedHashSet[sw.Provenance.BlockHash]; isOrphan {
				sw.Provenance.IsCanonical = false
				sw.Provenance.FinalityStatus = FinalityOrphaned
				rolledBackEvents++
			}
		}
	}
	for _, liq := range e.liquidityByID {
		if liq.Provenance.IsCanonical {
			if _, isOrphan := orphanedHashSet[liq.Provenance.BlockHash]; isOrphan {
				liq.Provenance.IsCanonical = false
				liq.Provenance.FinalityStatus = FinalityOrphaned
				rolledBackEvents++
			}
		}
	}

	rec := ReorgRecord{
		ReorgID:             fmt.Sprintf("reorg:%d:%d:%s->%s", e.cfg.ChainID, ancestor.Number, oldHeadHash[:10], triggerBlock.Hash[:10]),
		ChainID:             e.cfg.ChainID,
		CommonAncestorNum:   ancestor.Number,
		CommonAncestorHash:  ancestor.Hash,
		OldHeadNumber:       oldHeadNum,
		OldHeadHash:         oldHeadHash,
		NewHeadNumber:       triggerBlock.Number,
		NewHeadHash:         triggerBlock.Hash,
		RolledBackBlocks:    len(orphanedHashes),
		RolledBackEvents:    rolledBackEvents,
		OrphanedBlockHashes: orphanedHashes,
		RecordedSeq:         seq,
	}
	e.reorgs = append(e.reorgs, rec)
	e.diag.ReorgCount++
	return rec
}

func (e *ChainEngine) recomputeFinalityAndCounts() {
	head := e.checkpoint.LastBlockNumber
	var safeBlock uint64
	var finalizedBlock uint64
	if e.checkpoint.HasHead {
		if head >= e.cfg.SafeConfirmations {
			cand := head - e.cfg.SafeConfirmations
			if cand >= e.checkpoint.FirstBlockNumber {
				safeBlock = cand
			}
		}
		if head >= e.cfg.FinalizedConfirmations {
			cand := head - e.cfg.FinalizedConfirmations
			if cand >= e.checkpoint.FirstBlockNumber {
				finalizedBlock = cand
			}
		}
	}
	// Finalized block is monotonic once reached
	if finalizedBlock > e.checkpoint.FinalizedBlock {
		e.checkpoint.FinalizedBlock = finalizedBlock
	}
	e.checkpoint.SafeBlock = safeBlock

	var canonBlocks, orphanBlocks uint64
	for _, blk := range e.blocksByHash {
		if !blk.IsCanonical {
			blk.FinalityStatus = FinalityOrphaned
			orphanBlocks++
			continue
		}
		canonBlocks++
		blk.FinalityStatus = e.classifyFinality(blk.Number)
	}

	var canonSwaps, orphanSwaps uint64
	for _, sw := range e.swapsByID {
		if !sw.Provenance.IsCanonical {
			sw.Provenance.FinalityStatus = FinalityOrphaned
			orphanSwaps++
			continue
		}
		canonSwaps++
		sw.Provenance.FinalityStatus = e.classifyFinality(sw.Provenance.BlockNumber)
	}

	var canonLiq, orphanLiq uint64
	for _, liq := range e.liquidityByID {
		if !liq.Provenance.IsCanonical {
			liq.Provenance.FinalityStatus = FinalityOrphaned
			orphanLiq++
			continue
		}
		canonLiq++
		liq.Provenance.FinalityStatus = e.classifyFinality(liq.Provenance.BlockNumber)
	}

	e.diag.CanonicalBlocks = canonBlocks
	e.diag.OrphanedBlocks = orphanBlocks
	e.diag.CanonicalSwaps = canonSwaps
	e.diag.OrphanedSwaps = orphanSwaps
	e.diag.CanonicalLiquidity = canonLiq
	e.diag.OrphanedLiquidity = orphanLiq
}

func (e *ChainEngine) classifyFinality(blockNumber uint64) FinalityStatus {
	if e.checkpoint.FinalizedBlock > 0 && blockNumber <= e.checkpoint.FinalizedBlock {
		return FinalityFinalized
	}
	if e.checkpoint.SafeBlock > 0 && blockNumber <= e.checkpoint.SafeBlock {
		return FinalitySafe
	}
	return FinalityProvisional
}

// Checkpoint returns a copy of the current checkpoint.
func (e *ChainEngine) Checkpoint() Checkpoint {
	return e.checkpoint
}

// Diagnostics returns a copy of current diagnostic counters.
func (e *ChainEngine) Diagnostics() Diagnostics {
	return e.diag
}

// Reorgs returns a copy of the reorg audit log.
func (e *ChainEngine) Reorgs() []ReorgRecord {
	out := make([]ReorgRecord, len(e.reorgs))
	copy(out, e.reorgs)
	return out
}

// CanonicalBlocks returns all canonical blocks sorted by block number ascending.
func (e *ChainEngine) CanonicalBlocks() []BlockRecord {
	out := make([]BlockRecord, 0, len(e.canonicalByNumber))
	for _, b := range e.canonicalByNumber {
		out = append(out, *b)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Number < out[j].Number })
	return out
}

// AllBlocks returns canonical and orphaned blocks deterministically sorted.
func (e *ChainEngine) AllBlocks() []BlockRecord {
	out := make([]BlockRecord, 0, len(e.blocksByHash))
	for _, b := range e.blocksByHash {
		out = append(out, *b)
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].Number != out[j].Number {
			return out[i].Number < out[j].Number
		}
		return out[i].Hash < out[j].Hash
	})
	return out
}

// QuerySwaps returns deterministic, replayable historical swaps ordered by (block_number, tx_index, log_index, event_id).
func (e *ChainEngine) QuerySwaps(f QueryFilter) []NormalizedSwap {
	poolFilter := strings.ToLower(strings.TrimSpace(f.PoolAddress))
	tokenFilter := strings.ToUpper(strings.TrimSpace(f.TokenSymbol))
	out := make([]NormalizedSwap, 0)
	for _, sw := range e.swapsByID {
		if !f.IncludeOrphaned && !sw.Provenance.IsCanonical {
			continue
		}
		if f.ChainID != 0 && sw.Provenance.ChainID != f.ChainID {
			continue
		}
		if poolFilter != "" && sw.PoolAddress != poolFilter {
			continue
		}
		if tokenFilter != "" && strings.ToUpper(sw.TokenInSymbol) != tokenFilter && strings.ToUpper(sw.TokenOutSymbol) != tokenFilter {
			continue
		}
		if f.FromBlock != 0 && sw.Provenance.BlockNumber < f.FromBlock {
			continue
		}
		if f.ToBlock != 0 && sw.Provenance.BlockNumber > f.ToBlock {
			continue
		}
		if f.Finality != "" && sw.Provenance.FinalityStatus != f.Finality {
			continue
		}
		out = append(out, *sw)
	}
	sort.Slice(out, func(i, j int) bool {
		pi, pj := out[i].Provenance, out[j].Provenance
		if pi.BlockNumber != pj.BlockNumber {
			return pi.BlockNumber < pj.BlockNumber
		}
		if pi.TxIndex != pj.TxIndex {
			return pi.TxIndex < pj.TxIndex
		}
		if pi.LogIndex != pj.LogIndex {
			return pi.LogIndex < pj.LogIndex
		}
		return out[i].EventID < out[j].EventID
	})
	return paginateSlice(out, f.Offset, f.Limit)
}

// QueryLiquidity returns deterministic, replayable historical liquidity events.
func (e *ChainEngine) QueryLiquidity(f QueryFilter) []NormalizedLiquidityEvent {
	poolFilter := strings.ToLower(strings.TrimSpace(f.PoolAddress))
	tokenFilter := strings.ToUpper(strings.TrimSpace(f.TokenSymbol))
	out := make([]NormalizedLiquidityEvent, 0)
	for _, liq := range e.liquidityByID {
		if !f.IncludeOrphaned && !liq.Provenance.IsCanonical {
			continue
		}
		if f.ChainID != 0 && liq.Provenance.ChainID != f.ChainID {
			continue
		}
		if poolFilter != "" && liq.PoolAddress != poolFilter {
			continue
		}
		if tokenFilter != "" && strings.ToUpper(liq.Token0Symbol) != tokenFilter && strings.ToUpper(liq.Token1Symbol) != tokenFilter {
			continue
		}
		if f.FromBlock != 0 && liq.Provenance.BlockNumber < f.FromBlock {
			continue
		}
		if f.ToBlock != 0 && liq.Provenance.BlockNumber > f.ToBlock {
			continue
		}
		if f.Finality != "" && liq.Provenance.FinalityStatus != f.Finality {
			continue
		}
		out = append(out, *liq)
	}
	sort.Slice(out, func(i, j int) bool {
		pi, pj := out[i].Provenance, out[j].Provenance
		if pi.BlockNumber != pj.BlockNumber {
			return pi.BlockNumber < pj.BlockNumber
		}
		if pi.TxIndex != pj.TxIndex {
			return pi.TxIndex < pj.TxIndex
		}
		if pi.LogIndex != pj.LogIndex {
			return pi.LogIndex < pj.LogIndex
		}
		return out[i].EventID < out[j].EventID
	})
	return paginateSlice(out, f.Offset, f.Limit)
}

func paginateSlice[T any](items []T, offset, limit int) []T {
	if offset < 0 {
		offset = 0
	}
	if offset >= len(items) {
		return []T{}
	}
	items = items[offset:]
	if limit > 0 && limit < len(items) {
		items = items[:limit]
	}
	return items
}

// PoolAggregates computes exact integer base-unit aggregates over all currently canonical events.
func (e *ChainEngine) PoolAggregates() map[string]PoolAggregate {
	type acc struct {
		swapCount uint64
		mintCount uint64
		burnCount uint64
		vol0      *big.Int
		vol1      *big.Int
		netLiq0   *big.Int
		netLiq1   *big.Int
	}
	accs := make(map[string]*acc)
	getAcc := func(poolAddr string) *acc {
		a, ok := accs[poolAddr]
		if !ok {
			a = &acc{
				vol0:    big.NewInt(0),
				vol1:    big.NewInt(0),
				netLiq0: big.NewInt(0),
				netLiq1: big.NewInt(0),
			}
			accs[poolAddr] = a
		}
		return a
	}

	for _, sw := range e.swapsByID {
		if !sw.Provenance.IsCanonical {
			continue
		}
		pool, ok := e.pools[sw.PoolAddress]
		if !ok {
			continue
		}
		a := getAcc(sw.PoolAddress)
		a.swapCount++
		amtIn, _ := new(big.Int).SetString(sw.AmountInRaw, 10)
		amtOut, _ := new(big.Int).SetString(sw.AmountOutRaw, 10)
		if sw.TokenInAddress == pool.Token0Address {
			a.vol0.Add(a.vol0, amtIn)
			a.vol1.Add(a.vol1, amtOut)
		} else {
			a.vol1.Add(a.vol1, amtIn)
			a.vol0.Add(a.vol0, amtOut)
		}
	}

	for _, liq := range e.liquidityByID {
		if !liq.Provenance.IsCanonical {
			continue
		}
		a := getAcc(liq.PoolAddress)
		a0, _ := new(big.Int).SetString(liq.Amount0Raw, 10)
		a1, _ := new(big.Int).SetString(liq.Amount1Raw, 10)
		if liq.Action == LiquidityMint {
			a.mintCount++
			a.netLiq0.Add(a.netLiq0, a0)
			a.netLiq1.Add(a.netLiq1, a1)
		} else {
			a.burnCount++
			a.netLiq0.Sub(a.netLiq0, a0)
			a.netLiq1.Sub(a.netLiq1, a1)
		}
	}

	out := make(map[string]PoolAggregate, len(accs))
	for addr, a := range accs {
		out[addr] = PoolAggregate{
			PoolAddress:     addr,
			SwapCount:       a.swapCount,
			MintCount:       a.mintCount,
			BurnCount:       a.burnCount,
			Token0VolumeRaw: a.vol0.String(),
			Token1VolumeRaw: a.vol1.String(),
			Token0NetLiqRaw: a.netLiq0.String(),
			Token1NetLiqRaw: a.netLiq1.String(),
		}
	}
	return out
}

// ComputeFreshness computes lag, completeness, and throughput metrics.
func (e *ChainEngine) ComputeFreshness(sourceLatestBlock uint64, referenceNowUnix int64, elapsedMs int64) FreshnessMetrics {
	m := FreshnessMetrics{
		ChainID:              e.cfg.ChainID,
		CanonicalHeadNumber:  e.checkpoint.LastBlockNumber,
		CanonicalHeadHash:    e.checkpoint.LastBlockHash,
		SafeBlockNumber:      e.checkpoint.SafeBlock,
		FinalizedBlockNumber: e.checkpoint.FinalizedBlock,
		SourceLatestBlock:    sourceLatestBlock,
		IndexedCanonicalCount: uint64(len(e.canonicalByNumber)),
		ElapsedMilliseconds:  elapsedMs,
	}

	if e.checkpoint.HasHead {
		if sourceLatestBlock > e.checkpoint.LastBlockNumber {
			m.BlockLag = sourceLatestBlock - e.checkpoint.LastBlockNumber
		}
		if headBlk, ok := e.canonicalByNumber[e.checkpoint.LastBlockNumber]; ok && referenceNowUnix > 0 {
			m.TimeLagSeconds = referenceNowUnix - int64(headBlk.Timestamp)
		}
		m.ExpectedCanonicalSpan = e.checkpoint.LastBlockNumber - e.checkpoint.FirstBlockNumber + 1
		if m.ExpectedCanonicalSpan > 0 {
			m.CompletenessRatio = float64(m.IndexedCanonicalCount) / float64(m.ExpectedCanonicalSpan)
		}
	}

	if elapsedMs > 0 {
		secs := float64(elapsedMs) / 1000.0
		m.BlocksPerSecond = float64(e.diag.BlocksProcessed) / secs
		totalEvents := float64(e.diag.CanonicalSwaps + e.diag.OrphanedSwaps + e.diag.CanonicalLiquidity + e.diag.OrphanedLiquidity)
		m.EventsPerSecond = totalEvents / secs
	}
	return m
}

// Snapshot exports a deterministic, sorted snapshot of all engine state.
func (e *ChainEngine) Snapshot() EngineSnapshot {
	tokens := make([]TokenMetadata, 0, len(e.tokens))
	for _, t := range e.tokens {
		tokens = append(tokens, t)
	}
	sort.Slice(tokens, func(i, j int) bool { return tokens[i].Address < tokens[j].Address })

	pools := make([]PoolMetadata, 0, len(e.pools))
	for _, p := range e.pools {
		pools = append(pools, p)
	}
	sort.Slice(pools, func(i, j int) bool { return pools[i].Address < pools[j].Address })

	return EngineSnapshot{
		Config:          e.cfg,
		Checkpoint:      e.checkpoint,
		Tokens:          tokens,
		Pools:           pools,
		Blocks:          e.AllBlocks(),
		Swaps:           e.QuerySwaps(QueryFilter{IncludeOrphaned: true}),
		LiquidityEvents: e.QueryLiquidity(QueryFilter{IncludeOrphaned: true}),
		Reorgs:          e.Reorgs(),
		Diagnostics:     e.diag,
	}
}

// RestoreFromSnapshot reconstructs an identical ChainEngine from a persisted EngineSnapshot.
func RestoreFromSnapshot(snap EngineSnapshot) (*ChainEngine, error) {
	if snap.Config.ChainID == 0 {
		return nil, WrapError("CORRUPT_SNAPSHOT", ErrCheckpointCorrupt, "snapshot missing chain_id")
	}
	eng, err := NewChainEngine(snap.Config)
	if err != nil {
		return nil, WrapError("CORRUPT_SNAPSHOT", ErrCheckpointCorrupt, err.Error())
	}
	for _, t := range snap.Tokens {
		if err := eng.RegisterToken(t); err != nil {
			return nil, WrapError("CORRUPT_SNAPSHOT", ErrCheckpointCorrupt, err.Error())
		}
	}
	for _, p := range snap.Pools {
		if err := eng.RegisterPool(p); err != nil {
			return nil, WrapError("CORRUPT_SNAPSHOT", ErrCheckpointCorrupt, err.Error())
		}
	}
	for i := range snap.Blocks {
		b := snap.Blocks[i]
		eng.blocksByHash[b.Hash] = &b
		if b.IsCanonical {
			if _, exists := eng.canonicalByNumber[b.Number]; exists {
				return nil, WrapError("CORRUPT_SNAPSHOT", ErrCheckpointCorrupt, fmt.Sprintf("duplicate canonical block at height %d", b.Number))
			}
			eng.canonicalByNumber[b.Number] = &b
		}
	}
	for i := range snap.Swaps {
		sw := snap.Swaps[i]
		eng.swapsByID[sw.EventID] = &sw
		key := fmt.Sprintf("%s:%s:%d", sw.Provenance.BlockHash, sw.Provenance.TxHash, sw.Provenance.LogIndex)
		eng.seenLogKeys[key] = struct{}{}
	}
	for i := range snap.LiquidityEvents {
		liq := snap.LiquidityEvents[i]
		eng.liquidityByID[liq.EventID] = &liq
		key := fmt.Sprintf("%s:%s:%d", liq.Provenance.BlockHash, liq.Provenance.TxHash, liq.Provenance.LogIndex)
		eng.seenLogKeys[key] = struct{}{}
	}
	eng.reorgs = append([]ReorgRecord(nil), snap.Reorgs...)
	eng.checkpoint = snap.Checkpoint
	eng.diag = snap.Diagnostics

	// Verify checkpoint consistency against restored canonical blocks
	if eng.checkpoint.HasHead {
		head, ok := eng.canonicalByNumber[eng.checkpoint.LastBlockNumber]
		if !ok || head.Hash != eng.checkpoint.LastBlockHash {
			return nil, WrapError("CORRUPT_SNAPSHOT", ErrCheckpointCorrupt, "checkpoint head does not match restored canonical block")
		}
	}
	eng.recomputeFinalityAndCounts()
	return eng, nil
}
