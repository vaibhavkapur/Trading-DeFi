"""Structured exception hierarchy for the CEX-DEX execution simulator."""

from __future__ import annotations

from typing import Any, Dict, Optional


class SimError(Exception):
    """Base error with machine-readable code and structured context."""

    code: str = "SIM_ERROR"

    def __init__(self, message: str, *, code: Optional[str] = None, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.message = message
        self.details: Dict[str, Any] = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_code": self.code,
            "message": self.message,
            "details": self.details,
        }


class ConfigError(SimError):
    """Missing, malformed, or incompatible simulation configuration."""

    code = "CONFIG_ERROR"


class SchemaValidationError(SimError):
    """Input fixture or contract payload fails schema validation."""

    code = "SCHEMA_VALIDATION_ERROR"


class DecimalMismatchError(SimError):
    """Token decimal metadata conflicts across venues, quotes, or pools."""

    code = "DECIMAL_MISMATCH"


class InsufficientInventoryError(SimError):
    """Requested reservation or debit would cause negative available inventory."""

    code = "INSUFFICIENT_INVENTORY"


class InsufficientLiquidityError(SimError):
    """Venue order book or AMM pool lacks capacity to satisfy the order."""

    code = "INSUFFICIENT_LIQUIDITY"


class StaleQuoteError(SimError):
    """Venue quote age exceeds configured quote_max_age_ms."""

    code = "STALE_QUOTE"


class UnsupportedInputError(SimError):
    """Unsupported venue type, side, order type, or schema version."""

    code = "UNSUPPORTED_INPUT"
