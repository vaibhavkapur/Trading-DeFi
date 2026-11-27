"""Canonical domain models, exact integer boundary validators, and error types."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional


SCHEMA_VERSION = "1.0.0"
MICRO_USD_SCALE = Decimal(1_000_000)
CENTS_SCALE = Decimal(100)


class ContractValidationError(ValueError):
    """Structured contract/input validation error with machine-readable code."""

    def __init__(self, error_code: str, field: str, message: str) -> None:
        self.error_code = error_code
        self.field = field
        self.message = message
        super().__init__(f"[{error_code}] {field}: {message}")

    def to_dict(self) -> Dict[str, str]:
        return {
            "error_code": self.error_code,
            "field": self.field,
            "message": self.message,
        }


class VenueType(str, Enum):
    CEX = "cex"
    DEX = "dex"
    ORACLE = "oracle"


class ChainFinality(str, Enum):
    FINALIZED = "finalized"
    SAFE = "safe"
    UNCONFIRMED = "unconfirmed"
    REORGED = "reorged"


class ObservationStatus(str, Enum):
    FRESH = "FRESH"
    STALE = "STALE"
    UNFINALIZED = "UNFINALIZED"
    MANIPULATED_OUTLIER = "MANIPULATED_OUTLIER"


class RiskRegime(str, Enum):
    NORMAL = "NORMAL"
    ELEVATED = "ELEVATED"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"
    DEGRADED_DATA = "DEGRADED_DATA"


class AlertSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


def require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractValidationError("ERR_MISSING_FIELD", field_name, "Must be a non-empty string.")
    return value.strip()


def require_exact_int(
    value: Any,
    field_name: str,
    *,
    min_value: Optional[int] = None,
    max_value: Optional[int] = None,
    strictly_positive: bool = False,
) -> int:
    """Validate exact integer boundary units (explicitly rejecting bool and float)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractValidationError(
            "ERR_INVALID_TYPE",
            field_name,
            f"Expected exact int, got {type(value).__name__}.",
        )
    if strictly_positive and value <= 0:
        raise ContractValidationError(
            "ERR_NON_POSITIVE_VALUE",
            field_name,
            f"Must be > 0, got {value}.",
        )
    if min_value is not None and value < min_value:
        code = "ERR_NEGATIVE_VALUE" if min_value == 0 else "ERR_OUT_OF_RANGE"
        raise ContractValidationError(code, field_name, f"Must be >= {min_value}, got {value}.")
    if max_value is not None and value > max_value:
        raise ContractValidationError(
            "ERR_OUT_OF_RANGE", field_name, f"Must be <= {max_value}, got {value}."
        )
    return value


def require_finite_float(
    value: Any,
    field_name: str,
    *,
    min_value: Optional[float] = None,
    max_value: Optional[float] = None,
    strictly_greater_than: Optional[float] = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractValidationError(
            "ERR_INVALID_TYPE", field_name, f"Expected numeric value, got {type(value).__name__}."
        )
    fval = float(value)
    if fval != fval or fval in (float("inf"), float("-inf")):
        raise ContractValidationError("ERR_OUT_OF_RANGE", field_name, "Value must be finite.")
    if strictly_greater_than is not None and fval <= strictly_greater_than:
        raise ContractValidationError(
            "ERR_OUT_OF_RANGE", field_name, f"Must be > {strictly_greater_than}, got {fval}."
        )
    if min_value is not None and fval < min_value:
        code = "ERR_NEGATIVE_VALUE" if min_value == 0.0 else "ERR_OUT_OF_RANGE"
        raise ContractValidationError(code, field_name, f"Must be >= {min_value}, got {fval}.")
    if max_value is not None and fval > max_value:
        raise ContractValidationError(
            "ERR_OUT_OF_RANGE", field_name, f"Must be <= {max_value}, got {fval}."
        )
    return fval


def parse_utc_timestamp(value: Any, field_name: str) -> datetime:
    """Parse ISO-8601 UTC timestamp string; reject naive timestamps."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ContractValidationError(
                "ERR_INVALID_TIMESTAMP", field_name, "Timestamp must be timezone-aware UTC."
            )
        return value.astimezone(timezone.utc)
    if not isinstance(value, str) or not value.strip():
        raise ContractValidationError(
            "ERR_INVALID_TIMESTAMP", field_name, "Timestamp must be a non-empty ISO-8601 string."
        )
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ContractValidationError(
            "ERR_INVALID_TIMESTAMP", field_name, f"Malformed ISO-8601 timestamp '{value}'."
        ) from exc
    if dt.tzinfo is None:
        raise ContractValidationError(
            "ERR_INVALID_TIMESTAMP",
            field_name,
            f"Timestamp '{value}' is timezone-naive; explicit UTC offset or 'Z' required.",
        )
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def deterministic_id(prefix: str, payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def _serialize_value(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return format_utc_timestamp(obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, dict):
        return {k: _serialize_value(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_serialize_value(v) for v in obj]
    if hasattr(obj, "__dataclass_fields__"):
        return {k: _serialize_value(v) for k, v in asdict(obj).items()}
    return obj


@dataclass(frozen=True)
class RawPriceObservation:
    observation_id: str
    stablecoin: str
    venue: str
    venue_type: VenueType
    price_micro_usd: int
    quote_depth_usd_cents: int
    source_timestamp: datetime
    ingest_timestamp: datetime
    chain_id: str
    finality: ChainFinality
    block_number: Optional[int] = None

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RawPriceObservation":
        if not isinstance(data, dict):
            raise ContractValidationError("ERR_INVALID_TYPE", "price", "Price item must be a dict.")
        obs_id = require_non_empty_str(data.get("observation_id"), "observation_id")
        stablecoin = require_non_empty_str(data.get("stablecoin"), "stablecoin").upper()
        venue = require_non_empty_str(data.get("venue"), "venue")
        raw_vt = data.get("venue_type")
        try:
            venue_type = VenueType(raw_vt)
        except Exception as exc:
            raise ContractValidationError(
                "ERR_INVALID_ENUM", "venue_type", f"Unsupported venue_type '{raw_vt}'."
            ) from exc
        price_micro = require_exact_int(
            data.get("price_micro_usd"), "price_micro_usd", strictly_positive=True
        )
        depth_cents = require_exact_int(
            data.get("quote_depth_usd_cents"), "quote_depth_usd_cents", min_value=0
        )
        src_ts = parse_utc_timestamp(data.get("source_timestamp"), "source_timestamp")
        ing_ts = parse_utc_timestamp(data.get("ingest_timestamp"), "ingest_timestamp")
        if (ing_ts - src_ts).total_seconds() < -5.0:
            raise ContractValidationError(
                "ERR_INCONSISTENT_STATE",
                "ingest_timestamp",
                "ingest_timestamp precedes source_timestamp beyond 5s skew tolerance.",
            )
        chain_id = require_non_empty_str(data.get("chain_id"), "chain_id")
        raw_fin = data.get("finality")
        try:
            finality = ChainFinality(raw_fin)
        except Exception as exc:
            raise ContractValidationError(
                "ERR_INVALID_ENUM", "finality", f"Unsupported finality '{raw_fin}'."
            ) from exc
        block_number = data.get("block_number")
        if chain_id == "offchain":
            if block_number is not None:
                raise ContractValidationError(
                    "ERR_INCONSISTENT_STATE",
                    "block_number",
                    "Off-chain observation must have null block_number.",
                )
        else:
            if block_number is None:
                raise ContractValidationError(
                    "ERR_INCONSISTENT_STATE",
                    "block_number",
                    "On-chain observation requires non-negative integer block_number.",
                )
            block_number = require_exact_int(block_number, "block_number", min_value=0)
        return cls(
            observation_id=obs_id,
            stablecoin=stablecoin,
            venue=venue,
            venue_type=venue_type,
            price_micro_usd=price_micro,
            quote_depth_usd_cents=depth_cents,
            source_timestamp=src_ts,
            ingest_timestamp=ing_ts,
            chain_id=chain_id,
            finality=finality,
            block_number=block_number,
        )


@dataclass(frozen=True)
class NormalizedPriceObservation:
    observation_id: str
    stablecoin: str
    venue: str
    venue_type: VenueType
    price_usd: Decimal
    price_micro_usd: int
    quote_depth_usd: Decimal
    source_timestamp: datetime
    ingest_timestamp: datetime
    age_seconds: float
    chain_id: str
    finality: ChainFinality
    block_number: Optional[int]
    status: ObservationStatus
    rejection_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)


@dataclass(frozen=True)
class RawPoolDepthObservation:
    observation_id: str
    stablecoin: str
    venue: str
    pool_id: str
    stablecoin_decimals: int
    counter_decimals: int
    stablecoin_reserve_units: int
    counter_reserve_units: int
    usable_depth_2pct_usd_cents: int
    source_timestamp: datetime
    chain_id: str
    finality: ChainFinality
    block_number: Optional[int] = None

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RawPoolDepthObservation":
        if not isinstance(data, dict):
            raise ContractValidationError("ERR_INVALID_TYPE", "pool", "Pool item must be a dict.")
        obs_id = require_non_empty_str(data.get("observation_id"), "observation_id")
        stablecoin = require_non_empty_str(data.get("stablecoin"), "stablecoin").upper()
        venue = require_non_empty_str(data.get("venue"), "venue")
        pool_id = require_non_empty_str(data.get("pool_id"), "pool_id")
        s_dec = require_exact_int(
            data.get("stablecoin_decimals"), "stablecoin_decimals", min_value=0, max_value=18
        )
        c_dec = require_exact_int(
            data.get("counter_decimals"), "counter_decimals", min_value=0, max_value=18
        )
        s_res = require_exact_int(
            data.get("stablecoin_reserve_units"), "stablecoin_reserve_units", min_value=0
        )
        c_res = require_exact_int(
            data.get("counter_reserve_units"), "counter_reserve_units", min_value=0
        )
        depth_cents = require_exact_int(
            data.get("usable_depth_2pct_usd_cents"), "usable_depth_2pct_usd_cents", min_value=0
        )
        src_ts = parse_utc_timestamp(data.get("source_timestamp"), "source_timestamp")
        chain_id = require_non_empty_str(data.get("chain_id"), "chain_id")
        raw_fin = data.get("finality")
        try:
            finality = ChainFinality(raw_fin)
        except Exception as exc:
            raise ContractValidationError(
                "ERR_INVALID_ENUM", "finality", f"Unsupported finality '{raw_fin}'."
            ) from exc
        block_number = data.get("block_number")
        if chain_id != "offchain":
            if block_number is None:
                raise ContractValidationError(
                    "ERR_INCONSISTENT_STATE",
                    "block_number",
                    "On-chain pool observation requires non-negative block_number.",
                )
            block_number = require_exact_int(block_number, "block_number", min_value=0)
        return cls(
            observation_id=obs_id,
            stablecoin=stablecoin,
            venue=venue,
            pool_id=pool_id,
            stablecoin_decimals=s_dec,
            counter_decimals=c_dec,
            stablecoin_reserve_units=s_res,
            counter_reserve_units=c_res,
            usable_depth_2pct_usd_cents=depth_cents,
            source_timestamp=src_ts,
            chain_id=chain_id,
            finality=finality,
            block_number=block_number,
        )


@dataclass(frozen=True)
class NormalizedPoolDepthObservation:
    observation_id: str
    stablecoin: str
    venue: str
    pool_id: str
    stablecoin_reserve: Decimal
    counter_reserve: Decimal
    usable_depth_2pct_usd: Decimal
    imbalance_ratio: float
    source_timestamp: datetime
    age_seconds: float
    chain_id: str
    finality: ChainFinality
    block_number: Optional[int]
    status: ObservationStatus
    rejection_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)


@dataclass(frozen=True)
class RawReserveAttestation:
    attestation_id: str
    stablecoin: str
    issuer: str
    auditor: str
    report_timestamp: datetime
    published_timestamp: datetime
    token_decimals: int
    circulating_supply_units: int
    attested_reserves_usd_cents: int
    liquid_reserves_usd_cents: int
    scope_note: str

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RawReserveAttestation":
        if not isinstance(data, dict):
            raise ContractValidationError(
                "ERR_INVALID_TYPE", "attestation", "Attestation must be a dict."
            )
        att_id = require_non_empty_str(data.get("attestation_id"), "attestation_id")
        stablecoin = require_non_empty_str(data.get("stablecoin"), "stablecoin").upper()
        issuer = require_non_empty_str(data.get("issuer"), "issuer")
        auditor = require_non_empty_str(data.get("auditor"), "auditor")
        rep_ts = parse_utc_timestamp(data.get("report_timestamp"), "report_timestamp")
        pub_ts = parse_utc_timestamp(data.get("published_timestamp"), "published_timestamp")
        if pub_ts < rep_ts:
            raise ContractValidationError(
                "ERR_INCONSISTENT_STATE",
                "published_timestamp",
                "published_timestamp cannot precede report_timestamp.",
            )
        decimals = require_exact_int(
            data.get("token_decimals"), "token_decimals", min_value=0, max_value=18
        )
        supply = require_exact_int(
            data.get("circulating_supply_units"),
            "circulating_supply_units",
            strictly_positive=True,
        )
        reserves = require_exact_int(
            data.get("attested_reserves_usd_cents"), "attested_reserves_usd_cents", min_value=0
        )
        liquid = require_exact_int(
            data.get("liquid_reserves_usd_cents"), "liquid_reserves_usd_cents", min_value=0
        )
        if liquid > reserves:
            raise ContractValidationError(
                "ERR_INCONSISTENT_STATE",
                "liquid_reserves_usd_cents",
                "liquid_reserves_usd_cents cannot exceed attested_reserves_usd_cents.",
            )
        scope_note = require_non_empty_str(data.get("scope_note"), "scope_note")
        return cls(
            attestation_id=att_id,
            stablecoin=stablecoin,
            issuer=issuer,
            auditor=auditor,
            report_timestamp=rep_ts,
            published_timestamp=pub_ts,
            token_decimals=decimals,
            circulating_supply_units=supply,
            attested_reserves_usd_cents=reserves,
            liquid_reserves_usd_cents=liquid,
            scope_note=scope_note,
        )


@dataclass(frozen=True)
class NormalizedReserveAttestation:
    attestation_id: str
    stablecoin: str
    issuer: str
    auditor: str
    report_timestamp: datetime
    published_timestamp: datetime
    circulating_supply_tokens: Decimal
    attested_reserves_usd: Decimal
    liquid_reserves_usd: Decimal
    backing_ratio: float
    liquid_reserve_ratio: float
    attestation_age_days: float
    is_stale: bool
    scope_note: str

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)


@dataclass(frozen=True)
class RiskIndicatorSnapshot:
    snapshot_id: str
    schema_version: str
    window_id: str
    stablecoin: str
    evaluation_timestamp: datetime
    latest_source_timestamp: Optional[datetime]
    quorum_met: bool
    consensus_price_usd: Optional[float]
    median_price_usd: Optional[float]
    peg_deviation_bps: Optional[float]
    abs_peg_deviation_bps: Optional[float]
    median_deviation_bps: Optional[float]
    venue_spread_bps: Optional[float]
    venue_mad_bps: Optional[float]
    fresh_venue_count: int
    expected_venue_count: int
    missing_venues: List[str]
    stale_venues: List[str]
    quarantined_venues: List[str]
    unfinalized_venues: List[str]
    venue_coverage_ratio: float
    aggregate_depth_usd: float
    depth_drawdown_pct: float
    max_pool_imbalance_ratio: float
    slippage_proxy_bps: Optional[float]
    backing_ratio: Optional[float]
    liquid_reserve_ratio: Optional[float]
    attestation_age_days: Optional[float]
    attestation_caveat: str
    deviation_score: float
    depth_liquidity_score: float
    dispersion_score: float
    reserve_transparency_score: float
    composite_risk_score: float
    risk_regime: RiskRegime
    evidence_refs: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)


@dataclass(frozen=True)
class AlertRule:
    rule_id: str
    description: str
    metric: str
    operator: str
    threshold: float
    min_consecutive_windows: int
    severity: AlertSeverity
    cooldown_windows: int = 0

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AlertRule":
        rule_id = require_non_empty_str(data.get("rule_id"), "rule_id")
        description = require_non_empty_str(data.get("description"), "description")
        metric = require_non_empty_str(data.get("metric"), "metric")
        operator = require_non_empty_str(data.get("operator"), "operator")
        if operator not in (">=", ">", "<=", "<", "=="):
            raise ContractValidationError(
                "ERR_INVALID_ENUM", "operator", f"Unsupported operator '{operator}'."
            )
        threshold = require_finite_float(data.get("threshold"), "threshold")
        min_cons = require_exact_int(
            data.get("min_consecutive_windows"), "min_consecutive_windows", strictly_positive=True
        )
        raw_sev = data.get("severity")
        try:
            severity = AlertSeverity(raw_sev)
        except Exception as exc:
            raise ContractValidationError(
                "ERR_INVALID_ENUM", "severity", f"Unsupported severity '{raw_sev}'."
            ) from exc
        cooldown = require_exact_int(data.get("cooldown_windows", 0), "cooldown_windows", min_value=0)
        return cls(
            rule_id=rule_id,
            description=description,
            metric=metric,
            operator=operator,
            threshold=threshold,
            min_consecutive_windows=min_cons,
            severity=severity,
            cooldown_windows=cooldown,
        )


@dataclass(frozen=True)
class RiskAlert:
    alert_id: str
    rule_id: str
    severity: AlertSeverity
    stablecoin: str
    window_id: str
    source_timestamp: str
    evaluation_timestamp: str
    metric: str
    observed_value: float
    threshold: float
    consecutive_windows: int
    message: str
    evidence: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)


@dataclass(frozen=True)
class SuppressedAlertEvent:
    rule_id: str
    stablecoin: str
    window_id: str
    evaluation_timestamp: str
    observed_value: float
    threshold: float
    consecutive_windows: int
    required_windows: int
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)


@dataclass(frozen=True)
class RedemptionProfile:
    stablecoin: str
    circulating_supply_usd: float
    liquid_reserves_usd: float
    illiquid_reserves_usd: float
    daily_redemption_capacity_usd: float
    secondary_market_depth_usd: float
    settlement_latency_hours: float
    redemption_fee_bps: float
    fire_sale_haircut_bps: float
    panic_multiplier: float

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RedemptionProfile":
        return cls(
            stablecoin=require_non_empty_str(data.get("stablecoin"), "stablecoin").upper(),
            circulating_supply_usd=require_finite_float(
                data.get("circulating_supply_usd"), "circulating_supply_usd", strictly_greater_than=0.0
            ),
            liquid_reserves_usd=require_finite_float(
                data.get("liquid_reserves_usd"), "liquid_reserves_usd", min_value=0.0
            ),
            illiquid_reserves_usd=require_finite_float(
                data.get("illiquid_reserves_usd"), "illiquid_reserves_usd", min_value=0.0
            ),
            daily_redemption_capacity_usd=require_finite_float(
                data.get("daily_redemption_capacity_usd"),
                "daily_redemption_capacity_usd",
                min_value=0.0,
            ),
            secondary_market_depth_usd=require_finite_float(
                data.get("secondary_market_depth_usd"),
                "secondary_market_depth_usd",
                strictly_greater_than=0.0,
            ),
            settlement_latency_hours=require_finite_float(
                data.get("settlement_latency_hours"), "settlement_latency_hours", min_value=0.0
            ),
            redemption_fee_bps=require_finite_float(
                data.get("redemption_fee_bps"), "redemption_fee_bps", min_value=0.0
            ),
            fire_sale_haircut_bps=require_finite_float(
                data.get("fire_sale_haircut_bps"), "fire_sale_haircut_bps", min_value=0.0
            ),
            panic_multiplier=require_finite_float(
                data.get("panic_multiplier"), "panic_multiplier", min_value=1.0
            ),
        )


@dataclass(frozen=True)
class RedemptionStressRequest:
    scenario_id: str
    name: str
    stablecoin: str
    redemption_wave_pct: float
    horizon_days: int
    banking_rail_impairment_pct: float
    secondary_liquidity_shrink_pct: float
    seed: int
    monte_carlo_trials: int = 200

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RedemptionStressRequest":
        return cls(
            scenario_id=require_non_empty_str(data.get("scenario_id"), "scenario_id"),
            name=require_non_empty_str(data.get("name", data.get("scenario_id")), "name"),
            stablecoin=require_non_empty_str(data.get("stablecoin"), "stablecoin").upper(),
            redemption_wave_pct=require_finite_float(
                data.get("redemption_wave_pct"),
                "redemption_wave_pct",
                strictly_greater_than=0.0,
                max_value=1.0,
            ),
            horizon_days=require_exact_int(
                data.get("horizon_days"), "horizon_days", min_value=1, max_value=365
            ),
            banking_rail_impairment_pct=require_finite_float(
                data.get("banking_rail_impairment_pct"),
                "banking_rail_impairment_pct",
                min_value=0.0,
                max_value=1.0,
            ),
            secondary_liquidity_shrink_pct=require_finite_float(
                data.get("secondary_liquidity_shrink_pct"),
                "secondary_liquidity_shrink_pct",
                min_value=0.0,
                max_value=0.99,
            ),
            seed=require_exact_int(data.get("seed"), "seed"),
            monte_carlo_trials=require_exact_int(
                data.get("monte_carlo_trials", 200),
                "monte_carlo_trials",
                min_value=1,
                max_value=50_000,
            ),
        )


@dataclass(frozen=True)
class ContagionImpact:
    target_stablecoin: str
    exposure_weight: float
    projected_depeg_bps: float
    projected_price_usd: float

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)


@dataclass(frozen=True)
class RedemptionStressResult:
    result_id: str
    scenario_id: str
    name: str
    stablecoin: str
    seed: int
    monte_carlo_trials: int
    horizon_days: int
    total_redemption_demand_usd: float
    effective_primary_capacity_usd: float
    liquid_reserve_shortfall_usd: float
    queue_overflow_to_secondary_usd: float
    deterministic_depeg_bps: float
    deterministic_stressed_price_usd: float
    mc_mean_depeg_bps: float
    mc_p95_depeg_bps: float
    mc_p99_depeg_bps: float
    mc_max_depeg_bps: float
    reserve_exhaustion_day: Optional[int]
    contagion_impacts: List[ContagionImpact]
    boundary_flags: List[str]
    assumptions_note: str

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)


@dataclass(frozen=True)
class BacktestWindowResult:
    window_id: str
    evaluation_timestamp: str
    ground_truth_depeg: bool
    alert_triggered: bool
    triggered_rule_ids: List[str]
    abs_peg_deviation_bps: Optional[float]
    risk_regime: str
    classification: str  # TP, FP, TN, FN
    regime_note: str

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)


@dataclass(frozen=True)
class BacktestReport:
    report_id: str
    fixture_id: str
    total_windows: int
    true_positives: int
    false_positives: int
    true_negatives: int
    false_negatives: int
    precision: float
    recall: float
    f1_score: float
    false_alert_rate: float
    false_discovery_rate: float
    suppressed_transient_count: int
    window_results: List[BacktestWindowResult]

    def to_dict(self) -> Dict[str, Any]:
        return _serialize_value(self)
