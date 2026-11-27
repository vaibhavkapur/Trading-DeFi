"""Versioned engine configuration loading and strict validation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Union

from .errors import ConfigurationError
from .precision import ZERO, parse_decimal, resolve_rounding_mode, stable_hash

SUPPORTED_CONFIG_SCHEMA = "1.0.0"
SUPPORTED_FUNDING_BASES = {"mark", "index"}


@dataclass(frozen=True)
class PrecisionConfig:
    quote_decimals: int = 8
    settlement_decimals: int = 6
    rate_decimals: int = 10
    rounding_mode: str = "ROUND_HALF_EVEN"

    def validate(self) -> None:
        for name, val in (
            ("quote_decimals", self.quote_decimals),
            ("settlement_decimals", self.settlement_decimals),
            ("rate_decimals", self.rate_decimals),
        ):
            if isinstance(val, bool) or not isinstance(val, int) or not (0 <= val <= 18):
                raise ConfigurationError(
                    f"{name} must be an integer in [0, 18], got {val!r}",
                    code="ERR_INVALID_PRECISION",
                )
        if self.quote_decimals < self.settlement_decimals:
            raise ConfigurationError(
                "quote_decimals must be >= settlement_decimals to avoid deposit truncation",
                code="ERR_INVALID_PRECISION",
                context={
                    "quote_decimals": self.quote_decimals,
                    "settlement_decimals": self.settlement_decimals,
                },
            )
        resolve_rounding_mode(self.rounding_mode)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "quote_decimals": self.quote_decimals,
            "settlement_decimals": self.settlement_decimals,
            "rate_decimals": self.rate_decimals,
            "rounding_mode": self.rounding_mode,
        }


@dataclass(frozen=True)
class PolicyConfig:
    funding_price_basis: str = "mark"
    require_finalized_collateral: bool = True
    enforce_strict_funding_schedule: bool = True
    enforce_monotonic_timestamps: bool = True
    margin_warning_factor: Decimal = Decimal("1.25")
    absorb_bad_debt_via_insurance: bool = True
    reconciliation_tolerance: Decimal = Decimal("0.00000000")

    def validate(self) -> None:
        if self.funding_price_basis not in SUPPORTED_FUNDING_BASES:
            raise ConfigurationError(
                f"Unsupported funding_price_basis '{self.funding_price_basis}'. "
                f"Supported: {sorted(SUPPORTED_FUNDING_BASES)}",
                code="ERR_INVALID_POLICY",
            )
        if self.margin_warning_factor <= Decimal("1"):
            raise ConfigurationError(
                "margin_warning_factor must be > 1",
                code="ERR_INVALID_POLICY",
                context={"margin_warning_factor": str(self.margin_warning_factor)},
            )
        if self.reconciliation_tolerance < ZERO:
            raise ConfigurationError(
                "reconciliation_tolerance must be >= 0",
                code="ERR_INVALID_POLICY",
                context={"reconciliation_tolerance": str(self.reconciliation_tolerance)},
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "funding_price_basis": self.funding_price_basis,
            "require_finalized_collateral": self.require_finalized_collateral,
            "enforce_strict_funding_schedule": self.enforce_strict_funding_schedule,
            "enforce_monotonic_timestamps": self.enforce_monotonic_timestamps,
            "margin_warning_factor": str(self.margin_warning_factor),
            "absorb_bad_debt_via_insurance": self.absorb_bad_debt_via_insurance,
            "reconciliation_tolerance": str(self.reconciliation_tolerance),
        }


@dataclass(frozen=True)
class SimulationConfig:
    seed: int = 42
    sqlite_path: str = ":memory:"

    def validate(self) -> None:
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ConfigurationError(
                f"simulation.seed must be an integer, got {self.seed!r}",
                code="ERR_INVALID_SIMULATION_CONFIG",
            )
        if not isinstance(self.sqlite_path, str) or not self.sqlite_path:
            raise ConfigurationError(
                "simulation.sqlite_path must be a non-empty string",
                code="ERR_INVALID_SIMULATION_CONFIG",
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seed": self.seed,
            "sqlite_path": self.sqlite_path,
        }


@dataclass(frozen=True)
class EngineConfig:
    schema_version: str = SUPPORTED_CONFIG_SCHEMA
    config_name: str = "default"
    precision: PrecisionConfig = PrecisionConfig()
    policy: PolicyConfig = PolicyConfig()
    simulation: SimulationConfig = SimulationConfig()

    def validate(self) -> None:
        if self.schema_version != SUPPORTED_CONFIG_SCHEMA:
            raise ConfigurationError(
                f"Unsupported config schema_version '{self.schema_version}'; expected '{SUPPORTED_CONFIG_SCHEMA}'",
                code="ERR_UNSUPPORTED_SCHEMA",
            )
        self.precision.validate()
        self.policy.validate()
        self.simulation.validate()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "config_name": self.config_name,
            "precision": self.precision.to_dict(),
            "policy": self.policy.to_dict(),
            "simulation": self.simulation.to_dict(),
        }

    def config_hash(self) -> str:
        return stable_hash(self.to_dict())

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "EngineConfig":
        if not isinstance(raw, dict):
            raise ConfigurationError("Configuration payload must be a JSON object", code="ERR_INVALID_CONFIG")
        try:
            precision_raw = raw.get("precision", {})
            policy_raw = raw.get("policy", {})
            sim_raw = raw.get("simulation", {})

            precision = PrecisionConfig(
                quote_decimals=precision_raw.get("quote_decimals", 8),
                settlement_decimals=precision_raw.get("settlement_decimals", 6),
                rate_decimals=precision_raw.get("rate_decimals", 10),
                rounding_mode=precision_raw.get("rounding_mode", "ROUND_HALF_EVEN"),
            )
            policy = PolicyConfig(
                funding_price_basis=policy_raw.get("funding_price_basis", "mark"),
                require_finalized_collateral=bool(policy_raw.get("require_finalized_collateral", True)),
                enforce_strict_funding_schedule=bool(policy_raw.get("enforce_strict_funding_schedule", True)),
                enforce_monotonic_timestamps=bool(policy_raw.get("enforce_monotonic_timestamps", True)),
                margin_warning_factor=parse_decimal(
                    policy_raw.get("margin_warning_factor", "1.25"),
                    "policy.margin_warning_factor",
                ),
                absorb_bad_debt_via_insurance=bool(policy_raw.get("absorb_bad_debt_via_insurance", True)),
                reconciliation_tolerance=parse_decimal(
                    policy_raw.get("reconciliation_tolerance", "0.00000000"),
                    "policy.reconciliation_tolerance",
                ),
            )
            simulation = SimulationConfig(
                seed=sim_raw.get("seed", 42),
                sqlite_path=sim_raw.get("sqlite_path", ":memory:"),
            )
            cfg = cls(
                schema_version=str(raw.get("schema_version", "")),
                config_name=str(raw.get("config_name", "unnamed")),
                precision=precision,
                policy=policy,
                simulation=simulation,
            )
        except ConfigurationError:
            raise
        except Exception as exc:
            raise ConfigurationError(
                f"Failed to parse configuration: {exc}",
                code="ERR_CONFIG_PARSE",
            ) from exc

        cfg.validate()
        return cfg


def load_config(path: Union[str, Path]) -> EngineConfig:
    """Load and validate an EngineConfig from a JSON file."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise ConfigurationError(
            f"Configuration file not found: {cfg_path}",
            code="ERR_CONFIG_NOT_FOUND",
            context={"path": str(cfg_path)},
        )
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigurationError(
            f"Invalid JSON in configuration file {cfg_path}: {exc}",
            code="ERR_CONFIG_INVALID_JSON",
            context={"path": str(cfg_path)},
        ) from exc
    return EngineConfig.from_dict(raw)
