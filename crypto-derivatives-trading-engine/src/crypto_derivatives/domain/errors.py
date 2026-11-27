"""Structured domain error hierarchy with stable machine-readable error codes."""

from __future__ import annotations

from typing import Any, Dict, Optional


class DomainError(Exception):
    """Base error for all deterministic engine failures."""

    code: str = "ERR_DOMAIN"

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.message = message
        self.context: Dict[str, Any] = dict(context or {})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_type": self.__class__.__name__,
            "code": self.code,
            "message": self.message,
            "context": self.context,
        }


class ConfigurationError(DomainError):
    code = "ERR_CONFIGURATION"


class SchemaValidationError(DomainError):
    code = "ERR_SCHEMA_VALIDATION"


class ContractError(DomainError):
    code = "ERR_CONTRACT"


class TimestampOrderError(DomainError):
    code = "ERR_TIMESTAMP_ORDER"


class InsufficientMarginError(DomainError):
    code = "ERR_INSUFFICIENT_MARGIN"


class UnsupportedFeatureError(DomainError):
    code = "ERR_UNSUPPORTED_FEATURE"


class ReconciliationError(DomainError):
    code = "ERR_RECONCILIATION"
