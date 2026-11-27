package domain

import (
	"encoding/hex"
	"fmt"
	"strings"
)

// NormalizeHex lowercases a 0x-prefixed hex string and validates its length and characters.
func NormalizeHex(s string, expectedBytes int) (string, error) {
	if !strings.HasPrefix(s, "0x") && !strings.HasPrefix(s, "0X") {
		return "", WrapError("INVALID_HEX", ErrInvalidHex, fmt.Sprintf("missing 0x prefix: %q", s))
	}
	raw := strings.ToLower(s[2:])
	if len(raw)%2 != 0 {
		return "", WrapError("INVALID_HEX", ErrInvalidHex, fmt.Sprintf("odd hex length %d", len(raw)))
	}
	if expectedBytes >= 0 && len(raw) != expectedBytes*2 {
		return "", WrapError("INVALID_HEX", ErrInvalidHex, fmt.Sprintf("expected %d bytes (%d hex chars), got %d hex chars", expectedBytes, expectedBytes*2, len(raw)))
	}
	if _, err := hex.DecodeString(raw); err != nil {
		return "", WrapError("INVALID_HEX", ErrInvalidHex, err.Error())
	}
	return "0x" + raw, nil
}

// NormalizeAddress validates and lowercases a 20-byte Ethereum address.
func NormalizeAddress(addr string) (string, error) {
	out, err := NormalizeHex(addr, 20)
	if err != nil {
		return "", WrapError("INVALID_ADDRESS", ErrInvalidAddress, fmt.Sprintf("%q: %v", addr, err))
	}
	return out, nil
}

// NormalizeHash validates and lowercases a 32-byte Ethereum hash.
func NormalizeHash(h string) (string, error) {
	out, err := NormalizeHex(h, 32)
	if err != nil {
		return "", WrapError("INVALID_HASH", ErrInvalidHash, fmt.Sprintf("%q: %v", h, err))
	}
	return out, nil
}

// ValidateTokenMetadata validates token metadata boundaries.
func ValidateTokenMetadata(t TokenMetadata) (TokenMetadata, error) {
	if t.ChainID == 0 {
		return t, WrapError("INVALID_TOKEN", ErrInvalidInput, "chain_id must be > 0")
	}
	addr, err := NormalizeAddress(t.Address)
	if err != nil {
		return t, err
	}
	if strings.TrimSpace(t.Symbol) == "" {
		return t, WrapError("INVALID_TOKEN", ErrInvalidInput, "symbol must be non-empty")
	}
	if t.Decimals > MaxSupportedDecimals {
		return t, WrapError("UNSUPPORTED_DECIMALS", ErrUnsupportedDecimals, fmt.Sprintf("token %s decimals %d exceeds max %d", t.Symbol, t.Decimals, MaxSupportedDecimals))
	}
	if strings.TrimSpace(t.MetadataVersion) == "" {
		t.MetadataVersion = "1.0.0"
	}
	t.Address = addr
	return t, nil
}

// ValidatePoolMetadata validates pool metadata boundaries.
func ValidatePoolMetadata(p PoolMetadata) (PoolMetadata, error) {
	if p.ChainID == 0 {
		return p, WrapError("INVALID_POOL", ErrInvalidInput, "chain_id must be > 0")
	}
	addr, err := NormalizeAddress(p.Address)
	if err != nil {
		return p, err
	}
	t0, err := NormalizeAddress(p.Token0Address)
	if err != nil {
		return p, err
	}
	t1, err := NormalizeAddress(p.Token1Address)
	if err != nil {
		return p, err
	}
	if t0 == t1 {
		return p, WrapError("INVALID_POOL", ErrInvalidInput, "token0 and token1 must differ")
	}
	if strings.TrimSpace(p.Protocol) == "" || strings.TrimSpace(p.ABIVersion) == "" {
		return p, WrapError("INVALID_POOL", ErrInvalidInput, "protocol and abi_version are required")
	}
	p.Address = addr
	p.Token0Address = t0
	p.Token1Address = t1
	return p, nil
}

// ValidateRawBlock checks structural invariants on an incoming block and its logs.
func ValidateRawBlock(b RawBlock, expectedChainID uint64) (RawBlock, error) {
	if b.ChainID == 0 {
		return b, WrapError("INVALID_BLOCK", ErrInvalidInput, "block chain_id must be > 0")
	}
	if expectedChainID != 0 && b.ChainID != expectedChainID {
		return b, WrapError("CHAIN_ID_MISMATCH", ErrInvalidInput, fmt.Sprintf("block chain_id %d != engine chain_id %d", b.ChainID, expectedChainID))
	}
	hash, err := NormalizeHash(b.Hash)
	if err != nil {
		return b, err
	}
	parent, err := NormalizeHash(b.ParentHash)
	if err != nil {
		return b, err
	}
	if hash == parent {
		return b, WrapError("INVALID_BLOCK", ErrInvalidInput, "block hash cannot equal parent_hash")
	}
	if b.Timestamp == 0 {
		return b, WrapError("INVALID_BLOCK", ErrInvalidInput, "block timestamp must be > 0")
	}
	b.Hash = hash
	b.ParentHash = parent
	if b.SourceID == "" {
		b.SourceID = "unknown"
	}

	logs := make([]RawLog, len(b.Logs))
	for i, l := range b.Logs {
		if l.ChainID == 0 {
			l.ChainID = b.ChainID
		}
		if l.ChainID != b.ChainID {
			return b, WrapLogError("CHAIN_ID_MISMATCH", ErrInvalidInput, b.Number, l.TransactionHash, l.LogIndex, fmt.Sprintf("log chain_id %d != block chain_id %d", l.ChainID, b.ChainID))
		}
		if l.BlockNumber != b.Number {
			return b, WrapLogError("BLOCK_NUM_MISMATCH", ErrInvalidInput, b.Number, l.TransactionHash, l.LogIndex, fmt.Sprintf("log block_number %d != block number %d", l.BlockNumber, b.Number))
		}
		lBlockHash, err := NormalizeHash(l.BlockHash)
		if err != nil {
			return b, err
		}
		if lBlockHash != b.Hash {
			return b, WrapLogError("BLOCK_HASH_MISMATCH", ErrInvalidInput, b.Number, l.TransactionHash, l.LogIndex, "log block_hash != block hash")
		}
		txHash, err := NormalizeHash(l.TransactionHash)
		if err != nil {
			return b, err
		}
		addr, err := NormalizeAddress(l.Address)
		if err != nil {
			return b, err
		}
		if len(l.Topics) == 0 {
			return b, WrapLogError("MISSING_TOPIC", ErrInvalidInput, b.Number, txHash, l.LogIndex, "log must contain at least topic0")
		}
		normTopics := make([]string, len(l.Topics))
		for ti, top := range l.Topics {
			nt, err := NormalizeHash(top)
			if err != nil {
				return b, WrapLogError("INVALID_TOPIC", ErrInvalidHash, b.Number, txHash, l.LogIndex, fmt.Sprintf("topic[%d]: %v", ti, err))
			}
			normTopics[ti] = nt
		}
		data, err := NormalizeHex(l.Data, -1)
		if err != nil {
			return b, WrapLogError("INVALID_DATA", ErrInvalidHex, b.Number, txHash, l.LogIndex, err.Error())
		}
		l.BlockHash = lBlockHash
		l.TransactionHash = txHash
		l.Address = addr
		l.Topics = normTopics
		l.Data = data
		logs[i] = l
	}
	b.Logs = logs
	return b, nil
}
