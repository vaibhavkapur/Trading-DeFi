"""Exact Decimal arithmetic, integer token base-unit conversions, and stable hashing."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import (
    Decimal,
    InvalidOperation,
    ROUND_DOWN,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    ROUND_UP,
)
from typing import Any, Dict, Union

from .errors import ConfigurationError, SchemaValidationError

SUPPORTED_ROUNDING_MODES: Dict[str, str] = {
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_HALF_UP": ROUND_HALF_UP,
    "ROUND_DOWN": ROUND_DOWN,
    "ROUND_UP": ROUND_UP,
}

ZERO = Decimal("0")
ONE = Decimal("1")


def resolve_rounding_mode(name: str) -> str:
    """Validate and resolve a named Decimal rounding mode."""
    if name not in SUPPORTED_ROUNDING_MODES:
        raise ConfigurationError(
            f"Unsupported rounding mode '{name}'. Supported: {sorted(SUPPORTED_ROUNDING_MODES)}",
            code="ERR_UNSUPPORTED_ROUNDING",
            context={"rounding_mode": name},
        )
    return SUPPORTED_ROUNDING_MODES[name]


def parse_decimal(value: Union[str, int, Decimal], field_name: str = "value") -> Decimal:
    """Parse an exact numeric input into Decimal; rejects binary floats to prevent representation drift."""
    if isinstance(value, bool):
        raise SchemaValidationError(
            f"Field '{field_name}' must be a numeric string, int, or Decimal, got bool",
            code="ERR_INVALID_DECIMAL",
            context={"field": field_name, "value": repr(value)},
        )
    if isinstance(value, float):
        raise SchemaValidationError(
            f"Field '{field_name}' must not be a binary float; pass string, int, or Decimal",
            code="ERR_FLOAT_REJECTED",
            context={"field": field_name, "value": repr(value)},
        )
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (str, int)):
        try:
            result = Decimal(str(value))
        except InvalidOperation as exc:
            raise SchemaValidationError(
                f"Field '{field_name}' is not a valid decimal: {value!r}",
                code="ERR_INVALID_DECIMAL",
                context={"field": field_name, "value": repr(value)},
            ) from exc
    else:
        raise SchemaValidationError(
            f"Field '{field_name}' has unsupported type {type(value).__name__}",
            code="ERR_INVALID_DECIMAL",
            context={"field": field_name, "type": type(value).__name__},
        )

    if not result.is_finite():
        raise SchemaValidationError(
            f"Field '{field_name}' must be finite, got {result}",
            code="ERR_NON_FINITE_DECIMAL",
            context={"field": field_name, "value": str(result)},
        )
    return result


def quantize(value: Decimal, decimals: int, rounding_mode: str = "ROUND_HALF_EVEN") -> Decimal:
    """Quantize a Decimal to a fixed number of fractional digits."""
    if decimals < 0 or decimals > 18:
        raise ConfigurationError(
            f"Decimals must be in [0, 18], got {decimals}",
            code="ERR_INVALID_DECIMALS",
            context={"decimals": decimals},
        )
    mode = resolve_rounding_mode(rounding_mode)
    quantum = Decimal(1).scaleb(-decimals)
    quantized = value.quantize(quantum, rounding=mode)
    if quantized == ZERO:
        return ZERO.quantize(quantum)
    return quantized


def dec_to_str(value: Decimal, decimals: int = 8) -> str:
    """Format a Decimal with fixed fractional digits and no negative zero."""
    q = quantize(value, decimals)
    return format(q, "f")


@dataclass(frozen=True)
class TokenAmount:
    """Exact integer token representation at protocol/venue adapter boundaries."""

    asset: str
    raw_units: int
    decimals: int

    def __post_init__(self) -> None:
        if not self.asset or not isinstance(self.asset, str):
            raise SchemaValidationError(
                "TokenAmount.asset must be a non-empty string",
                code="ERR_INVALID_TOKEN_AMOUNT",
            )
        if isinstance(self.raw_units, bool) or not isinstance(self.raw_units, int):
            raise SchemaValidationError(
                "TokenAmount.raw_units must be an exact integer",
                code="ERR_INVALID_TOKEN_AMOUNT",
                context={"raw_units": repr(self.raw_units)},
            )
        if isinstance(self.decimals, bool) or not isinstance(self.decimals, int) or not (0 <= self.decimals <= 18):
            raise SchemaValidationError(
                "TokenAmount.decimals must be an integer in [0, 18]",
                code="ERR_INVALID_TOKEN_AMOUNT",
                context={"decimals": repr(self.decimals)},
            )

    def to_decimal(self) -> Decimal:
        """Convert exact integer base units into exact Decimal without precision loss."""
        return Decimal(self.raw_units).scaleb(-self.decimals)

    @classmethod
    def from_decimal(
        cls,
        asset: str,
        amount: Decimal,
        decimals: int,
        rounding_mode: str = "ROUND_HALF_EVEN",
    ) -> "TokenAmount":
        """Convert Decimal into exact integer token base units."""
        q = quantize(amount, decimals, rounding_mode=rounding_mode)
        raw = int((q * (Decimal(10) ** decimals)).to_integral_exact())
        return cls(asset=asset, raw_units=raw, decimals=decimals)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "asset": self.asset,
            "raw_units": self.raw_units,
            "decimals": self.decimals,
            "decimal_amount": format(self.to_decimal(), "f"),
        }


def canonical_json(payload: Any) -> str:
    """Serialize a structure into deterministic canonical JSON."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def stable_hash(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest of a JSON-serializable payload."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def stable_id(prefix: str, payload: Any, length: int = 16) -> str:
    """Generate a deterministic identifier with a human-readable prefix."""
    return f"{prefix}_{stable_hash(payload)[:length]}"
