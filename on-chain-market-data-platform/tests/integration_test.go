package tests

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"on-chain-market-data-platform/src/adapters"
	"on-chain-market-data-platform/src/api"
	"on-chain-market-data-platform/src/domain"
	"on-chain-market-data-platform/src/service"
)

func TestABIMismatchAndEdgeDecimalsIntegration(t *testing.T) {
	src, err := adapters.LoadFixtureSource(fixturePath("abi_mismatch_and_decimals.json"))
	if err != nil {
		t.Fatalf("load fixture: %v", err)
	}
	cfg := service.Config{
		ConfigVersion:          "1.0.0",
		ChainID:                1,
		ChainName:              "test-abi",
		SourceType:             "fixture",
		FixturePath:            fixturePath("abi_mismatch_and_decimals.json"),
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 4,
		MaxReorgDepth:          12,
		StrictABI:              true,
	}

	// 1. Strict mode fails explicitly on block 301 ABI version mismatch
	strictIdx, err := service.NewIndexer(cfg, adapters.NewMemoryStore(), adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		t.Fatalf("new strict indexer: %v", err)
	}
	_, err = strictIdx.IngestFromSource(context.Background(), src, 0, false)
	if !errors.Is(err, domain.ErrABIMismatch) {
		t.Fatalf("expected ErrABIMismatch in strict mode, got %v", err)
	}

	// 2. Non-strict mode commits block headers while recording both ABI version mismatch (301)
	// and truncated payload (302) as explicit diagnostics, while accurately decoding block 300's
	// 0-decimal and 24-decimal swap!
	diagCfg := cfg
	diagCfg.StrictABI = false
	diagIdx, err := service.NewIndexer(diagCfg, adapters.NewMemoryStore(), adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		t.Fatalf("new diag indexer: %v", err)
	}
	rep, err := diagIdx.IngestFromSource(context.Background(), src, 0, false)
	if err != nil {
		t.Fatalf("unexpected fatal error in non-strict mode: %v", err)
	}
	if len(rep.CanonicalSwaps) != 1 {
		t.Fatalf("expected 1 valid edge-decimal swap, got %d", len(rep.CanonicalSwaps))
	}
	sw := rep.CanonicalSwaps[0]
	if sw.AmountInDecimal != "42" || sw.TokenInDecimals != 0 {
		t.Errorf("0-decimal formatting mismatch: got %q (%d dec)", sw.AmountInDecimal, sw.TokenInDecimals)
	}
	if sw.AmountOutDecimal != "1.000000000000000000000001" || sw.TokenOutDecimals != 24 {
		t.Errorf("24-decimal formatting mismatch: got %q (%d dec)", sw.AmountOutDecimal, sw.TokenOutDecimals)
	}
	if rep.Diagnostics.ABIMismatchErrors != 2 || rep.Diagnostics.DecodeErrors != 2 {
		t.Errorf("expected 2 ABI mismatch errors recorded, got abi=%d decode=%d", rep.Diagnostics.ABIMismatchErrors, rep.Diagnostics.DecodeErrors)
	}
	if rep.Checkpoint.LastBlockNumber != 302 || rep.Freshness.CompletenessRatio != 1.0 {
		t.Errorf("expected head=302 completeness=1.0, got head=%d completeness=%f", rep.Checkpoint.LastBlockNumber, rep.Freshness.CompletenessRatio)
	}
}

type handlerRoundTripper struct {
	handler http.Handler
}

func (rt handlerRoundTripper) RoundTrip(req *http.Request) (*http.Response, error) {
	rec := httptest.NewRecorder()
	rt.handler.ServeHTTP(rec, req)
	return rec.Result(), nil
}

func TestEthereumJSONRPCMockAdapterEquivalence(t *testing.T) {
	fixSrc, err := adapters.LoadFixtureSource(fixturePath("reference_chain.json"))
	if err != nil {
		t.Fatalf("load fixture: %v", err)
	}
	fixBlocks, _ := fixSrc.FetchBlocks(context.Background())
	tokens, pools := fixSrc.Metadata()

	byNum := make(map[uint64]domain.RawBlock)
	byHash := make(map[string]domain.RawBlock)
	for _, b := range fixBlocks {
		byNum[b.Number] = b
		byHash[b.Hash] = b
	}

	rpcHandler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			ID     int               `json:"id"`
			Method string            `json:"method"`
			Params []json.RawMessage `json:"params"`
		}
		_ = json.NewDecoder(r.Body).Decode(&req)
		w.Header().Set("Content-Type", "application/json")

		switch req.Method {
		case "eth_blockNumber":
			_ = json.NewEncoder(w).Encode(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": fmt.Sprintf("0x%x", 104)})
		case "eth_getBlockByNumber":
			var hexNum string
			_ = json.Unmarshal(req.Params[0], &hexNum)
			var n uint64
			_, _ = fmt.Sscanf(hexNum, "0x%x", &n)
			b := byNum[n]
			_ = json.NewEncoder(w).Encode(map[string]any{
				"jsonrpc": "2.0",
				"id":      req.ID,
				"result": map[string]any{
					"number":     fmt.Sprintf("0x%x", b.Number),
					"hash":       b.Hash,
					"parentHash": b.ParentHash,
					"timestamp":  fmt.Sprintf("0x%x", b.Timestamp),
				},
			})
		case "eth_getLogs":
			var filter struct {
				BlockHash string `json:"blockHash"`
			}
			_ = json.Unmarshal(req.Params[0], &filter)
			b := byHash[filter.BlockHash]
			out := make([]map[string]any, 0, len(b.Logs))
			for _, l := range b.Logs {
				out = append(out, map[string]any{
					"blockNumber":      fmt.Sprintf("0x%x", l.BlockNumber),
					"blockHash":        l.BlockHash,
					"transactionHash":  l.TransactionHash,
					"transactionIndex": fmt.Sprintf("0x%x", l.TransactionIndex),
					"logIndex":         fmt.Sprintf("0x%x", l.LogIndex),
					"address":          l.Address,
					"topics":           l.Topics,
					"data":             l.Data,
					"removed":          l.Removed,
				})
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": out})
		}
	})

	rpcSrc := &adapters.EthereumJSONRPCSource{
		EndpointURL: "http://mock-eth-rpc.local",
		ChainID:     1,
		FromBlock:   100,
		ToBlock:     104,
		Tokens:      tokens,
		Pools:       pools,
		HTTPClient:  &http.Client{Transport: handlerRoundTripper{handler: rpcHandler}},
	}

	cfg := service.Config{
		ConfigVersion:          "1.0.0",
		ChainID:                1,
		SourceType:             "eth_jsonrpc",
		RPCEndpoint:            "http://mock-eth-rpc.local",
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 4,
		MaxReorgDepth:          12,
		StrictABI:              true,
	}
	rpcIdx, err := service.NewIndexer(cfg, adapters.NewMemoryStore(), adapters.NoopPublisher{}, io.Discard)
	if err != nil {
		t.Fatalf("new rpc indexer: %v", err)
	}
	rpcRep, err := rpcIdx.IngestFromSource(context.Background(), rpcSrc, 0, false)
	if err != nil {
		t.Fatalf("rpc ingest: %v", err)
	}

	if len(rpcRep.CanonicalSwaps) != 3 || len(rpcRep.CanonicalLiq) != 4 {
		t.Fatalf("rpc counts mismatch: swaps=%d liq=%d", len(rpcRep.CanonicalSwaps), len(rpcRep.CanonicalLiq))
	}
	if rpcRep.Freshness.CompletenessRatio != 1.0 || rpcRep.Freshness.BlockLag != 0 {
		t.Fatalf("rpc freshness mismatch: %+v", rpcRep.Freshness)
	}
}

func TestReplayableQueryAPIAndFreshnessDashboard(t *testing.T) {
	src, _ := adapters.LoadFixtureSource(fixturePath("reorg_scenario.json"))
	cfg := service.Config{
		ConfigVersion:          "1.0.0",
		ChainID:                1,
		SourceType:             "fixture",
		FixturePath:            fixturePath("reorg_scenario.json"),
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 5,
		MaxReorgDepth:          6,
		StrictABI:              true,
	}
	idx, _ := service.NewIndexer(cfg, adapters.NewMemoryStore(), adapters.NoopPublisher{}, io.Discard)
	if _, err := idx.IngestFromSource(context.Background(), src, 0, false); err != nil {
		t.Fatalf("ingest: %v", err)
	}

	srv := api.NewServer(idx)
	doGet := func(target string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodGet, target, nil)
		rec := httptest.NewRecorder()
		srv.Handler().ServeHTTP(rec, req)
		return rec
	}

	// 1. Canonical swaps only (default)
	rec := doGet("/api/v1/swaps")
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /api/v1/swaps status=%d", rec.Code)
	}
	var swapBody struct {
		Count int                     `json:"count"`
		Items []domain.NormalizedSwap `json:"items"`
	}
	_ = json.NewDecoder(rec.Body).Decode(&swapBody)
	if swapBody.Count != 3 {
		t.Fatalf("expected 3 canonical swaps, got %d", swapBody.Count)
	}

	// 2. Include orphaned swaps for historical replay audit
	rec = doGet("/api/v1/swaps?include_orphaned=true")
	_ = json.NewDecoder(rec.Body).Decode(&swapBody)
	if swapBody.Count != 5 {
		t.Fatalf("expected 5 total swaps (3 canonical + 2 orphaned), got %d", swapBody.Count)
	}

	// 3. Invalid filter rejected with 400
	rec = doGet("/api/v1/swaps?finality=BOGUS")
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for invalid finality, got %d", rec.Code)
	}

	// 4. Health & Metrics endpoints
	rec = doGet("/api/v1/metrics")
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"completeness_ratio": 1`) {
		t.Fatalf("GET /api/v1/metrics unexpected response: code=%d body=%s", rec.Code, rec.Body.String())
	}

	// 5. Freshness dashboard HTML renders metrics and reorg log
	rec = doGet("/dashboard")
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /dashboard status=%d", rec.Code)
	}
	html := rec.Body.String()
	if !strings.Contains(html, "Freshness Dashboard") || !strings.Contains(html, "reorg:1:200:") {
		t.Fatalf("dashboard HTML missing expected heading or reorg record")
	}
}

func TestReproducibilityAndOperationalErrors(t *testing.T) {
	// Missing config file fails explicitly
	if _, err := service.LoadConfig("config/does_not_exist.json"); !errors.Is(err, domain.ErrConfigMissing) {
		t.Fatalf("expected ErrConfigMissing for nonexistent config, got %v", err)
	}

	// Live Kafka / Postgres flags explicitly rejected in offline prototype
	badCfg := service.Config{
		ConfigVersion: "1.0.0",
		ChainID:       1,
		SourceType:    "fixture",
		FixturePath:   fixturePath("reference_chain.json"),
		SchemaVersion: "1.0.0",
		KafkaEnabled:  true,
	}
	if err := service.ValidateConfig(badCfg); !errors.Is(err, domain.ErrConfigMissing) {
		t.Fatalf("expected explicit error when kafka_enabled=true in offline mode, got %v", err)
	}

	// Reproducibility: two independent runs produce byte-identical canonical outputs
	src, _ := adapters.LoadFixtureSource(fixturePath("reference_chain.json"))
	cfg := service.Config{
		ConfigVersion:          "1.0.0",
		ChainID:                1,
		SourceType:             "fixture",
		FixturePath:            fixturePath("reference_chain.json"),
		SchemaVersion:          "1.0.0",
		SafeConfirmations:      2,
		FinalizedConfirmations: 4,
		MaxReorgDepth:          12,
		StrictABI:              true,
	}
	idx1, _ := service.NewIndexer(cfg, adapters.NewMemoryStore(), adapters.NoopPublisher{}, io.Discard)
	idx2, _ := service.NewIndexer(cfg, adapters.NewMemoryStore(), adapters.NoopPublisher{}, io.Discard)
	r1, _ := idx1.IngestFromSource(context.Background(), src, 0, false)
	r2, _ := idx2.IngestFromSource(context.Background(), src, 0, false)

	b1, _ := json.Marshal(r1.CanonicalSwaps)
	b2, _ := json.Marshal(r2.CanonicalSwaps)
	if string(b1) != string(b2) {
		t.Fatalf("non-deterministic swap output across identical runs")
	}
	a1, _ := json.Marshal(r1.PoolAggregates)
	a2, _ := json.Marshal(r2.PoolAggregates)
	if string(a1) != string(a2) {
		t.Fatalf("non-deterministic aggregate output across identical runs")
	}
}
