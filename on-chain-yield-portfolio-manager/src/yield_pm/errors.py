"""Typed domain error hierarchy for the on-chain yield portfolio manager."""

from __future__ import annotations

from typing import Any, Dict, Optional


class YieldPMError(Exception):
    """Base exception for all domain and contract errors."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ERR_YIELD_PM",
        field: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.field = field
        self.details: Dict[str, Any] = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_type": type(self).__name__,
            "code": self.code,
            "field": self.field,
            "message": self.message,
            "details": self.details,
        }


class ValidationError(YieldPMError):
    """Raised when an input fails schema, type, bounds, or invariant validation."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ERR_VALIDATION",
        field: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message, code=code, field=field, details=details)


class OracleUnavailableError(YieldPMError):
    """Raised when a required price/rate oracle is missing, marked unavailable, or stale."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ERR_ORACLE_MISSING",
        field: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message, code=code, field=field, details=details)


class WithdrawalRestrictedError(YieldPMError):
    """Raised when a withdrawal violates pause, cooldown, liquidity, or epoch/tx limits."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ERR_WITHDRAWAL_RESTRICTED",
        field: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message, code=code, field=field, details=details)


class InfeasibleAllocationError(YieldPMError):
    """Raised when no portfolio allocation can simultaneously satisfy all active constraints."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ERR_INFEASIBLE_ALLOCATION",
        field: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message, code=code, field=field, details=details)


class UnsupportedInputError(YieldPMError):
    """Raised for unsupported schema versions, chains, venues, or finality states."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ERR_UNSUPPORTED_INPUT",
        field: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message, code=code, field=field, details=details)


class ConfigurationError(YieldPMError):
    """Raised when runtime configuration is missing, unreadable, or malformed."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ERR_MISSING_CONFIG",
        field: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message, code=code, field=field, details=details)
