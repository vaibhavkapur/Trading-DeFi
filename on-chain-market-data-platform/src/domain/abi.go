package domain

import (
	"encoding/hex"
	"fmt"
	"math/big"
	"strings"
)

const (
	ABIVersionUniswapV2 = "uniswap-v2-pair@1.0.0"
	ABIVersionUniswapV3 = "uniswap-v3-pool@1.0.0"
)

var (
	TopicV2Swap = Keccak256Hex([]byte("Swap(address,uint256,uint256,uint256,uint256,address)"))
	TopicV2Mint = Keccak256Hex([]byte("Mint(address,uint256,uint256)"))
	TopicV2Burn = Keccak256Hex([]byte("Burn(address,uint256,uint256,address)"))

	TopicV3Swap = Keccak256Hex([]byte("Swap(address,address,int256,int256,uint160,uint128,int24)"))
	TopicV3Mint = Keccak256Hex([]byte("Mint(address,address,int24,int24,uint128,uint256,uint256)"))
	TopicV3Burn = Keccak256Hex([]byte("Burn(address,int24,int24,uint128,uint256,uint256)"))

	two256    = new(big.Int).Lsh(big.NewInt(1), 256)
	two255    = new(big.Int).Lsh(big.NewInt(1), 255)
	maxUint160 = new(big.Int).Sub(new(big.Int).Lsh(big.NewInt(1), 160), big.NewInt(1))
	maxUint128 = new(big.Int).Sub(new(big.Int).Lsh(big.NewInt(1), 128), big.NewInt(1))
)

// DecodeLog decodes an Ethereum raw log using the pool's registered ABI version.
// It explicitly rejects ABI version mismatches, unknown topic0 hashes, wrong topic counts,
// truncated or oversized payloads, and out-of-range integer fields.
func DecodeLog(log RawLog, pool PoolMetadata) (DecodedEvent, error) {
	if len(log.Topics) == 0 {
		return DecodedEvent{}, WrapLogError("MISSING_TOPIC", ErrInvalidInput, log.BlockNumber, log.TransactionHash, log.LogIndex, "missing topic0")
	}
	if log.ABIVersion != "" && log.ABIVersion != pool.ABIVersion {
		return DecodedEvent{}, WrapLogError(
			"ABI_VERSION_MISMATCH",
			ErrABIMismatch,
			log.BlockNumber,
			log.TransactionHash,
			log.LogIndex,
			fmt.Sprintf("log declares abi_version %q but pool %s is registered as %q", log.ABIVersion, pool.Address, pool.ABIVersion),
		)
	}

	dataBytes, err := decodeHexBytes(log.Data)
	if err != nil {
		return DecodedEvent{}, WrapLogError("INVALID_DATA_HEX", ErrInvalidHex, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
	}

	topic0 := strings.ToLower(log.Topics[0])
	switch pool.ABIVersion {
	case ABIVersionUniswapV2:
		return decodeUniswapV2Log(log, pool, topic0, dataBytes)
	case ABIVersionUniswapV3:
		return decodeUniswapV3Log(log, pool, topic0, dataBytes)
	default:
		return DecodedEvent{}, WrapLogError(
			"UNSUPPORTED_ABI_VERSION",
			ErrABIMismatch,
			log.BlockNumber,
			log.TransactionHash,
			log.LogIndex,
			fmt.Sprintf("unsupported abi_version %q", pool.ABIVersion),
		)
	}
}

func decodeUniswapV2Log(log RawLog, pool PoolMetadata, topic0 string, data []byte) (DecodedEvent, error) {
	switch topic0 {
	case TopicV2Swap:
		if len(log.Topics) != 3 {
			return DecodedEvent{}, WrapLogError("TOPIC_COUNT_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v2 Swap expects 3 topics, got %d", len(log.Topics)))
		}
		if len(data) != 4*32 {
			return DecodedEvent{}, WrapLogError("PAYLOAD_LENGTH_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v2 Swap expects 128 data bytes, got %d", len(data)))
		}
		sender, err := decodeTopicAddress(log.Topics[1])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		to, err := decodeTopicAddress(log.Topics[2])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		return DecodedEvent{
			Kind:       "SWAP",
			Protocol:   pool.Protocol,
			ABIVersion: pool.ABIVersion,
			Sender:     sender,
			Recipient:  to,
			Amount0In:  decodeUint256(data[0:32]),
			Amount1In:  decodeUint256(data[32:64]),
			Amount0Out: decodeUint256(data[64:96]),
			Amount1Out: decodeUint256(data[96:128]),
		}, nil

	case TopicV2Mint:
		if len(log.Topics) != 2 {
			return DecodedEvent{}, WrapLogError("TOPIC_COUNT_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v2 Mint expects 2 topics, got %d", len(log.Topics)))
		}
		if len(data) != 2*32 {
			return DecodedEvent{}, WrapLogError("PAYLOAD_LENGTH_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v2 Mint expects 64 data bytes, got %d", len(data)))
		}
		sender, err := decodeTopicAddress(log.Topics[1])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		return DecodedEvent{
			Kind:       "MINT",
			Protocol:   pool.Protocol,
			ABIVersion: pool.ABIVersion,
			Owner:      sender,
			Amount0:    decodeUint256(data[0:32]),
			Amount1:    decodeUint256(data[32:64]),
		}, nil

	case TopicV2Burn:
		if len(log.Topics) != 3 {
			return DecodedEvent{}, WrapLogError("TOPIC_COUNT_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v2 Burn expects 3 topics, got %d", len(log.Topics)))
		}
		if len(data) != 2*32 {
			return DecodedEvent{}, WrapLogError("PAYLOAD_LENGTH_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v2 Burn expects 64 data bytes, got %d", len(data)))
		}
		sender, err := decodeTopicAddress(log.Topics[1])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		return DecodedEvent{
			Kind:       "BURN",
			Protocol:   pool.Protocol,
			ABIVersion: pool.ABIVersion,
			Owner:      sender,
			Amount0:    decodeUint256(data[0:32]),
			Amount1:    decodeUint256(data[32:64]),
		}, nil

	case TopicV3Swap, TopicV3Mint, TopicV3Burn:
		return DecodedEvent{}, WrapLogError("ABI_TOPIC_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("received uniswap v3 topic %s on v2 pool %s", topic0, pool.Address))

	default:
		return DecodedEvent{}, WrapLogError("UNKNOWN_TOPIC", ErrUnknownTopic, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("topic0 %s not recognized", topic0))
	}
}

func decodeUniswapV3Log(log RawLog, pool PoolMetadata, topic0 string, data []byte) (DecodedEvent, error) {
	switch topic0 {
	case TopicV3Swap:
		if len(log.Topics) != 3 {
			return DecodedEvent{}, WrapLogError("TOPIC_COUNT_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v3 Swap expects 3 topics, got %d", len(log.Topics)))
		}
		if len(data) != 5*32 {
			return DecodedEvent{}, WrapLogError("PAYLOAD_LENGTH_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v3 Swap expects 160 data bytes, got %d", len(data)))
		}
		sender, err := decodeTopicAddress(log.Topics[1])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		recipient, err := decodeTopicAddress(log.Topics[2])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		sqrtPrice := decodeUint256(data[64:96])
		if sqrtPrice.Cmp(maxUint160) > 0 {
			return DecodedEvent{}, WrapLogError("UINT160_OVERFLOW", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, "sqrtPriceX96 exceeds uint160")
		}
		liq := decodeUint256(data[96:128])
		if liq.Cmp(maxUint128) > 0 {
			return DecodedEvent{}, WrapLogError("UINT128_OVERFLOW", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, "liquidity exceeds uint128")
		}
		tickVal, err := decodeInt24(data[128:160])
		if err != nil {
			return DecodedEvent{}, WrapLogError("INT24_OVERFLOW", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		return DecodedEvent{
			Kind:           "SWAP",
			Protocol:       pool.Protocol,
			ABIVersion:     pool.ABIVersion,
			Sender:         sender,
			Recipient:      recipient,
			Amount0Signed:  decodeInt256(data[0:32]),
			Amount1Signed:  decodeInt256(data[32:64]),
			SqrtPriceX96:   sqrtPrice,
			LiquidityAfter: liq,
			Tick:           &tickVal,
		}, nil

	case TopicV3Mint:
		if len(log.Topics) != 4 {
			return DecodedEvent{}, WrapLogError("TOPIC_COUNT_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v3 Mint expects 4 topics, got %d", len(log.Topics)))
		}
		if len(data) != 4*32 {
			return DecodedEvent{}, WrapLogError("PAYLOAD_LENGTH_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v3 Mint expects 128 data bytes, got %d", len(data)))
		}
		owner, err := decodeTopicAddress(log.Topics[1])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		tl, err := decodeTopicInt24(log.Topics[2])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		tu, err := decodeTopicInt24(log.Topics[3])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		liq := decodeUint256(data[32:64])
		if liq.Cmp(maxUint128) > 0 {
			return DecodedEvent{}, WrapLogError("UINT128_OVERFLOW", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, "mint liquidity exceeds uint128")
		}
		return DecodedEvent{
			Kind:           "MINT",
			Protocol:       pool.Protocol,
			ABIVersion:     pool.ABIVersion,
			Owner:          owner,
			TickLower:      &tl,
			TickUpper:      &tu,
			LiquidityDelta: liq,
			Amount0:        decodeUint256(data[64:96]),
			Amount1:        decodeUint256(data[96:128]),
		}, nil

	case TopicV3Burn:
		if len(log.Topics) != 4 {
			return DecodedEvent{}, WrapLogError("TOPIC_COUNT_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v3 Burn expects 4 topics, got %d", len(log.Topics)))
		}
		if len(data) != 3*32 {
			return DecodedEvent{}, WrapLogError("PAYLOAD_LENGTH_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("v3 Burn expects 96 data bytes, got %d", len(data)))
		}
		owner, err := decodeTopicAddress(log.Topics[1])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		tl, err := decodeTopicInt24(log.Topics[2])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		tu, err := decodeTopicInt24(log.Topics[3])
		if err != nil {
			return DecodedEvent{}, WrapLogError("TOPIC_DECODE", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, err.Error())
		}
		liq := decodeUint256(data[0:32])
		if liq.Cmp(maxUint128) > 0 {
			return DecodedEvent{}, WrapLogError("UINT128_OVERFLOW", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, "burn liquidity exceeds uint128")
		}
		return DecodedEvent{
			Kind:           "BURN",
			Protocol:       pool.Protocol,
			ABIVersion:     pool.ABIVersion,
			Owner:          owner,
			TickLower:      &tl,
			TickUpper:      &tu,
			LiquidityDelta: liq,
			Amount0:        decodeUint256(data[32:64]),
			Amount1:        decodeUint256(data[64:96]),
		}, nil

	case TopicV2Swap, TopicV2Mint, TopicV2Burn:
		return DecodedEvent{}, WrapLogError("ABI_TOPIC_MISMATCH", ErrABIMismatch, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("received uniswap v2 topic %s on v3 pool %s", topic0, pool.Address))

	default:
		return DecodedEvent{}, WrapLogError("UNKNOWN_TOPIC", ErrUnknownTopic, log.BlockNumber, log.TransactionHash, log.LogIndex, fmt.Sprintf("topic0 %s not recognized", topic0))
	}
}

func decodeHexBytes(s string) ([]byte, error) {
	if !strings.HasPrefix(s, "0x") && !strings.HasPrefix(s, "0X") {
		return nil, fmt.Errorf("missing 0x prefix")
	}
	return hex.DecodeString(s[2:])
}

func decodeUint256(word []byte) *big.Int {
	return new(big.Int).SetBytes(word)
}

func decodeInt256(word []byte) *big.Int {
	v := new(big.Int).SetBytes(word)
	if v.Cmp(two255) >= 0 {
		v.Sub(v, two256)
	}
	return v
}

func decodeInt24(word []byte) (int32, error) {
	v := decodeInt256(word)
	const minInt24 = -8388608
	const maxInt24 = 8388607
	if !v.IsInt64() || v.Int64() < minInt24 || v.Int64() > maxInt24 {
		return 0, fmt.Errorf("value %s outside int24 bounds [%d, %d]", v.String(), minInt24, maxInt24)
	}
	return int32(v.Int64()), nil
}

func decodeTopicAddress(topic string) (string, error) {
	b, err := decodeHexBytes(topic)
	if err != nil || len(b) != 32 {
		return "", fmt.Errorf("invalid topic length")
	}
	for i := 0; i < 12; i++ {
		if b[i] != 0 {
			return "", fmt.Errorf("non-zero padding in indexed address topic")
		}
	}
	return "0x" + hex.EncodeToString(b[12:32]), nil
}

func decodeTopicInt24(topic string) (int32, error) {
	b, err := decodeHexBytes(topic)
	if err != nil || len(b) != 32 {
		return 0, fmt.Errorf("invalid int24 topic length")
	}
	return decodeInt24(b)
}
