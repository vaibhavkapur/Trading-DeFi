"""Domain, validation, configuration, and adapter errors with stable error codes."""

from __future__ import annotations

from typing import Any, Dict, Optional


class AMMEngineError(Exception):
    """Base error for all AMM Liquidity Management Engine failures."""

    code: str = "AMM_ENGINE_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_code": self.code,
            "message": self.message,
            "details": self.details,
        }


class AMMValidationError(AMMEngineError):
    """Raised when inputs violate canonical schema or domain constraints."""

    code = "AMM_VALIDATION_ERROR"


class AMMConfigError(AMMEngineError):
    """Raised when configuration files are missing, unreadable, or invalid."""

    code = "AMM_CONFIG_ERROR"


class AMMStateError(AMMEngineError):
    """Raised when a pool or position state transition violates an invariant."""

    code = "AMM_STATE_ERROR"


class AMMUnsupportedError(AMMEngineError):
    """Raised explicitly for unsupported chains, venues, policies, or operations."""

    code = "AMM_UNSUPPORTED_ERROR"
