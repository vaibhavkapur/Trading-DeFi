package tests

import (
	"context"
	"encoding/json"
	"errors"
	"math/big"
	"os"
	"path/filepath"
	"testing"

	"on-chain-market-data-platform/src/adapters"
	"on-chain-market-data-platform/src/domain"
)

func fixturePath(name string) string {
	return filepath.Join("..", "data", "fixtures", name)
}

func TestKeccak256TopicSignatures(t *testing.T) {
	cases := []struct {
		name string
		got  string
		want string
	}{
		{"V2Swap", domain.TopicV2Swap, "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"},
		{"V2Mint", domain.TopicV2Mint, "0x4c209b5fc8ad50758f13e2e1088ba56a560dff690a1c6fef26394f4c03821c4f"},
		{"V2Burn", domain.TopicV2Burn, "0xdccd412f0b1252819cb1fd330b93224ca42612892bb3f4f789976e6d81936496"},
		{"V3Swap", domain.TopicV3Swap, "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"},
		{"V3Mint", domain.TopicV3Mint, "0x7a53080ba414158be7ec69b987b5fb7d07dee101fe85488f0853ae16239d0bde"},
		{"V3Burn", domain.TopicV3Burn, "0x0c396cd989a39f4459b5fa1aed6a9a8dcdbc45908acfd67e028cd568da98982c"},
	}
	for _, tc := range cases {
		if tc.got != tc.want {
			t.Errorf("%s topic mismatch: got %s want %s", tc.name, tc.got, tc.want)
		}
	}
}

func TestFormatUnitsExactPrecision(t *testing.T) {
	hi24, _ := new(big.Int).SetString("1000000000000000000000001", 10)
	cases := []struct {
		amt      *big.Int
		decimals uint8
		want     string
	}{
		{big.NewInt(42), 0, "42"},
		{big.NewInt(995123456), 6, "995.123456"},
		{big.NewInt(5), 6, "0.000005"},
		{big.NewInt(-25000000), 8, "-0.25000000"},
		{hi24, 24, "1.000000000000000000000001"},
	}
	for _, tc := range cases {
		got, err := domain.FormatUnits(tc.amt, tc.decimals)
		if err != nil {
			t.Fatalf("FormatUnits(%s, %d) unexpected error: %v", tc.amt, tc.decimals, err)
		}
		if got != tc.want {
			t.Errorf("FormatUnits(%s, %d) = %q, want %q", tc.amt, tc.decimals, got, tc.want)
		}
	}
	if _, err := domain.FormatUnits(big.NewInt(1), 37); !errors.Is(err, domain.ErrUnsupportedDecimals) {
		t.Fatalf("expected ErrUnsupportedDecimals for 37 decimals, got %v", err)
	}
}

func TestReferenceChainMatchesExpectedOracle(t *testing.T) {
	src, err := adapters.LoadFixtureSource(fixturePath("reference_chain.json"))
	if err != nil {
		t.Fatalf("load fixture: %v", err)
	}
	eng, err := domain.NewChainEngine(domain.EngineConfig{
		ChainID:                1,
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 4,
		MaxReorgDepth:          12,
		StrictABI:              true,
	})
	if err != nil {
		t.Fatalf("new engine: %v", err)
	}
	tokens, pools := src.Metadata()
	for _, tok := range tokens {
		if err := eng.RegisterToken(tok); err != nil {
			t.Fatalf("register token: %v", err)
		}
	}
	for _, p := range pools {
		if err := eng.RegisterPool(p); err != nil {
			t.Fatalf("register pool: %v", err)
		}
	}
	blocks, err := src.FetchBlocks(context.Background())
	if err != nil {
		t.Fatalf("fetch blocks: %v", err)
	}
	for _, b := range blocks {
		if _, err := eng.ApplyBlock(b); err != nil {
			t.Fatalf("apply block %d: %v", b.Number, err)
		}
	}

	rawExp, err := os.ReadFile(fixturePath("expected_reference.json"))
	if err != nil {
		t.Fatalf("read expected_reference.json: %v", err)
	}
	var exp struct {
		CanonicalHeadNumber uint64 `json:"canonical_head_number"`
		CanonicalHeadHash   string `json:"canonical_head_hash"`
		SafeBlock           uint64 `json:"safe_block"`
		FinalizedBlock      uint64 `json:"finalized_block"`
		CanonicalBlocks     uint64 `json:"canonical_blocks"`
		OrphanedBlocks      uint64 `json:"orphaned_blocks"`
		CanonicalSwaps      []struct {
			EventID          string `json:"event_id"`
			AmountInRaw      string `json:"amount_in_raw"`
			AmountInDecimal  string `json:"amount_in_decimal"`
			AmountOutRaw     string `json:"amount_out_raw"`
			AmountOutDecimal string `json:"amount_out_decimal"`
			FinalityStatus   string `json:"finality_status"`
		} `json:"canonical_swaps"`
		CanonicalLiq []struct {
			EventID        string `json:"event_id"`
			Action         string `json:"action"`
			Amount0Raw     string `json:"amount0_raw"`
			Amount0Decimal string `json:"amount0_decimal"`
			Amount1Raw     string `json:"amount1_raw"`
			Amount1Decimal string `json:"amount1_decimal"`
			FinalityStatus string `json:"finality_status"`
		} `json:"canonical_liquidity_events"`
		PoolAggregates map[string]struct {
			SwapCount uint64 `json:"swap_count"`
			MintCount uint64 `json:"mint_count"`
			BurnCount uint64 `json:"burn_count"`
			Vol0      string `json:"token0_volume_raw"`
			Vol1      string `json:"token1_volume_raw"`
			NetLiq0   string `json:"token0_net_liquidity_raw"`
			NetLiq1   string `json:"token1_net_liquidity_raw"`
		} `json:"pool_aggregates"`
	}
	if err := json.Unmarshal(rawExp, &exp); err != nil {
		t.Fatalf("unmarshal expected: %v", err)
	}

	cp := eng.Checkpoint()
	if cp.LastBlockNumber != exp.CanonicalHeadNumber || cp.LastBlockHash != exp.CanonicalHeadHash {
		t.Fatalf("head mismatch: got #%d %s, want #%d %s", cp.LastBlockNumber, cp.LastBlockHash, exp.CanonicalHeadNumber, exp.CanonicalHeadHash)
	}
	if cp.SafeBlock != exp.SafeBlock || cp.FinalizedBlock != exp.FinalizedBlock {
		t.Fatalf("finality cursors mismatch: safe=%d finalized=%d, want safe=%d finalized=%d", cp.SafeBlock, cp.FinalizedBlock, exp.SafeBlock, exp.FinalizedBlock)
	}

	swaps := eng.QuerySwaps(domain.QueryFilter{})
	if len(swaps) != len(exp.CanonicalSwaps) {
		t.Fatalf("swap count=%d want=%d", len(swaps), len(exp.CanonicalSwaps))
	}
	for i, want := range exp.CanonicalSwaps {
		got := swaps[i]
		if got.EventID != want.EventID || got.AmountInRaw != want.AmountInRaw || got.AmountInDecimal != want.AmountInDecimal ||
			got.AmountOutRaw != want.AmountOutRaw || got.AmountOutDecimal != want.AmountOutDecimal || string(got.Provenance.FinalityStatus) != want.FinalityStatus {
			t.Errorf("swap[%d] mismatch:\n got=%+v\nwant=%+v", i, got, want)
		}
	}

	liqs := eng.QueryLiquidity(domain.QueryFilter{})
	if len(liqs) != len(exp.CanonicalLiq) {
		t.Fatalf("liquidity count=%d want=%d", len(liqs), len(exp.CanonicalLiq))
	}
	for i, want := range exp.CanonicalLiq {
		got := liqs[i]
		if got.EventID != want.EventID || string(got.Action) != want.Action || got.Amount0Raw != want.Amount0Raw ||
			got.Amount0Decimal != want.Amount0Decimal || got.Amount1Raw != want.Amount1Raw || got.Amount1Decimal != want.Amount1Decimal ||
			string(got.Provenance.FinalityStatus) != want.FinalityStatus {
			t.Errorf("liq[%d] mismatch:\n got=%+v\nwant=%+v", i, got, want)
		}
	}

	aggs := eng.PoolAggregates()
	for poolAddr, want := range exp.PoolAggregates {
		got, ok := aggs[poolAddr]
		if !ok {
			t.Fatalf("missing pool aggregate %s", poolAddr)
		}
		if got.SwapCount != want.SwapCount || got.MintCount != want.MintCount || got.BurnCount != want.BurnCount ||
			got.Token0VolumeRaw != want.Vol0 || got.Token1VolumeRaw != want.Vol1 ||
			got.Token0NetLiqRaw != want.NetLiq0 || got.Token1NetLiqRaw != want.NetLiq1 {
			t.Errorf("pool %s aggregate mismatch:\n got=%+v\nwant=%+v", poolAddr, got, want)
		}
	}
}

func TestDuplicateLogsAndMissingBlocks(t *testing.T) {
	src, err := adapters.LoadFixtureSource(fixturePath("reference_chain.json"))
	if err != nil {
		t.Fatalf("load fixture: %v", err)
	}
	eng, _ := domain.NewChainEngine(domain.EngineConfig{
		ChainID:                1,
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 4,
		MaxReorgDepth:          12,
		StrictABI:              true,
	})
	tokens, pools := src.Metadata()
	for _, tok := range tokens {
		_ = eng.RegisterToken(tok)
	}
	for _, p := range pools {
		_ = eng.RegisterPool(p)
	}
	blocks, _ := src.FetchBlocks(context.Background())

	// Inject duplicate log inside block 0
	b0 := blocks[0]
	b0.Logs = append(b0.Logs, b0.Logs[1])
	res0, err := eng.ApplyBlock(b0)
	if err != nil {
		t.Fatalf("apply b0: %v", err)
	}
	if res0.DuplicatesSkipped != 1 {
		t.Fatalf("expected 1 duplicate log skipped, got %d", res0.DuplicatesSkipped)
	}
	if len(eng.QuerySwaps(domain.QueryFilter{})) != 1 {
		t.Fatalf("expected exactly 1 canonical swap, got %d", len(eng.QuerySwaps(domain.QueryFilter{})))
	}

	// Re-apply identical block 0 (idempotent)
	dupRes, err := eng.ApplyBlock(blocks[0])
	if err != nil {
		t.Fatalf("reapply b0: %v", err)
	}
	if dupRes.Action != "DUPLICATE" {
		t.Fatalf("expected DUPLICATE action, got %s", dupRes.Action)
	}
	if eng.Diagnostics().DuplicateBlocksSkipped != 1 {
		t.Fatalf("expected DuplicateBlocksSkipped=1, got %d", eng.Diagnostics().DuplicateBlocksSkipped)
	}

	// Missing block gap: skip block 101 and submit block 102
	_, err = eng.ApplyBlock(blocks[2])
	if !errors.Is(err, domain.ErrMissingBlock) {
		t.Fatalf("expected ErrMissingBlock for gap 100->102, got %v", err)
	}
	if eng.Diagnostics().MissingBlockGaps != 1 {
		t.Fatalf("expected MissingBlockGaps=1, got %d", eng.Diagnostics().MissingBlockGaps)
	}
	// Ensure head remained cleanly at block 100 and recovers once 101 arrives
	if eng.Checkpoint().LastBlockNumber != 100 {
		t.Fatalf("head corrupted after gap: got %d want 100", eng.Checkpoint().LastBlockNumber)
	}
	if _, err := eng.ApplyBlock(blocks[1]); err != nil {
		t.Fatalf("apply missing block 101 failed: %v", err)
	}
	if _, err := eng.ApplyBlock(blocks[2]); err != nil {
		t.Fatalf("apply block 102 after recovery failed: %v", err)
	}
}

func TestChainReorganizationExactRollbackAndGuards(t *testing.T) {
	src, err := adapters.LoadFixtureSource(fixturePath("reorg_scenario.json"))
	if err != nil {
		t.Fatalf("load reorg fixture: %v", err)
	}
	eng, _ := domain.NewChainEngine(domain.EngineConfig{
		ChainID:                1,
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 5,
		MaxReorgDepth:          6,
		StrictABI:              true,
	})
	tokens, pools := src.Metadata()
	for _, tok := range tokens {
		_ = eng.RegisterToken(tok)
	}
	for _, p := range pools {
		_ = eng.RegisterPool(p)
	}
	blocks, _ := src.FetchBlocks(context.Background())

	for _, b := range blocks {
		if _, err := eng.ApplyBlock(b); err != nil {
			t.Fatalf("apply block %d (%s): %v", b.Number, b.Hash, err)
		}
	}

	diag := eng.Diagnostics()
	if diag.ReorgCount != 1 {
		t.Fatalf("expected ReorgCount=1, got %d", diag.ReorgCount)
	}
	if diag.CanonicalBlocks != 4 || diag.OrphanedBlocks != 2 {
		t.Fatalf("block counts mismatch: canonical=%d orphaned=%d", diag.CanonicalBlocks, diag.OrphanedBlocks)
	}
	if diag.CanonicalSwaps != 3 || diag.OrphanedSwaps != 2 {
		t.Fatalf("swap counts mismatch: canonical=%d orphaned=%d", diag.CanonicalSwaps, diag.OrphanedSwaps)
	}
	if diag.DuplicateLogsSkipped != 1 {
		t.Fatalf("expected DuplicateLogsSkipped=1, got %d", diag.DuplicateLogsSkipped)
	}

	// Verify exact aggregate rollback: orphaned swaps (9000 + 8000 USDC) MUST NOT remain in aggregates!
	// Remaining canonical swaps: 200 (1000 USDC / 0.5 WETH) + 201B (2500 USDC / 1.25 WETH) + 203B (500 USDC / 0.25 WETH) = 4000 USDC / 2.0 WETH
	aggs := eng.PoolAggregates()
	v2Pool := "0xb4e16d0168e52d35cacd2c6185b44281ec28c9dc"
	got := aggs[v2Pool]
	if got.Token0VolumeRaw != "4000000000" || got.Token1VolumeRaw != "2000000000000000000" {
		t.Fatalf("reorg aggregate rollback mismatch: got token0=%s token1=%s", got.Token0VolumeRaw, got.Token1VolumeRaw)
	}

	// Verify no duplicate canonical event IDs exist
	swaps := eng.QuerySwaps(domain.QueryFilter{})
	seen := make(map[string]bool)
	for _, s := range swaps {
		if !s.Provenance.IsCanonical {
			t.Fatalf("non-canonical swap returned in default query: %s", s.EventID)
		}
		if seen[s.EventID] {
			t.Fatalf("duplicate canonical swap ID: %s", s.EventID)
		}
		seen[s.EventID] = true
	}

	// Guard test: reorg exceeding MaxReorgDepth is rejected explicitly
	shallowEng, _ := domain.NewChainEngine(domain.EngineConfig{
		ChainID:                1,
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 10,
		MaxReorgDepth:          1, // only 1-block reorg allowed; 202A->200A is depth 2!
		StrictABI:              true,
	})
	for _, tok := range tokens {
		_ = shallowEng.RegisterToken(tok)
	}
	for _, p := range pools {
		_ = shallowEng.RegisterPool(p)
	}
	for i := 0; i < 3; i++ {
		if _, err := shallowEng.ApplyBlock(blocks[i]); err != nil {
			t.Fatalf("shallow apply %d: %v", i, err)
		}
	}
	if _, err := shallowEng.ApplyBlock(blocks[3]); !errors.Is(err, domain.ErrReorgDepthExceeded) {
		t.Fatalf("expected ErrReorgDepthExceeded, got %v", err)
	}

	// Guard test: reorg past finalized block is rejected explicitly
	finEng, _ := domain.NewChainEngine(domain.EngineConfig{
		ChainID:                1,
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      1,
		FinalizedConfirmations: 1, // at head 202A, block 201A is finalized!
		MaxReorgDepth:          10,
		StrictABI:              true,
	})
	for _, tok := range tokens {
		_ = finEng.RegisterToken(tok)
	}
	for _, p := range pools {
		_ = finEng.RegisterPool(p)
	}
	for i := 0; i < 3; i++ {
		_, _ = finEng.ApplyBlock(blocks[i])
	}
	if _, err := finEng.ApplyBlock(blocks[3]); !errors.Is(err, domain.ErrFinalizedReorg) {
		t.Fatalf("expected ErrFinalizedReorg, got %v", err)
	}
}

func TestInvalidInputsContract(t *testing.T) {
	raw, err := os.ReadFile(fixturePath("invalid_inputs.json"))
	if err != nil {
		t.Fatalf("read invalid_inputs.json: %v", err)
	}
	var doc struct {
		Cases []struct {
			Name          string          `json:"name"`
			Type          string          `json:"type"`
			Payload       json.RawMessage `json:"payload"`
			ExpectedError string          `json:"expected_error"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("unmarshal invalid_inputs.json: %v", err)
	}

	eng, _ := domain.NewChainEngine(domain.EngineConfig{ChainID: 1, SchemaVersion: "1.0.0", StrictABI: true})
	v2Pool := domain.PoolMetadata{
		ChainID:       1,
		Address:       "0xb4e16d0168e52d35cacd2c6185b44281ec28c9dc",
		Protocol:      "uniswap_v2",
		ABIVersion:    domain.ABIVersionUniswapV2,
		Token0Address: "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
		Token1Address: "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",
	}

	for _, tc := range doc.Cases {
		switch tc.Type {
		case "token":
			var tok domain.TokenMetadata
			_ = json.Unmarshal(tc.Payload, &tok)
			if err := eng.RegisterToken(tok); err == nil {
				t.Errorf("case %s: expected error %q, got nil", tc.Name, tc.ExpectedError)
			}
		case "block":
			var blk domain.RawBlock
			_ = json.Unmarshal(tc.Payload, &blk)
			if _, err := eng.ApplyBlock(blk); err == nil {
				t.Errorf("case %s: expected error %q, got nil", tc.Name, tc.ExpectedError)
			}
		case "log":
			var lg domain.RawLog
			_ = json.Unmarshal(tc.Payload, &lg)
			if _, err := domain.DecodeLog(lg, v2Pool); err == nil {
				t.Errorf("case %s: expected error %q, got nil", tc.Name, tc.ExpectedError)
			}
		}
	}
}
