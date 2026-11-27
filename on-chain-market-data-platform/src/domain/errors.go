package domain

import (
	"errors"
	"fmt"
)

var (
	ErrInvalidInput        = errors.New("invalid input")
	ErrInvalidHex          = errors.New("invalid hex encoding")
	ErrInvalidAddress      = errors.New("invalid ethereum address")
	ErrInvalidHash         = errors.New("invalid 32-byte hash")
	ErrMissingBlock        = errors.New("missing block gap")
	ErrDuplicateLog        = errors.New("duplicate log")
	ErrParentHashMismatch  = errors.New("parent hash mismatch")
	ErrABIMismatch         = errors.New("abi version or payload mismatch")
	ErrUnknownTopic        = errors.New("unknown event topic0")
	ErrUnknownPool         = errors.New("unknown pool address")
	ErrUnknownToken        = errors.New("unknown token metadata")
	ErrUnsupportedDecimals = errors.New("unsupported token decimals")
	ErrReorgDepthExceeded  = errors.New("reorganization depth exceeds max_reorg_depth")
	ErrFinalizedReorg      = errors.New("cannot reorganize finalized block")
	ErrCheckpointCorrupt   = errors.New("checkpoint file is corrupt or inconsistent")
	ErrConfigMissing       = errors.New("configuration file missing or invalid")
)

// DomainError wraps a sentinel error with structured diagnostic context.
type DomainError struct {
	Code    string
	Err     error
	Detail  string
	Block   uint64
	TxHash  string
	LogIdx  uint32
}

func (e *DomainError) Error() string {
	if e.TxHash != "" {
		return fmt.Sprintf("%s (block=%d tx=%s log=%d): %s: %v", e.Code, e.Block, e.TxHash, e.LogIdx, e.Detail, e.Err)
	}
	if e.Block > 0 {
		return fmt.Sprintf("%s (block=%d): %s: %v", e.Code, e.Block, e.Detail, e.Err)
	}
	return fmt.Sprintf("%s: %s: %v", e.Code, e.Detail, e.Err)
}

func (e *DomainError) Unwrap() error {
	return e.Err
}

func WrapError(code string, err error, detail string) *DomainError {
	return &DomainError{Code: code, Err: err, Detail: detail}
}

func WrapLogError(code string, err error, block uint64, txHash string, logIdx uint32, detail string) *DomainError {
	return &DomainError{
		Code:   code,
		Err:    err,
		Detail: detail,
		Block:  block,
		TxHash: txHash,
		LogIdx: logIdx,
	}
}
