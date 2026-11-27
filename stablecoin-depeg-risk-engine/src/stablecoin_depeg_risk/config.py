"""Typed configuration loading with explicit validation and missing-config diagnostics."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

from .models import (
    AlertRule,
    ContractValidationError,
    require_exact_int,
    require_finite_float,
    require_non_empty_str,
)


@dataclass(frozen=True)
class FreshnessConfig:
    max_price_age_seconds: int
    max_pool_age_seconds: int
    max_attestation_age_days: int
    require_finalized_onchain: bool


@dataclass(frozen=True)
class ConsensusConfig:
    min_fresh_venues: int
    outlier_mad_multiplier: float
    outlier_abs_bps_floor: float
    reference_trade_usd: float


@dataclass(frozen=True)
class RiskWeights:
    deviation: float
    depth_liquidity: float
    venue_dispersion: float
    reserve_transparency: float


@dataclass(frozen=True)
class RiskThresholds:
    elevated_score: float
    warning_score: float
    critical_score: float
    deviation_critical_bps: float
    dispersion_critical_bps: float
    imbalance_critical_ratio: float
    min_healthy_depth_usd: float


@dataclass(frozen=True)
class StablecoinSpec:
    symbol: str
    peg_target_usd: Decimal
    decimals: int
    expected_venues: List[str]
    baseline_depth_usd: float


@dataclass(frozen=True)
class EngineConfig:
    schema_version: str
    config_version: str
    environment: str
    seed: int
    freshness: FreshnessConfig
    consensus: ConsensusConfig
    risk_weights: RiskWeights
    risk_thresholds: RiskThresholds
    stablecoins: Dict[str, StablecoinSpec]
    monte_carlo_trials: int
    default_horizon_days: int
    volatility_scale: float

    def get_stablecoin(self, symbol: str) -> StablecoinSpec:
        sym = symbol.upper()
        if sym not in self.stablecoins:
            raise ContractValidationError(
                "ERR_UNSUPPORTED_ASSET",
                "stablecoin",
                f"Stablecoin '{symbol}' is not registered in configuration. Supported: {sorted(self.stablecoins)}.",
            )
        return self.stablecoins[sym]

    def to_metadata_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "config_version": self.config_version,
            "environment": self.environment,
            "seed": self.seed,
            "max_price_age_seconds": self.freshness.max_price_age_seconds,
            "max_pool_age_seconds": self.freshness.max_pool_age_seconds,
            "require_finalized_onchain": self.freshness.require_finalized_onchain,
            "min_fresh_venues": self.consensus.min_fresh_venues,
            "supported_stablecoins": sorted(self.stablecoins.keys()),
        }


def _load_json_file(path: Path, label: str) -> Dict[str, Any]:
    if not path.exists():
        raise ContractValidationError(
            "ERR_MISSING_CONFIG",
            label,
            f"Configuration file not found at '{path}'.",
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ContractValidationError(
            "ERR_MISSING_CONFIG",
            label,
            f"Failed to parse JSON configuration '{path}': {exc}",
        ) from exc
    if not isinstance(raw, dict):
        raise ContractValidationError(
            "ERR_MISSING_CONFIG", label, f"Root of '{path}' must be a JSON object."
        )
    return raw


def load_engine_config(path: Path) -> EngineConfig:
    raw = _load_json_file(path, "engine_config")
    schema_version = require_non_empty_str(raw.get("schema_version"), "schema_version")
    config_version = require_non_empty_str(raw.get("config_version"), "config_version")
    environment = require_non_empty_str(raw.get("environment"), "environment")
    seed = require_exact_int(raw.get("seed"), "seed")

    f_raw = raw.get("freshness")
    if not isinstance(f_raw, dict):
        raise ContractValidationError("ERR_MISSING_CONFIG", "freshness", "Missing freshness section.")
    req_fin = f_raw.get("require_finalized_onchain")
    if not isinstance(req_fin, bool):
        raise ContractValidationError(
            "ERR_INVALID_TYPE", "freshness.require_finalized_onchain", "Must be boolean."
        )
    freshness = FreshnessConfig(
        max_price_age_seconds=require_exact_int(
            f_raw.get("max_price_age_seconds"),
            "freshness.max_price_age_seconds",
            strictly_positive=True,
        ),
        max_pool_age_seconds=require_exact_int(
            f_raw.get("max_pool_age_seconds"),
            "freshness.max_pool_age_seconds",
            strictly_positive=True,
        ),
        max_attestation_age_days=require_exact_int(
            f_raw.get("max_attestation_age_days"),
            "freshness.max_attestation_age_days",
            strictly_positive=True,
        ),
        require_finalized_onchain=req_fin,
    )

    c_raw = raw.get("consensus")
    if not isinstance(c_raw, dict):
        raise ContractValidationError("ERR_MISSING_CONFIG", "consensus", "Missing consensus section.")
    consensus = ConsensusConfig(
        min_fresh_venues=require_exact_int(
            c_raw.get("min_fresh_venues"), "consensus.min_fresh_venues", strictly_positive=True
        ),
        outlier_mad_multiplier=require_finite_float(
            c_raw.get("outlier_mad_multiplier"),
            "consensus.outlier_mad_multiplier",
            strictly_greater_than=0.0,
        ),
        outlier_abs_bps_floor=require_finite_float(
            c_raw.get("outlier_abs_bps_floor"),
            "consensus.outlier_abs_bps_floor",
            strictly_greater_than=0.0,
        ),
        reference_trade_usd=require_finite_float(
            c_raw.get("reference_trade_usd"),
            "consensus.reference_trade_usd",
            strictly_greater_than=0.0,
        ),
    )

    w_raw = raw.get("risk_weights")
    if not isinstance(w_raw, dict):
        raise ContractValidationError(
            "ERR_MISSING_CONFIG", "risk_weights", "Missing risk_weights section."
        )
    weights = RiskWeights(
        deviation=require_finite_float(w_raw.get("deviation"), "risk_weights.deviation", min_value=0.0),
        depth_liquidity=require_finite_float(
            w_raw.get("depth_liquidity"), "risk_weights.depth_liquidity", min_value=0.0
        ),
        venue_dispersion=require_finite_float(
            w_raw.get("venue_dispersion"), "risk_weights.venue_dispersion", min_value=0.0
        ),
        reserve_transparency=require_finite_float(
            w_raw.get("reserve_transparency"), "risk_weights.reserve_transparency", min_value=0.0
        ),
    )
    weight_sum = (
        weights.deviation
        + weights.depth_liquidity
        + weights.venue_dispersion
        + weights.reserve_transparency
    )
    if abs(weight_sum - 1.0) > 1e-6:
        raise ContractValidationError(
            "ERR_INCONSISTENT_STATE",
            "risk_weights",
            f"Risk weights must sum to 1.0, got {weight_sum:.6f}.",
        )

    t_raw = raw.get("risk_thresholds")
    if not isinstance(t_raw, dict):
        raise ContractValidationError(
            "ERR_MISSING_CONFIG", "risk_thresholds", "Missing risk_thresholds section."
        )
    thresholds = RiskThresholds(
        elevated_score=require_finite_float(
            t_raw.get("elevated_score"), "risk_thresholds.elevated_score", min_value=0.0, max_value=100.0
        ),
        warning_score=require_finite_float(
            t_raw.get("warning_score"), "risk_thresholds.warning_score", min_value=0.0, max_value=100.0
        ),
        critical_score=require_finite_float(
            t_raw.get("critical_score"), "risk_thresholds.critical_score", min_value=0.0, max_value=100.0
        ),
        deviation_critical_bps=require_finite_float(
            t_raw.get("deviation_critical_bps"),
            "risk_thresholds.deviation_critical_bps",
            strictly_greater_than=0.0,
        ),
        dispersion_critical_bps=require_finite_float(
            t_raw.get("dispersion_critical_bps"),
            "risk_thresholds.dispersion_critical_bps",
            strictly_greater_than=0.0,
        ),
        imbalance_critical_ratio=require_finite_float(
            t_raw.get("imbalance_critical_ratio"),
            "risk_thresholds.imbalance_critical_ratio",
            strictly_greater_than=0.5,
            max_value=1.0,
        ),
        min_healthy_depth_usd=require_finite_float(
            t_raw.get("min_healthy_depth_usd"),
            "risk_thresholds.min_healthy_depth_usd",
            strictly_greater_than=0.0,
        ),
    )

    s_raw = raw.get("stablecoins")
    if not isinstance(s_raw, dict) or not s_raw:
        raise ContractValidationError(
            "ERR_MISSING_CONFIG", "stablecoins", "At least one stablecoin must be configured."
        )
    stablecoins: Dict[str, StablecoinSpec] = {}
    for sym, spec in s_raw.items():
        if not isinstance(spec, dict):
            raise ContractValidationError(
                "ERR_INVALID_TYPE", f"stablecoins.{sym}", "Stablecoin spec must be an object."
            )
        peg_str = require_non_empty_str(spec.get("peg_target_usd"), f"stablecoins.{sym}.peg_target_usd")
        try:
            peg_target = Decimal(peg_str)
        except Exception as exc:
            raise ContractValidationError(
                "ERR_INVALID_TYPE", f"stablecoins.{sym}.peg_target_usd", f"Invalid decimal '{peg_str}'."
            ) from exc
        if peg_target <= 0:
            raise ContractValidationError(
                "ERR_NON_POSITIVE_VALUE",
                f"stablecoins.{sym}.peg_target_usd",
                "peg_target_usd must be > 0.",
            )
        expected_venues = spec.get("expected_venues")
        if not isinstance(expected_venues, list) or not expected_venues:
            raise ContractValidationError(
                "ERR_MISSING_FIELD",
                f"stablecoins.{sym}.expected_venues",
                "expected_venues must be a non-empty list.",
            )
        stablecoins[sym.upper()] = StablecoinSpec(
            symbol=sym.upper(),
            peg_target_usd=peg_target,
            decimals=require_exact_int(
                spec.get("decimals"), f"stablecoins.{sym}.decimals", min_value=0, max_value=18
            ),
            expected_venues=[require_non_empty_str(v, f"stablecoins.{sym}.expected_venues") for v in expected_venues],
            baseline_depth_usd=require_finite_float(
                spec.get("baseline_depth_usd"),
                f"stablecoins.{sym}.baseline_depth_usd",
                strictly_greater_than=0.0,
            ),
        )

    st_raw = raw.get("stress_defaults", {})
    if not isinstance(st_raw, dict):
        raise ContractValidationError(
            "ERR_INVALID_TYPE", "stress_defaults", "stress_defaults must be an object."
        )
    return EngineConfig(
        schema_version=schema_version,
        config_version=config_version,
        environment=environment,
        seed=seed,
        freshness=freshness,
        consensus=consensus,
        risk_weights=weights,
        risk_thresholds=thresholds,
        stablecoins=stablecoins,
        monte_carlo_trials=require_exact_int(
            st_raw.get("monte_carlo_trials", 200), "stress_defaults.monte_carlo_trials", min_value=1
        ),
        default_horizon_days=require_exact_int(
            st_raw.get("horizon_days", 5), "stress_defaults.horizon_days", min_value=1
        ),
        volatility_scale=require_finite_float(
            st_raw.get("volatility_scale", 0.15), "stress_defaults.volatility_scale", min_value=0.0
        ),
    )


def load_alert_rules(path: Path) -> List[AlertRule]:
    raw = _load_json_file(path, "alert_rules")
    rules_raw = raw.get("rules")
    if not isinstance(rules_raw, list) or not rules_raw:
        raise ContractValidationError(
            "ERR_MISSING_CONFIG", "rules", "Alert rules file must define a non-empty 'rules' list."
        )
    return [AlertRule.from_dict(item) for item in rules_raw]
