package adapters

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"on-chain-market-data-platform/src/domain"
)

// BlockSource abstracts on-chain block and log retrieval away from domain logic.
type BlockSource interface {
	SourceID() string
	Metadata() ([]domain.TokenMetadata, []domain.PoolMetadata)
	FetchBlocks(ctx context.Context) ([]domain.RawBlock, error)
	LatestBlockNumber(ctx context.Context) (uint64, error)
}

// FixtureFile represents a versioned deterministic fixture file on disk.
type FixtureFile struct {
	FixtureVersion string                 `json:"fixture_version"`
	Description    string                 `json:"description"`
	ChainID        uint64                 `json:"chain_id"`
	Tokens         []domain.TokenMetadata `json:"tokens"`
	Pools          []domain.PoolMetadata  `json:"pools"`
	Blocks         []domain.RawBlock      `json:"blocks"`
}

// FixtureSource serves blocks deterministically from a local JSON fixture file.
type FixtureSource struct {
	path    string
	fixture FixtureFile
}

// LoadFixtureSource reads and parses a fixture JSON file.
func LoadFixtureSource(path string) (*FixtureSource, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, domain.WrapError("FIXTURE_READ_FAILED", domain.ErrInvalidInput, fmt.Sprintf("%s: %v", path, err))
	}
	var f FixtureFile
	if err := json.Unmarshal(raw, &f); err != nil {
		return nil, domain.WrapError("FIXTURE_PARSE_FAILED", domain.ErrInvalidInput, fmt.Sprintf("%s: %v", path, err))
	}
	if f.ChainID == 0 {
		return nil, domain.WrapError("FIXTURE_INVALID", domain.ErrInvalidInput, "fixture chain_id must be > 0")
	}
	return &FixtureSource{path: path, fixture: f}, nil
}

func (s *FixtureSource) SourceID() string {
	return fmt.Sprintf("fixture:%s@%s", s.path, s.fixture.FixtureVersion)
}

func (s *FixtureSource) Metadata() ([]domain.TokenMetadata, []domain.PoolMetadata) {
	return s.fixture.Tokens, s.fixture.Pools
}

func (s *FixtureSource) FetchBlocks(_ context.Context) ([]domain.RawBlock, error) {
	out := make([]domain.RawBlock, len(s.fixture.Blocks))
	copy(out, s.fixture.Blocks)
	return out, nil
}

func (s *FixtureSource) LatestBlockNumber(_ context.Context) (uint64, error) {
	var maxNum uint64
	for _, b := range s.fixture.Blocks {
		if b.Number > maxNum {
			maxNum = b.Number
		}
	}
	return maxNum, nil
}

// EthereumJSONRPCSource implements BlockSource over standard Ethereum JSON-RPC 2.0 (HTTP).
// In tests and offline runs, point EndpointURL at a local httptest mock RPC server.
type EthereumJSONRPCSource struct {
	EndpointURL string
	ChainID     uint64
	FromBlock   uint64
	ToBlock     uint64
	Tokens      []domain.TokenMetadata
	Pools       []domain.PoolMetadata
	HTTPClient  *http.Client
}

type rpcRequest struct {
	JSONRPC string `json:"jsonrpc"`
	ID      int    `json:"id"`
	Method  string `json:"method"`
	Params  []any  `json:"params"`
}

type rpcError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

type rpcResponse struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      int             `json:"id"`
	Result  json.RawMessage `json:"result"`
	Error   *rpcError       `json:"error,omitempty"`
}

type rpcBlock struct {
	Number     string `json:"number"`
	Hash       string `json:"hash"`
	ParentHash string `json:"parentHash"`
	Timestamp  string `json:"timestamp"`
}

type rpcLog struct {
	BlockNumber      string   `json:"blockNumber"`
	BlockHash        string   `json:"blockHash"`
	TransactionHash  string   `json:"transactionHash"`
	TransactionIndex string   `json:"transactionIndex"`
	LogIndex         string   `json:"logIndex"`
	Address          string   `json:"address"`
	Topics           []string `json:"topics"`
	Data             string   `json:"data"`
	Removed          bool     `json:"removed"`
}

func (s *EthereumJSONRPCSource) client() *http.Client {
	if s.HTTPClient != nil {
		return s.HTTPClient
	}
	return &http.Client{Timeout: 10 * time.Second}
}

func (s *EthereumJSONRPCSource) SourceID() string {
	return fmt.Sprintf("eth-jsonrpc:%s", s.EndpointURL)
}

func (s *EthereumJSONRPCSource) Metadata() ([]domain.TokenMetadata, []domain.PoolMetadata) {
	return s.Tokens, s.Pools
}

func (s *EthereumJSONRPCSource) call(ctx context.Context, method string, params []any, out any) error {
	payload, err := json.Marshal(rpcRequest{
		JSONRPC: "2.0",
		ID:      1,
		Method:  method,
		Params:  params,
	})
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, s.EndpointURL, bytes.NewReader(payload))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := s.client().Do(req)
	if err != nil {
		return fmt.Errorf("rpc %s request failed: %w", method, err)
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		return fmt.Errorf("rpc %s read failed: %w", method, err)
	}
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("rpc %s HTTP %d: %s", method, resp.StatusCode, string(body))
	}
	var rpcResp rpcResponse
	if err := json.Unmarshal(body, &rpcResp); err != nil {
		return fmt.Errorf("rpc %s parse failed: %w", method, err)
	}
	if rpcResp.Error != nil {
		return fmt.Errorf("rpc %s error %d: %s", method, rpcResp.Error.Code, rpcResp.Error.Message)
	}
	return json.Unmarshal(rpcResp.Result, out)
}

func (s *EthereumJSONRPCSource) LatestBlockNumber(ctx context.Context) (uint64, error) {
	var hexNum string
	if err := s.call(ctx, "eth_blockNumber", []any{}, &hexNum); err != nil {
		return 0, err
	}
	return parseHexUint64(hexNum)
}

func (s *EthereumJSONRPCSource) FetchBlocks(ctx context.Context) ([]domain.RawBlock, error) {
	toBlock := s.ToBlock
	if toBlock == 0 {
		latest, err := s.LatestBlockNumber(ctx)
		if err != nil {
			return nil, err
		}
		toBlock = latest
	}
	if toBlock < s.FromBlock {
		return nil, domain.WrapError("INVALID_RANGE", domain.ErrInvalidInput, fmt.Sprintf("to_block %d < from_block %d", toBlock, s.FromBlock))
	}

	blocks := make([]domain.RawBlock, 0, toBlock-s.FromBlock+1)
	for num := s.FromBlock; num <= toBlock; num++ {
		hexNum := fmt.Sprintf("0x%x", num)
		var blk rpcBlock
		if err := s.call(ctx, "eth_getBlockByNumber", []any{hexNum, false}, &blk); err != nil {
			return nil, err
		}
		if blk.Hash == "" {
			return nil, domain.WrapError("RPC_BLOCK_NOT_FOUND", domain.ErrMissingBlock, fmt.Sprintf("block %d not found on RPC", num))
		}
		parsedNum, err := parseHexUint64(blk.Number)
		if err != nil {
			return nil, err
		}
		parsedTs, err := parseHexUint64(blk.Timestamp)
		if err != nil {
			return nil, err
		}

		var rlogs []rpcLog
		filter := map[string]any{"blockHash": blk.Hash}
		if err := s.call(ctx, "eth_getLogs", []any{filter}, &rlogs); err != nil {
			return nil, err
		}

		logs := make([]domain.RawLog, 0, len(rlogs))
		for _, rl := range rlogs {
			bn, err := parseHexUint64(rl.BlockNumber)
			if err != nil {
				return nil, err
			}
			txIdx, err := parseHexUint64(rl.TransactionIndex)
			if err != nil {
				return nil, err
			}
			logIdx, err := parseHexUint64(rl.LogIndex)
			if err != nil {
				return nil, err
			}
			logs = append(logs, domain.RawLog{
				ChainID:          s.ChainID,
				BlockNumber:      bn,
				BlockHash:        rl.BlockHash,
				TransactionHash:  rl.TransactionHash,
				TransactionIndex: uint32(txIdx),
				LogIndex:         uint32(logIdx),
				Address:          rl.Address,
				Topics:           rl.Topics,
				Data:             rl.Data,
				Removed:          rl.Removed,
			})
		}

		blocks = append(blocks, domain.RawBlock{
			ChainID:    s.ChainID,
			Number:     parsedNum,
			Hash:       blk.Hash,
			ParentHash: blk.ParentHash,
			Timestamp:  parsedTs,
			SourceID:   s.SourceID(),
			Logs:       logs,
		})
	}
	return blocks, nil
}

func parseHexUint64(s string) (uint64, error) {
	clean := strings.TrimPrefix(strings.TrimPrefix(strings.TrimSpace(s), "0x"), "0X")
	if clean == "" {
		return 0, domain.WrapError("INVALID_HEX_UINT", domain.ErrInvalidHex, fmt.Sprintf("empty hex integer %q", s))
	}
	v, err := strconv.ParseUint(clean, 16, 64)
	if err != nil {
		return 0, domain.WrapError("INVALID_HEX_UINT", domain.ErrInvalidHex, fmt.Sprintf("%q: %v", s, err))
	}
	return v, nil
}
