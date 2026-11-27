package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math/big"
	"math/rand"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"time"

	"on-chain-market-data-platform/src/adapters"
	"on-chain-market-data-platform/src/api"
	"on-chain-market-data-platform/src/domain"
	"on-chain-market-data-platform/src/service"
)

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(2)
	}
	cmd := os.Args[1]
	var err error
	switch cmd {
	case "ingest":
		err = runIngest(os.Args[2:])
	case "query":
		err = runQuery(os.Args[2:])
	case "serve":
		err = runServe(os.Args[2:])
	case "demo":
		err = runDemo(os.Args[2:])
	case "benchmark":
		err = runBenchmark(os.Args[2:])
	default:
		usage()
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "error: %v\n", err)
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, "Usage: indexer <ingest|query|serve|demo|benchmark> [flags]")
}

func runIngest(args []string) error {
	fs := flag.NewFlagSet("ingest", flag.ContinueOnError)
	cfgPath := fs.String("config", "config/default.json", "path to JSON config file")
	outPath := fs.String("out", "", "optional path to write run report JSON")
	fresh := fs.Bool("fresh", false, "remove existing checkpoint before ingesting")
	if err := fs.Parse(args); err != nil {
		return err
	}

	cfg, err := service.LoadConfig(*cfgPath)
	if err != nil {
		return err
	}
	if *fresh && cfg.StatePath != "" {
		_ = os.Remove(cfg.StatePath)
	}
	src, err := adapters.LoadFixtureSource(cfg.FixturePath)
	if err != nil {
		return err
	}
	store := adapters.NewFileCheckpointStore(cfg.StatePath)
	idx, err := service.NewIndexer(cfg, store, adapters.NoopPublisher{}, os.Stderr)
	if err != nil {
		return err
	}
	report, err := idx.IngestFromSource(context.Background(), src, 0, false)
	if err != nil {
		return err
	}
	if *outPath != "" {
		return writeJSONFile(*outPath, report)
	}
	b, _ := json.MarshalIndent(report, "", "  ")
	fmt.Println(string(b))
	return nil
}

func runQuery(args []string) error {
	fs := flag.NewFlagSet("query", flag.ContinueOnError)
	cfgPath := fs.String("config", "config/default.json", "path to JSON config file")
	kind := fs.String("kind", "swaps", "swaps | liquidity | blocks | reorgs | metrics")
	pool := fs.String("pool", "", "optional pool address filter")
	token := fs.String("token", "", "optional token symbol filter")
	fromBlock := fs.Uint64("from-block", 0, "optional min block number")
	toBlock := fs.Uint64("to-block", 0, "optional max block number")
	finality := fs.String("finality", "", "optional finality status")
	includeOrphaned := fs.Bool("include-orphaned", false, "include orphaned events")
	if err := fs.Parse(args); err != nil {
		return err
	}

	cfg, err := service.LoadConfig(*cfgPath)
	if err != nil {
		return err
	}
	store := adapters.NewFileCheckpointStore(cfg.StatePath)
	idx, err := service.NewIndexer(cfg, store, adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		return err
	}
	filter := domain.QueryFilter{
		PoolAddress:     *pool,
		TokenSymbol:     *token,
		FromBlock:       *fromBlock,
		ToBlock:         *toBlock,
		Finality:        domain.FinalityStatus(*finality),
		IncludeOrphaned: *includeOrphaned,
	}

	var out any
	switch *kind {
	case "swaps":
		out = idx.QuerySwaps(filter)
	case "liquidity":
		out = idx.QueryLiquidity(filter)
	case "blocks":
		out = idx.AllBlocks()
	case "reorgs":
		out = idx.Reorgs()
	case "metrics":
		fresh, diag, cp := idx.Metrics()
		out = map[string]any{"freshness": fresh, "diagnostics": diag, "checkpoint": cp}
	default:
		return fmt.Errorf("unknown query kind %q", *kind)
	}
	b, _ := json.MarshalIndent(out, "", "  ")
	fmt.Println(string(b))
	return nil
}

func runServe(args []string) error {
	fs := flag.NewFlagSet("serve", flag.ContinueOnError)
	cfgPath := fs.String("config", "config/default.json", "path to JSON config file")
	addr := fs.String("addr", "", "optional listen address override")
	if err := fs.Parse(args); err != nil {
		return err
	}

	cfg, err := service.LoadConfig(*cfgPath)
	if err != nil {
		return err
	}
	src, err := adapters.LoadFixtureSource(cfg.FixturePath)
	if err != nil {
		return err
	}
	store := adapters.NewFileCheckpointStore(cfg.StatePath)
	idx, err := service.NewIndexer(cfg, store, adapters.NoopPublisher{}, os.Stderr)
	if err != nil {
		return err
	}
	if _, err := idx.IngestFromSource(context.Background(), src, 0, false); err != nil {
		return err
	}
	listenAddr := cfg.HTTPListenAddr
	if *addr != "" {
		listenAddr = *addr
	}
	srv := api.NewServer(idx)
	fmt.Fprintf(os.Stderr, "Serving replayable query API and freshness dashboard at http://%s/dashboard\n", listenAddr)
	return http.ListenAndServe(listenAddr, srv.Handler())
}

func runDemo(args []string) error {
	fs := flag.NewFlagSet("demo", flag.ContinueOnError)
	outDir := fs.String("out-dir", "reports", "directory for raw demo output reports")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if err := os.MkdirAll(*outDir, 0o755); err != nil {
		return err
	}

	// 1. Reference chain ingestion
	refCfg, err := service.LoadConfig("config/default.json")
	if err != nil {
		return err
	}
	_ = os.Remove(refCfg.StatePath)
	refSrc, err := adapters.LoadFixtureSource(refCfg.FixturePath)
	if err != nil {
		return err
	}
	refIdx, err := service.NewIndexer(refCfg, adapters.NewFileCheckpointStore(refCfg.StatePath), adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		return err
	}
	refReport, err := refIdx.IngestFromSource(context.Background(), refSrc, 0, false)
	if err != nil {
		return fmt.Errorf("reference ingest failed: %w", err)
	}
	if err := writeJSONFile(filepath.Join(*outDir, "reference_run.json"), refReport); err != nil {
		return err
	}

	// 2. Reorg scenario ingestion
	reorgCfg, err := service.LoadConfig("config/reorg_scenario.json")
	if err != nil {
		return err
	}
	_ = os.Remove(reorgCfg.StatePath)
	reorgSrc, err := adapters.LoadFixtureSource(reorgCfg.FixturePath)
	if err != nil {
		return err
	}
	reorgIdx, err := service.NewIndexer(reorgCfg, adapters.NewFileCheckpointStore(reorgCfg.StatePath), adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		return err
	}
	reorgReport, err := reorgIdx.IngestFromSource(context.Background(), reorgSrc, 0, false)
	if err != nil {
		return fmt.Errorf("reorg ingest failed: %w", err)
	}
	if err := writeJSONFile(filepath.Join(*outDir, "reorg_run.json"), reorgReport); err != nil {
		return err
	}

	// 3. ABI mismatch and edge decimals scenario (non-strict diagnostic capture across all 3 blocks)
	abiCfg := refCfg
	abiCfg.FixturePath = "data/fixtures/abi_mismatch_and_decimals.json"
	abiCfg.StatePath = filepath.Join(*outDir, ".state", "abi_checkpoint.json")
	abiCfg.StrictABI = false
	_ = os.Remove(abiCfg.StatePath)
	abiSrc, err := adapters.LoadFixtureSource(abiCfg.FixturePath)
	if err != nil {
		return err
	}
	abiIdx, err := service.NewIndexer(abiCfg, adapters.NewFileCheckpointStore(abiCfg.StatePath), adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		return err
	}
	abiReport, err := abiIdx.IngestFromSource(context.Background(), abiSrc, 0, false)
	if err != nil {
		return fmt.Errorf("abi scenario failed: %w", err)
	}
	if err := writeJSONFile(filepath.Join(*outDir, "abi_decimals_run.json"), abiReport); err != nil {
		return err
	}

	// 4. Restart-from-checkpoint scenario (ingest first 2 blocks, reload store from disk, ingest remaining 3)
	cpCfg := refCfg
	cpCfg.StatePath = filepath.Join(*outDir, ".state", "restart_demo_checkpoint.json")
	_ = os.Remove(cpCfg.StatePath)
	cpStore := adapters.NewFileCheckpointStore(cpCfg.StatePath)
	idxPart1, err := service.NewIndexer(cpCfg, cpStore, adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		return err
	}
	part1Report, err := idxPart1.IngestFromSource(context.Background(), refSrc, 2, false)
	if err != nil {
		return err
	}
	idxPart2, err := service.NewIndexer(cpCfg, cpStore, adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		return err
	}
	part2Report, err := idxPart2.IngestFromSource(context.Background(), refSrc, 0, false)
	if err != nil {
		return err
	}
	restartSummary := map[string]any{
		"part1_head_block":       part1Report.Checkpoint.LastBlockNumber,
		"part2_resumed_from_disk": idxPart2.ResumedFromCheckpoint(),
		"final_head_block":       part2Report.Checkpoint.LastBlockNumber,
		"canonical_swaps":        len(part2Report.CanonicalSwaps),
		"canonical_liquidity":    len(part2Report.CanonicalLiq),
		"duplicate_blocks_skipped": part2Report.Diagnostics.DuplicateBlocksSkipped,
		"matches_clean_run":      len(part2Report.CanonicalSwaps) == len(refReport.CanonicalSwaps) && len(part2Report.CanonicalLiq) == len(refReport.CanonicalLiq) && part2Report.Checkpoint.LastBlockHash == refReport.Checkpoint.LastBlockHash,
		"runtime":                part2Report.Runtime,
	}
	if err := writeJSONFile(filepath.Join(*outDir, "checkpoint_restart_run.json"), restartSummary); err != nil {
		return err
	}

	fmt.Printf("Demo completed successfully.\n")
	fmt.Printf("  Reference chain : head=#%d swaps=%d liquidity=%d completeness=%.2f%%\n",
		refReport.Checkpoint.LastBlockNumber, len(refReport.CanonicalSwaps), len(refReport.CanonicalLiq), refReport.Freshness.CompletenessRatio*100)
	fmt.Printf("  Reorg scenario  : head=#%d reorgs=%d orphaned_blocks=%d canonical_swaps=%d orphaned_swaps=%d\n",
		reorgReport.Checkpoint.LastBlockNumber, reorgReport.Diagnostics.ReorgCount, reorgReport.Diagnostics.OrphanedBlocks, reorgReport.Diagnostics.CanonicalSwaps, reorgReport.Diagnostics.OrphanedSwaps)
	fmt.Printf("  ABI & decimals  : valid_edge_swaps=%d abi_mismatch_errors=%d decode_errors=%d\n",
		len(abiReport.CanonicalSwaps), abiReport.Diagnostics.ABIMismatchErrors, abiReport.Diagnostics.DecodeErrors)
	fmt.Printf("  Checkpoint rstrt: part1_head=#%d -> resumed=%v -> final_head=#%d matches_clean=%v\n",
		part1Report.Checkpoint.LastBlockNumber, idxPart2.ResumedFromCheckpoint(), part2Report.Checkpoint.LastBlockNumber, restartSummary["matches_clean_run"])
	return nil
}

func runBenchmark(args []string) error {
	fs := flag.NewFlagSet("benchmark", flag.ContinueOnError)
	numBlocks := fs.Int("blocks", 1000, "number of synthetic blocks")
	eventsPerBlock := fs.Int("events-per-block", 10, "swap events per block")
	seed := fs.Int64("seed", 42, "deterministic RNG seed")
	outPath := fs.String("out", "reports/benchmark_results.json", "output JSON path")
	if err := fs.Parse(args); err != nil {
		return err
	}

	rng := rand.New(rand.NewSource(*seed))
	eng, err := domain.NewChainEngine(domain.EngineConfig{
		ChainID:                1,
		SchemaVersion:          domain.CurrentSchemaVersion,
		SafeConfirmations:      2,
		FinalizedConfirmations: 12,
		MaxReorgDepth:          12,
		StrictABI:              true,
	})
	if err != nil {
		return err
	}
	usdc := "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
	weth := "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
	pool := "0xb4e16d0168e52d35cacd2c6185b44281ec28c9dc"
	_ = eng.RegisterToken(domain.TokenMetadata{ChainID: 1, Address: usdc, Symbol: "USDC", Name: "USDC", Decimals: 6, MetadataVersion: "1.0.0"})
	_ = eng.RegisterToken(domain.TokenMetadata{ChainID: 1, Address: weth, Symbol: "WETH", Name: "WETH", Decimals: 18, MetadataVersion: "1.0.0"})
	_ = eng.RegisterPool(domain.PoolMetadata{ChainID: 1, Address: pool, Protocol: "uniswap_v2", ABIVersion: domain.ABIVersionUniswapV2, Token0Address: usdc, Token1Address: weth, FeeTierBps: 30})

	// Pre-generate deterministic blocks outside timed section so benchmark measures engine throughput cleanly
	blocks := make([]domain.RawBlock, *numBlocks)
	prevHash := fmt.Sprintf("0x%064x", 999)
	topicSender := "0x0000000000000000000000001111111111111111111111111111111111111111"
	topicTo := "0x0000000000000000000000002222222222222222222222222222222222222222"

	for i := 0; i < *numBlocks; i++ {
		bn := uint64(1000 + i)
		bh := fmt.Sprintf("0x%064x", 0x100000+i)
		logs := make([]domain.RawLog, *eventsPerBlock)
		for j := 0; j < *eventsPerBlock; j++ {
			amtIn := big.NewInt(int64(1_000_000 + rng.Intn(50_000_000)))
			amtOut := new(big.Int).Mul(big.NewInt(int64(1_000+rng.Intn(9_000))), big.NewInt(1_000_000_000_000))
			data := "0x" + encodeU256Hex(amtIn) + encodeU256Hex(big.NewInt(0)) + encodeU256Hex(big.NewInt(0)) + encodeU256Hex(amtOut)
			logs[j] = domain.RawLog{
				ChainID:          1,
				BlockNumber:      bn,
				BlockHash:        bh,
				TransactionHash:  fmt.Sprintf("0x%064x", i*1000+j+1),
				TransactionIndex: uint32(j),
				LogIndex:         uint32(j),
				Address:          pool,
				Topics:           []string{domain.TopicV2Swap, topicSender, topicTo},
				Data:             data,
				ABIVersion:       domain.ABIVersionUniswapV2,
			}
		}
		blocks[i] = domain.RawBlock{
			ChainID:    1,
			Number:     bn,
			Hash:       bh,
			ParentHash: prevHash,
			Timestamp:  uint64(1700010000 + i*12),
			SourceID:   fmt.Sprintf("synthetic-benchmark:seed=%d", *seed),
			Logs:       logs,
		}
		prevHash = bh
	}

	start := time.Now()
	for _, b := range blocks {
		if _, err := eng.ApplyBlock(b); err != nil {
			return err
		}
	}
	elapsed := time.Since(start)
	elapsedMs := elapsed.Milliseconds()
	if elapsedMs <= 0 {
		elapsedMs = 1
	}

	latestNum := blocks[len(blocks)-1].Number
	fresh := eng.ComputeFreshness(latestNum, int64(blocks[len(blocks)-1].Timestamp), elapsedMs)
	// Exact throughput based on nanosecond duration for precision
	secs := elapsed.Seconds()
	if secs > 0 {
		fresh.BlocksPerSecond = float64(*numBlocks) / secs
		fresh.EventsPerSecond = float64((*numBlocks)*(*eventsPerBlock)) / secs
	}

	out := map[string]any{
		"benchmark_type":    "synthetic_offline_in_memory",
		"seed":              *seed,
		"blocks":            *numBlocks,
		"events_per_block":  *eventsPerBlock,
		"total_events":      (*numBlocks) * (*eventsPerBlock),
		"elapsed_ns":        elapsed.Nanoseconds(),
		"elapsed_ms":        elapsed.Seconds() * 1000.0,
		"freshness":         fresh,
		"diagnostics":       eng.Diagnostics(),
		"pool_aggregates":   eng.PoolAggregates(),
		"runtime": service.RuntimeInfo{
			GoVersion:     runtime.Version(),
			GOOS:          runtime.GOOS,
			GOARCH:        runtime.GOARCH,
			ConfigVersion: "benchmark",
			SchemaVersion: domain.CurrentSchemaVersion,
		},
	}
	if err := writeJSONFile(*outPath, out); err != nil {
		return err
	}
	fmt.Printf("Benchmark (%d blocks, %d events, seed=%d): %.2f ms | %.0f blocks/s | %.0f events/s | completeness=%.2f%% | lag=%d\n",
		*numBlocks, (*numBlocks)*(*eventsPerBlock), *seed, elapsed.Seconds()*1000.0, fresh.BlocksPerSecond, fresh.EventsPerSecond, fresh.CompletenessRatio*100, fresh.BlockLag)
	return nil
}

func encodeU256Hex(v *big.Int) string {
	var buf [32]byte
	b := v.Bytes()
	copy(buf[32-len(b):], b)
	return hex.EncodeToString(buf[:])
}

func writeJSONFile(path string, v any) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	b, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	b = append(b, '\n')
	return os.WriteFile(path, b, 0o644)
}
