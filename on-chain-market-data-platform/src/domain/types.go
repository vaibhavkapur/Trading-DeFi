package domain

import "math/big"

const (
	MaxSupportedDecimals = 36
	CurrentSchemaVersion = "1.0.0"
)

type FinalityStatus string

const (
	FinalityProvisional FinalityStatus = "PROVISIONAL"
	FinalitySafe        FinalityStatus = "SAFE"
	FinalityFinalized   FinalityStatus = "FINALIZED"
	FinalityOrphaned    FinalityStatus = "ORPHANED"
)

type LiquidityAction string

const (
	LiquidityMint LiquidityAction = "MINT"
	LiquidityBurn LiquidityAction = "BURN"
)

// TokenMetadata describes an ERC-20 token with explicit decimals and version provenance.
type TokenMetadata struct {
	ChainID         uint64 `json:"chain_id"`
	Address         string `json:"address"`
	Symbol          string `json:"symbol"`
	Name            string `json:"name"`
	Decimals        uint8  `json:"decimals"`
	MetadataVersion string `json:"metadata_version"`
}

// PoolMetadata binds a contract address to its protocol, ABI version, and ordered tokens.
type PoolMetadata struct {
	ChainID       uint64 `json:"chain_id"`
	Address       string `json:"address"`
	Protocol      string `json:"protocol"`    // e.g. "uniswap_v2", "uniswap_v3"
	ABIVersion    string `json:"abi_version"` // e.g. "uniswap-v2-pair@1.0.0", "uniswap-v3-pool@1.0.0"
	Token0Address string `json:"token0_address"`
	Token1Address string `json:"token1_address"`
	FeeTierBps    uint32 `json:"fee_tier_bps"`
}

// RawLog models an Ethereum transaction receipt log with explicit ABI version hint (optional).
type RawLog struct {
	ChainID          uint64   `json:"chain_id"`
	BlockNumber      uint64   `json:"block_number"`
	BlockHash        string   `json:"block_hash"`
	TransactionHash  string   `json:"transaction_hash"`
	TransactionIndex uint32   `json:"transaction_index"`
	LogIndex         uint32   `json:"log_index"`
	Address          string   `json:"address"`
	Topics           []string `json:"topics"`
	Data             string   `json:"data"`
	Removed          bool     `json:"removed,omitempty"`
	ABIVersion       string   `json:"abi_version,omitempty"` // optional override/assertion for mismatch checks
}

// RawBlock models a block header plus its ordered receipt logs.
type RawBlock struct {
	ChainID    uint64   `json:"chain_id"`
	Number     uint64   `json:"number"`
	Hash       string   `json:"hash"`
	ParentHash string   `json:"parent_hash"`
	Timestamp  uint64   `json:"timestamp"`
	SourceID   string   `json:"source_id,omitempty"`
	Logs       []RawLog `json:"logs"`
}

// BlockRecord tracks canonical and orphaned block metadata.
type BlockRecord struct {
	ChainID        uint64         `json:"chain_id"`
	Number         uint64         `json:"number"`
	Hash           string         `json:"hash"`
	ParentHash     string         `json:"parent_hash"`
	Timestamp      uint64         `json:"timestamp"`
	IsCanonical    bool           `json:"is_canonical"`
	FinalityStatus FinalityStatus `json:"finality_status"`
	IngestedSeq    uint64         `json:"ingested_seq"`
	LogCount       int            `json:"log_count"`
}

// Provenance carries complete lineage metadata for every normalized market event.
type Provenance struct {
	ChainID        uint64         `json:"chain_id"`
	BlockNumber    uint64         `json:"block_number"`
	BlockHash      string         `json:"block_hash"`
	BlockTimestamp uint64         `json:"block_timestamp"`
	TxHash         string         `json:"tx_hash"`
	TxIndex        uint32         `json:"tx_index"`
	LogIndex       uint32         `json:"log_index"`
	Contract       string         `json:"contract_address"`
	Protocol       string         `json:"protocol"`
	ABIVersion     string         `json:"abi_version"`
	FinalityStatus FinalityStatus `json:"finality_status"`
	IsCanonical    bool           `json:"is_canonical"`
	SourceID       string         `json:"source_id"`
	SchemaVersion  string         `json:"schema_version"`
	IngestedSeq    uint64         `json:"ingested_seq"`
}

// NormalizedSwap represents a normalized DEX swap with exact integer base units and exact fixed-point decimal strings.
type NormalizedSwap struct {
	EventID          string     `json:"event_id"`
	PoolAddress      string     `json:"pool_address"`
	Sender           string     `json:"sender"`
	Recipient        string     `json:"recipient"`
	TokenInAddress   string     `json:"token_in_address"`
	TokenInSymbol    string     `json:"token_in_symbol"`
	TokenInDecimals  uint8      `json:"token_in_decimals"`
	AmountInRaw      string     `json:"amount_in_raw"`
	AmountInDecimal  string     `json:"amount_in_decimal"`
	TokenOutAddress  string     `json:"token_out_address"`
	TokenOutSymbol   string     `json:"token_out_symbol"`
	TokenOutDecimals uint8      `json:"token_out_decimals"`
	AmountOutRaw     string     `json:"amount_out_raw"`
	AmountOutDecimal string     `json:"amount_out_decimal"`
	SqrtPriceX96     string     `json:"sqrt_price_x96,omitempty"`
	LiquidityAfter   string     `json:"liquidity_after,omitempty"`
	Tick             *int32     `json:"tick,omitempty"`
	Provenance       Provenance `json:"provenance"`
}

// NormalizedLiquidityEvent represents a normalized DEX Mint (add) or Burn (remove) liquidity event.
type NormalizedLiquidityEvent struct {
	EventID        string          `json:"event_id"`
	PoolAddress    string          `json:"pool_address"`
	Action         LiquidityAction `json:"action"`
	Owner          string          `json:"owner"`
	TickLower      *int32          `json:"tick_lower,omitempty"`
	TickUpper      *int32          `json:"tick_upper,omitempty"`
	LiquidityDelta string          `json:"liquidity_delta,omitempty"`
	Token0Address  string          `json:"token0_address"`
	Token0Symbol   string          `json:"token0_symbol"`
	Token0Decimals uint8           `json:"token0_decimals"`
	Amount0Raw     string          `json:"amount0_raw"`
	Amount0Decimal string          `json:"amount0_decimal"`
	Token1Address  string          `json:"token1_address"`
	Token1Symbol   string          `json:"token1_symbol"`
	Token1Decimals uint8           `json:"token1_decimals"`
	Amount1Raw     string          `json:"amount1_raw"`
	Amount1Decimal string          `json:"amount1_decimal"`
	Provenance     Provenance      `json:"provenance"`
}

// ReorgRecord records an audited chain reorganization event.
type ReorgRecord struct {
	ReorgID            string   `json:"reorg_id"`
	ChainID            uint64   `json:"chain_id"`
	CommonAncestorNum  uint64   `json:"common_ancestor_number"`
	CommonAncestorHash string   `json:"common_ancestor_hash"`
	OldHeadNumber      uint64   `json:"old_head_number"`
	OldHeadHash        string   `json:"old_head_hash"`
	NewHeadNumber      uint64   `json:"new_head_number"`
	NewHeadHash        string   `json:"new_head_hash"`
	RolledBackBlocks   int      `json:"rolled_back_blocks"`
	RolledBackEvents   int      `json:"rolled_back_events"`
	OrphanedBlockHashes []string `json:"orphaned_block_hashes"`
	RecordedSeq        uint64   `json:"recorded_seq"`
}

// PoolAggregate tracks canonical volume and liquidity sums in exact base units (recomputed cleanly on reorg).
type PoolAggregate struct {
	PoolAddress       string `json:"pool_address"`
	SwapCount         uint64 `json:"swap_count"`
	MintCount         uint64 `json:"mint_count"`
	BurnCount         uint64 `json:"burn_count"`
	Token0VolumeRaw   string `json:"token0_volume_raw"`
	Token1VolumeRaw   string `json:"token1_volume_raw"`
	Token0NetLiqRaw   string `json:"token0_net_liquidity_raw"`
	Token1NetLiqRaw   string `json:"token1_net_liquidity_raw"`
}

// Checkpoint represents the persisted ingestion cursor.
type Checkpoint struct {
	ChainID          uint64 `json:"chain_id"`
	HasHead          bool   `json:"has_head"`
	FirstBlockNumber uint64 `json:"first_block_number"`
	LastBlockNumber  uint64 `json:"last_block_number"`
	LastBlockHash    string `json:"last_block_hash"`
	SafeBlock        uint64 `json:"safe_block"`
	FinalizedBlock   uint64 `json:"finalized_block"`
	NextIngestedSeq  uint64 `json:"next_ingested_seq"`
	SchemaVersion    string `json:"schema_version"`
}

// Diagnostics holds structured operational counters for observability and acceptance checks.
type Diagnostics struct {
	BlocksProcessed      uint64 `json:"blocks_processed"`
	CanonicalBlocks      uint64 `json:"canonical_blocks"`
	OrphanedBlocks       uint64 `json:"orphaned_blocks"`
	LogsSeen             uint64 `json:"logs_seen"`
	DuplicateLogsSkipped uint64 `json:"duplicate_logs_skipped"`
	DuplicateBlocksSkipped uint64 `json:"duplicate_blocks_skipped"`
	CanonicalSwaps       uint64 `json:"canonical_swaps"`
	OrphanedSwaps        uint64 `json:"orphaned_swaps"`
	CanonicalLiquidity   uint64 `json:"canonical_liquidity_events"`
	OrphanedLiquidity    uint64 `json:"orphaned_liquidity_events"`
	ReorgCount           uint64 `json:"reorg_count"`
	MissingBlockGaps     uint64 `json:"missing_block_gaps"`
	DecodeErrors         uint64 `json:"decode_errors"`
	ABIMismatchErrors    uint64 `json:"abi_mismatch_errors"`
	DecimalErrors        uint64 `json:"decimal_errors"`
}

// FreshnessMetrics reports lag, throughput, and completeness.
type FreshnessMetrics struct {
	ChainID               uint64  `json:"chain_id"`
	CanonicalHeadNumber   uint64  `json:"canonical_head_number"`
	CanonicalHeadHash     string  `json:"canonical_head_hash"`
	SafeBlockNumber       uint64  `json:"safe_block_number"`
	FinalizedBlockNumber  uint64  `json:"finalized_block_number"`
	SourceLatestBlock     uint64  `json:"source_latest_block"`
	BlockLag              uint64  `json:"block_lag"`
	TimeLagSeconds        int64   `json:"time_lag_seconds"`
	ExpectedCanonicalSpan uint64  `json:"expected_canonical_span"`
	IndexedCanonicalCount uint64  `json:"indexed_canonical_count"`
	CompletenessRatio     float64 `json:"completeness_ratio"`
	BlocksPerSecond       float64 `json:"blocks_per_second"`
	EventsPerSecond       float64 `json:"events_per_second"`
	ElapsedMilliseconds   int64   `json:"elapsed_milliseconds"`
}

// EngineConfig controls finality, reorg limits, and strictness for the pure domain engine.
type EngineConfig struct {
	ChainID                uint64 `json:"chain_id"`
	SchemaVersion          string `json:"schema_version"`
	SafeConfirmations      uint64 `json:"safe_confirmations"`
	FinalizedConfirmations uint64 `json:"finalized_confirmations"`
	MaxReorgDepth          uint64 `json:"max_reorg_depth"`
	StrictABI              bool   `json:"strict_abi"`
}

// DecodedEvent is the intermediate representation produced by ABI decoding before normalization.
type DecodedEvent struct {
	Kind           string // "SWAP", "MINT", "BURN"
	Protocol       string
	ABIVersion     string
	Sender         string
	Recipient      string
	Owner          string
	Amount0In      *big.Int
	Amount1In      *big.Int
	Amount0Out     *big.Int
	Amount1Out     *big.Int
	Amount0Signed  *big.Int // V3 signed
	Amount1Signed  *big.Int // V3 signed
	Amount0        *big.Int // Mint/Burn
	Amount1        *big.Int // Mint/Burn
	SqrtPriceX96   *big.Int
	LiquidityAfter *big.Int
	LiquidityDelta *big.Int
	Tick           *int32
	TickLower      *int32
	TickUpper      *int32
}

// BlockIngestResult summarizes the outcome of processing one block.
type BlockIngestResult struct {
	BlockNumber   uint64        `json:"block_number"`
	BlockHash     string        `json:"block_hash"`
	Action        string        `json:"action"` // "EXTENDED", "DUPLICATE", "REORGED", "INITIALIZED"
	SwapsAdded    int           `json:"swaps_added"`
	LiquidityAdded int          `json:"liquidity_added"`
	DuplicatesSkipped int       `json:"duplicates_skipped"`
	Reorg         *ReorgRecord  `json:"reorg,omitempty"`
	Warnings      []string      `json:"warnings,omitempty"`
}
