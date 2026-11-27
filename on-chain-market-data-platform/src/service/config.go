package service

import (
	"encoding/json"
	"fmt"
	"os"

	"on-chain-market-data-platform/src/domain"
)

// Config defines versioned operational settings for the indexer platform.
type Config struct {
	ConfigVersion          string `json:"config_version"`
	ChainID                uint64 `json:"chain_id"`
	ChainName              string `json:"chain_name"`
	SourceType             string `json:"source_type"` // "fixture" or "eth_jsonrpc"
	FixturePath            string `json:"fixture_path,omitempty"`
	RPCEndpoint            string `json:"rpc_endpoint,omitempty"`
	StatePath              string `json:"state_path"`
	SchemaVersion          string `json:"schema_version"`
	SafeConfirmations      uint64 `json:"safe_confirmations"`
	FinalizedConfirmations uint64 `json:"finalized_confirmations"`
	MaxReorgDepth          uint64 `json:"max_reorg_depth"`
	StrictABI              bool   `json:"strict_abi"`
	HTTPListenAddr         string `json:"http_listen_addr"`
	KafkaEnabled           bool   `json:"kafka_enabled"`
	PostgresEnabled        bool   `json:"postgres_enabled"`
}

// LoadConfig reads and strictly validates a JSON config file.
// Missing or invalid configuration returns an explicit error (no silent fallback).
func LoadConfig(path string) (Config, error) {
	if path == "" {
		return Config{}, domain.WrapError("CONFIG_PATH_EMPTY", domain.ErrConfigMissing, "config path is required")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return Config{}, domain.WrapError("CONFIG_READ_ERROR", domain.ErrConfigMissing, fmt.Sprintf("%s: %v", path, err))
	}
	var cfg Config
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return Config{}, domain.WrapError("CONFIG_PARSE_ERROR", domain.ErrConfigMissing, fmt.Sprintf("%s: %v", path, err))
	}
	if err := ValidateConfig(cfg); err != nil {
		return Config{}, err
	}
	return cfg, nil
}

// ValidateConfig checks all required config fields and invariants.
func ValidateConfig(cfg Config) error {
	if cfg.ConfigVersion == "" {
		return domain.WrapError("CONFIG_INVALID", domain.ErrConfigMissing, "config_version is required")
	}
	if cfg.ChainID == 0 {
		return domain.WrapError("CONFIG_INVALID", domain.ErrConfigMissing, "chain_id must be > 0")
	}
	if cfg.SchemaVersion == "" {
		return domain.WrapError("CONFIG_INVALID", domain.ErrConfigMissing, "schema_version is required")
	}
	if cfg.FinalizedConfirmations < cfg.SafeConfirmations {
		return domain.WrapError("CONFIG_INVALID", domain.ErrConfigMissing, "finalized_confirmations must be >= safe_confirmations")
	}
	switch cfg.SourceType {
	case "fixture":
		if cfg.FixturePath == "" {
			return domain.WrapError("CONFIG_INVALID", domain.ErrConfigMissing, "fixture_path is required when source_type=fixture")
		}
	case "eth_jsonrpc":
		if cfg.RPCEndpoint == "" {
			return domain.WrapError("CONFIG_INVALID", domain.ErrConfigMissing, "rpc_endpoint is required when source_type=eth_jsonrpc")
		}
	default:
		return domain.WrapError("CONFIG_INVALID", domain.ErrConfigMissing, fmt.Sprintf("unsupported source_type %q", cfg.SourceType))
	}
	if cfg.KafkaEnabled {
		return domain.WrapError("UNSUPPORTED_IN_OFFLINE_MODE", domain.ErrConfigMissing, "live kafka broker publishing is disabled in offline prototype; set kafka_enabled=false")
	}
	if cfg.PostgresEnabled {
		return domain.WrapError("UNSUPPORTED_IN_OFFLINE_MODE", domain.ErrConfigMissing, "live postgres persistence is disabled in offline prototype; set postgres_enabled=false (see sql/schema.sql)")
	}
	return nil
}

func (c Config) EngineConfig() domain.EngineConfig {
	return domain.EngineConfig{
		ChainID:                c.ChainID,
		SchemaVersion:          c.SchemaVersion,
		SafeConfirmations:      c.SafeConfirmations,
		FinalizedConfirmations: c.FinalizedConfirmations,
		MaxReorgDepth:          c.MaxReorgDepth,
		StrictABI:              c.StrictABI,
	}
}
