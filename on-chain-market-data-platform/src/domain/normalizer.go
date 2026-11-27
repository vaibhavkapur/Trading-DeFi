package domain

import (
	"fmt"
	"math/big"
	"strings"
)

// FormatUnits converts an exact integer token amount in smallest base units into an exact
// fixed-point decimal string with exactly `decimals` fractional digits (no float rounding).
func FormatUnits(amount *big.Int, decimals uint8) (string, error) {
	if amount == nil {
		return "", WrapError("NIL_AMOUNT", ErrInvalidInput, "amount cannot be nil")
	}
	if decimals > MaxSupportedDecimals {
		return "", WrapError("UNSUPPORTED_DECIMALS", ErrUnsupportedDecimals, fmt.Sprintf("decimals %d exceeds max %d", decimals, MaxSupportedDecimals))
	}
	if decimals == 0 {
		return amount.String(), nil
	}

	neg := amount.Sign() < 0
	absVal := new(big.Int).Abs(amount)
	scale := new(big.Int).Exp(big.NewInt(10), big.NewInt(int64(decimals)), nil)
	quot := new(big.Int)
	rem := new(big.Int)
	quot.QuoRem(absVal, scale, rem)

	frac := rem.String()
	if len(frac) < int(decimals) {
		frac = strings.Repeat("0", int(decimals)-len(frac)) + frac
	}
	prefix := ""
	if neg {
		prefix = "-"
	}
	return fmt.Sprintf("%s%s.%s", prefix, quot.String(), frac), nil
}

// BuildEventID generates a deterministic, globally unique event identifier.
func BuildEventID(chainID uint64, blockHash, txHash string, logIndex uint32, schemaVersion string) string {
	return fmt.Sprintf("%d:%s:%s:%d:%s", chainID, blockHash, txHash, logIndex, schemaVersion)
}

// NormalizeSwap converts a decoded SWAP event into a canonical NormalizedSwap with exact units and provenance.
func NormalizeSwap(
	decoded DecodedEvent,
	block RawBlock,
	log RawLog,
	pool PoolMetadata,
	token0 TokenMetadata,
	token1 TokenMetadata,
	schemaVersion string,
	ingestedSeq uint64,
) (NormalizedSwap, error) {
	if decoded.Kind != "SWAP" {
		return NormalizedSwap{}, WrapLogError("KIND_MISMATCH", ErrInvalidInput, block.Number, log.TransactionHash, log.LogIndex, "expected SWAP decoded event")
	}

	var (
		tokenIn  TokenMetadata
		tokenOut TokenMetadata
		amtIn    *big.Int
		amtOut   *big.Int
	)

	switch decoded.ABIVersion {
	case ABIVersionUniswapV2:
		in0 := decoded.Amount0In.Sign() > 0
		in1 := decoded.Amount1In.Sign() > 0
		out0 := decoded.Amount0Out.Sign() > 0
		out1 := decoded.Amount1Out.Sign() > 0

		switch {
		case in0 && out1 && !in1 && !out0:
			tokenIn, tokenOut = token0, token1
			amtIn, amtOut = decoded.Amount0In, decoded.Amount1Out
		case in1 && out0 && !in0 && !out1:
			tokenIn, tokenOut = token1, token0
			amtIn, amtOut = decoded.Amount1In, decoded.Amount0Out
		default:
			return NormalizedSwap{}, WrapLogError("AMBIGUOUS_SWAP", ErrInvalidInput, block.Number, log.TransactionHash, log.LogIndex, "v2 swap must have single-direction positive input and output")
		}

	case ABIVersionUniswapV3:
		s0 := decoded.Amount0Signed.Sign()
		s1 := decoded.Amount1Signed.Sign()
		switch {
		case s0 > 0 && s1 < 0:
			tokenIn, tokenOut = token0, token1
			amtIn = new(big.Int).Set(decoded.Amount0Signed)
			amtOut = new(big.Int).Abs(decoded.Amount1Signed)
		case s1 > 0 && s0 < 0:
			tokenIn, tokenOut = token1, token0
			amtIn = new(big.Int).Set(decoded.Amount1Signed)
			amtOut = new(big.Int).Abs(decoded.Amount0Signed)
		default:
			return NormalizedSwap{}, WrapLogError("AMBIGUOUS_SWAP", ErrInvalidInput, block.Number, log.TransactionHash, log.LogIndex, "v3 swap must have opposite-sign non-zero amount0 and amount1")
		}

	default:
		return NormalizedSwap{}, WrapLogError("UNSUPPORTED_ABI", ErrABIMismatch, block.Number, log.TransactionHash, log.LogIndex, decoded.ABIVersion)
	}

	amtInDec, err := FormatUnits(amtIn, tokenIn.Decimals)
	if err != nil {
		return NormalizedSwap{}, err
	}
	amtOutDec, err := FormatUnits(amtOut, tokenOut.Decimals)
	if err != nil {
		return NormalizedSwap{}, err
	}

	swap := NormalizedSwap{
		EventID:          BuildEventID(block.ChainID, block.Hash, log.TransactionHash, log.LogIndex, schemaVersion),
		PoolAddress:      pool.Address,
		Sender:           decoded.Sender,
		Recipient:        decoded.Recipient,
		TokenInAddress:   tokenIn.Address,
		TokenInSymbol:    tokenIn.Symbol,
		TokenInDecimals:  tokenIn.Decimals,
		AmountInRaw:      amtIn.String(),
		AmountInDecimal:  amtInDec,
		TokenOutAddress:  tokenOut.Address,
		TokenOutSymbol:   tokenOut.Symbol,
		TokenOutDecimals: tokenOut.Decimals,
		AmountOutRaw:     amtOut.String(),
		AmountOutDecimal: amtOutDec,
		Provenance: Provenance{
			ChainID:        block.ChainID,
			BlockNumber:    block.Number,
			BlockHash:      block.Hash,
			BlockTimestamp: block.Timestamp,
			TxHash:         log.TransactionHash,
			TxIndex:        log.TransactionIndex,
			LogIndex:       log.LogIndex,
			Contract:       pool.Address,
			Protocol:       pool.Protocol,
			ABIVersion:     pool.ABIVersion,
			FinalityStatus: FinalityProvisional,
			IsCanonical:    true,
			SourceID:       block.SourceID,
			SchemaVersion:  schemaVersion,
			IngestedSeq:    ingestedSeq,
		},
	}
	if decoded.SqrtPriceX96 != nil {
		swap.SqrtPriceX96 = decoded.SqrtPriceX96.String()
	}
	if decoded.LiquidityAfter != nil {
		swap.LiquidityAfter = decoded.LiquidityAfter.String()
	}
	if decoded.Tick != nil {
		t := *decoded.Tick
		swap.Tick = &t
	}
	return swap, nil
}

// NormalizeLiquidity converts a decoded MINT or BURN event into a NormalizedLiquidityEvent.
func NormalizeLiquidity(
	decoded DecodedEvent,
	block RawBlock,
	log RawLog,
	pool PoolMetadata,
	token0 TokenMetadata,
	token1 TokenMetadata,
	schemaVersion string,
	ingestedSeq uint64,
) (NormalizedLiquidityEvent, error) {
	var action LiquidityAction
	switch decoded.Kind {
	case "MINT":
		action = LiquidityMint
	case "BURN":
		action = LiquidityBurn
	default:
		return NormalizedLiquidityEvent{}, WrapLogError("KIND_MISMATCH", ErrInvalidInput, block.Number, log.TransactionHash, log.LogIndex, "expected MINT or BURN decoded event")
	}

	amt0Dec, err := FormatUnits(decoded.Amount0, token0.Decimals)
	if err != nil {
		return NormalizedLiquidityEvent{}, err
	}
	amt1Dec, err := FormatUnits(decoded.Amount1, token1.Decimals)
	if err != nil {
		return NormalizedLiquidityEvent{}, err
	}

	evt := NormalizedLiquidityEvent{
		EventID:        BuildEventID(block.ChainID, block.Hash, log.TransactionHash, log.LogIndex, schemaVersion),
		PoolAddress:    pool.Address,
		Action:         action,
		Owner:          decoded.Owner,
		Token0Address:  token0.Address,
		Token0Symbol:   token0.Symbol,
		Token0Decimals: token0.Decimals,
		Amount0Raw:     decoded.Amount0.String(),
		Amount0Decimal: amt0Dec,
		Token1Address:  token1.Address,
		Token1Symbol:   token1.Symbol,
		Token1Decimals: token1.Decimals,
		Amount1Raw:     decoded.Amount1.String(),
		Amount1Decimal: amt1Dec,
		Provenance: Provenance{
			ChainID:        block.ChainID,
			BlockNumber:    block.Number,
			BlockHash:      block.Hash,
			BlockTimestamp: block.Timestamp,
			TxHash:         log.TransactionHash,
			TxIndex:        log.TransactionIndex,
			LogIndex:       log.LogIndex,
			Contract:       pool.Address,
			Protocol:       pool.Protocol,
			ABIVersion:     pool.ABIVersion,
			FinalityStatus: FinalityProvisional,
			IsCanonical:    true,
			SourceID:       block.SourceID,
			SchemaVersion:  schemaVersion,
			IngestedSeq:    ingestedSeq,
		},
	}
	if decoded.TickLower != nil {
		tl := *decoded.TickLower
		evt.TickLower = &tl
	}
	if decoded.TickUpper != nil {
		tu := *decoded.TickUpper
		evt.TickUpper = &tu
	}
	if decoded.LiquidityDelta != nil {
		evt.LiquidityDelta = decoded.LiquidityDelta.String()
	}
	return evt, nil
}
