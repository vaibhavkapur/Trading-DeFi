"""Strict contract, invariant, finality, and oracle validation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence

from yield_pm.errors import (
    ConfigurationError,
    InfeasibleAllocationError,
    OracleUnavailableError,
    UnsupportedInputError,
    ValidationError,
)
from yield_pm.models import (
    BPS_DENOMINATOR,
    SCHEMA_VERSION,
    AllocationConstraints,
    FinalityState,
    LendingMarketSnapshot,
    OracleQuote,
    PortfolioBalance,
    RiskScenario,
    RunConfig,
)


def parse_utc_timestamp(ts: str, field_name: str = "timestamp_utc") -> datetime:
    """Parse an ISO-8601 UTC timestamp string strictly."""
    if not isinstance(ts, str) or not ts.strip():
        raise ValidationError(
            f"{field_name} must be a non-empty ISO-8601 UTC string",
            code="ERR_INVALID_TIMESTAMP",
            field=field_name,
        )
    normalized = ts.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValidationError(
            f"Invalid ISO-8601 timestamp in {field_name}: {ts!r}",
            code="ERR_INVALID_TIMESTAMP",
            field=field_name,
        ) from exc
    if dt.tzinfo is None:
        raise ValidationError(
            f"Timestamp in {field_name} must include explicit UTC timezone (e.g. 'Z')",
            code="ERR_NAIVE_TIMESTAMP",
            field=field_name,
        )
    return dt.astimezone(timezone.utc)


def _require_non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field_name} must be an exact integer (got {type(value).__name__})",
            code="ERR_NON_INTEGER_UNIT",
            field=field_name,
            details={"value": value},
        )
    if value < 0:
        raise ValidationError(
            f"{field_name} must be non-negative (got {value})",
            code="ERR_NEGATIVE_AMOUNT",
            field=field_name,
            details={"value": value},
        )
    return value


def _require_bps(value: Any, field_name: str, *, allow_above_10000: bool = False) -> int:
    val = _require_non_negative_int(value, field_name)
    if not allow_above_10000 and val > BPS_DENOMINATOR:
        raise ValidationError(
            f"{field_name} must be within [0, {BPS_DENOMINATOR}] bps (got {val})",
            code="ERR_BPS_OUT_OF_RANGE",
            field=field_name,
            details={"value": val},
        )
    return val


def validate_schema_version(version: Any, field_name: str = "schema_version") -> None:
    if version != SCHEMA_VERSION:
        raise UnsupportedInputError(
            f"Unsupported schema_version {version!r}; expected {SCHEMA_VERSION!r}",
            code="ERR_SCHEMA_VERSION",
            field=field_name,
            details={"received": version, "supported": SCHEMA_VERSION},
        )


def validate_oracle(
    oracle: Optional[OracleQuote],
    *,
    as_of_utc: str,
    max_staleness_sec: int,
    market_id: str,
    expected_symbol: Optional[str] = None,
) -> OracleQuote:
    """Validate oracle presence, availability, positive price, symbol match, and freshness."""
    if oracle is None:
        raise OracleUnavailableError(
            f"Market {market_id!r} has no oracle quote",
            code="ERR_ORACLE_MISSING",
            field=f"markets[{market_id}].oracle",
            details={"market_id": market_id},
        )
    if not oracle.is_available:
        raise OracleUnavailableError(
            f"Oracle for market {market_id!r} is marked unavailable",
            code="ERR_ORACLE_UNAVAILABLE",
            field=f"markets[{market_id}].oracle.is_available",
            details={"market_id": market_id, "source": oracle.source},
        )
    if isinstance(oracle.price_usd_e8, bool) or not isinstance(oracle.price_usd_e8, int) or oracle.price_usd_e8 <= 0:
        raise OracleUnavailableError(
            f"Oracle price for market {market_id!r} must be a positive integer",
            code="ERR_ORACLE_INVALID_PRICE",
            field=f"markets[{market_id}].oracle.price_usd_e8",
            details={"market_id": market_id, "price_usd_e8": oracle.price_usd_e8},
        )
    if expected_symbol is not None and oracle.asset_symbol != expected_symbol:
        raise ValidationError(
            f"Oracle asset symbol {oracle.asset_symbol!r} does not match market asset {expected_symbol!r}",
            code="ERR_ASSET_MISMATCH",
            field=f"markets[{market_id}].oracle.asset_symbol",
        )
    as_of_dt = parse_utc_timestamp(as_of_utc, "as_of_utc")
    oracle_dt = parse_utc_timestamp(oracle.timestamp_utc, f"markets[{market_id}].oracle.timestamp_utc")
    age_sec = (as_of_dt - oracle_dt).total_seconds()
    effective_max = min(max_staleness_sec, oracle.max_staleness_sec)
    if age_sec > effective_max:
        raise OracleUnavailableError(
            f"Oracle for market {market_id!r} is stale ({int(age_sec)}s > {effective_max}s)",
            code="ERR_ORACLE_STALE",
            field=f"markets[{market_id}].oracle.timestamp_utc",
            details={"market_id": market_id, "age_sec": int(age_sec), "max_staleness_sec": effective_max},
        )
    if age_sec < -300:
        raise OracleUnavailableError(
            f"Oracle timestamp for market {market_id!r} is more than 300s in the future",
            code="ERR_ORACLE_FUTURE_TIMESTAMP",
            field=f"markets[{market_id}].oracle.timestamp_utc",
            details={"market_id": market_id, "age_sec": int(age_sec)},
        )
    return oracle


def validate_portfolio(portfolio: PortfolioBalance) -> None:
    """Validate portfolio integer balances, asset metadata, and position uniqueness."""
    if not portfolio.portfolio_id or not isinstance(portfolio.portfolio_id, str):
        raise ValidationError("portfolio_id must be a non-empty string", code="ERR_INVALID_ID", field="portfolio_id")
    parse_utc_timestamp(portfolio.as_of_utc, "portfolio.as_of_utc")
    _require_non_negative_int(portfolio.base_asset.decimals, "portfolio.base_asset.decimals")
    if portfolio.base_asset.decimals > 18:
        raise UnsupportedInputError(
            f"Asset decimals {portfolio.base_asset.decimals} exceeds maximum supported (18)",
            code="ERR_UNSUPPORTED_DECIMALS",
            field="portfolio.base_asset.decimals",
        )
    _require_non_negative_int(portfolio.idle_units, "portfolio.idle_units")
    seen: set[str] = set()
    for pos in portfolio.positions:
        if pos.market_id in seen:
            raise ValidationError(
                f"Duplicate position for market_id {pos.market_id!r}",
                code="ERR_DUPLICATE_POSITION",
                field="portfolio.positions",
            )
        seen.add(pos.market_id)
        _require_non_negative_int(pos.principal_units, f"positions[{pos.market_id}].principal_units")
        _require_non_negative_int(pos.accrued_yield_units, f"positions[{pos.market_id}].accrued_yield_units")
        if pos.locked_until_utc is not None:
            parse_utc_timestamp(pos.locked_until_utc, f"positions[{pos.market_id}].locked_until_utc")
    if portfolio.total_units <= 0:
        raise ValidationError(
            "Portfolio total_units must be strictly positive",
            code="ERR_EMPTY_PORTFOLIO",
            field="portfolio.total_units",
        )


def validate_market(
    market: LendingMarketSnapshot,
    *,
    portfolio: Optional[PortfolioBalance] = None,
    constraints: Optional[AllocationConstraints] = None,
    as_of_utc: Optional[str] = None,
    strict_oracle: bool = True,
) -> None:
    """Validate a single lending market snapshot against schema and domain invariants."""
    if not market.market_id:
        raise ValidationError("market_id must be non-empty", code="ERR_INVALID_ID", field="market_id")
    if not market.protocol_id:
        raise ValidationError("protocol_id must be non-empty", code="ERR_INVALID_ID", field="protocol_id")

    parse_utc_timestamp(market.chain.block_timestamp_utc, f"markets[{market.market_id}].chain.block_timestamp_utc")
    _require_non_negative_int(market.chain.chain_id, f"markets[{market.market_id}].chain.chain_id")
    _require_non_negative_int(market.chain.block_number, f"markets[{market.market_id}].chain.block_number")

    if constraints is not None and constraints.require_finalized and market.chain.finality != FinalityState.FINALIZED:
        raise UnsupportedInputError(
            f"Market {market.market_id!r} chain finality is {market.chain.finality.value!r}, "
            "but policy requires 'finalized'",
            code="ERR_FINALITY_INSUFFICIENT",
            field=f"markets[{market.market_id}].chain.finality",
            details={"market_id": market.market_id, "finality": market.chain.finality.value},
        )

    if portfolio is not None:
        if market.asset.symbol != portfolio.base_asset.symbol or market.asset.decimals != portfolio.base_asset.decimals:
            raise UnsupportedInputError(
                f"Market {market.market_id!r} asset ({market.asset.symbol}, {market.asset.decimals}d) "
                f"does not match portfolio base asset ({portfolio.base_asset.symbol}, {portfolio.base_asset.decimals}d)",
                code="ERR_ASSET_MISMATCH",
                field=f"markets[{market.market_id}].asset",
            )

    _require_bps(market.supply_apr_bps, f"markets[{market.market_id}].supply_apr_bps", allow_above_10000=True)
    _require_bps(market.reward_apr_bps, f"markets[{market.market_id}].reward_apr_bps", allow_above_10000=True)
    _require_bps(market.protocol_fee_bps, f"markets[{market.market_id}].protocol_fee_bps")
    _require_bps(market.utilization_bps, f"markets[{market.market_id}].utilization_bps")
    _require_bps(market.kink_utilization_bps, f"markets[{market.market_id}].kink_utilization_bps")
    _require_bps(market.slope1_bps, f"markets[{market.market_id}].slope1_bps", allow_above_10000=True)
    _require_bps(market.slope2_bps, f"markets[{market.market_id}].slope2_bps", allow_above_10000=True)

    _require_non_negative_int(market.total_supply_units, f"markets[{market.market_id}].total_supply_units")
    _require_non_negative_int(market.total_borrow_units, f"markets[{market.market_id}].total_borrow_units")
    _require_non_negative_int(market.reserve_units, f"markets[{market.market_id}].reserve_units")
    if market.total_borrow_units > market.total_supply_units:
        raise ValidationError(
            f"Market {market.market_id!r} total_borrow_units ({market.total_borrow_units}) exceeds "
            f"total_supply_units ({market.total_supply_units})",
            code="ERR_BORROW_EXCEEDS_SUPPLY",
            field=f"markets[{market.market_id}].total_borrow_units",
        )
    if market.supply_cap_units is not None:
        _require_non_negative_int(market.supply_cap_units, f"markets[{market.market_id}].supply_cap_units")

    _require_non_negative_int(market.entry_gas_units_quote, f"markets[{market.market_id}].entry_gas_units_quote")
    _require_non_negative_int(market.exit_gas_units_quote, f"markets[{market.market_id}].exit_gas_units_quote")
    _require_non_negative_int(market.rebalance_gas_units_quote, f"markets[{market.market_id}].rebalance_gas_units_quote")
    _require_non_negative_int(market.compound_gas_units_quote, f"markets[{market.market_id}].compound_gas_units_quote")

    _require_non_negative_int(
        market.withdrawal.available_liquidity_units,
        f"markets[{market.market_id}].withdrawal.available_liquidity_units",
    )
    if market.withdrawal.max_withdrawal_per_tx_units is not None:
        _require_non_negative_int(
            market.withdrawal.max_withdrawal_per_tx_units,
            f"markets[{market.market_id}].withdrawal.max_withdrawal_per_tx_units",
        )
    if market.withdrawal.max_withdrawal_per_epoch_units is not None:
        _require_non_negative_int(
            market.withdrawal.max_withdrawal_per_epoch_units,
            f"markets[{market.market_id}].withdrawal.max_withdrawal_per_epoch_units",
        )
    _require_non_negative_int(market.withdrawal.cooldown_sec, f"markets[{market.market_id}].withdrawal.cooldown_sec")
    _require_bps(market.withdrawal.exit_fee_bps, f"markets[{market.market_id}].withdrawal.exit_fee_bps")

    if not (1 <= market.risk.risk_tier <= 5):
        raise ValidationError(
            f"Market {market.market_id!r} risk_tier must be in 1..5 (got {market.risk.risk_tier})",
            code="ERR_RISK_TIER_RANGE",
            field=f"markets[{market.market_id}].risk.risk_tier",
        )
    _require_bps(market.risk.risk_score_bps, f"markets[{market.market_id}].risk.risk_score_bps")

    if strict_oracle:
        ref_ts = as_of_utc or (portfolio.as_of_utc if portfolio is not None else market.chain.block_timestamp_utc)
        max_staleness = constraints.max_oracle_staleness_sec if constraints is not None else 3600
        validate_oracle(
            market.oracle,
            as_of_utc=ref_ts,
            max_staleness_sec=max_staleness,
            market_id=market.market_id,
            expected_symbol=market.asset.symbol,
        )


def validate_constraints(constraints: AllocationConstraints) -> None:
    """Validate allocation constraint bounds and internal consistency."""
    _require_bps(constraints.max_protocol_weight_bps, "constraints.max_protocol_weight_bps")
    _require_bps(constraints.max_market_weight_bps, "constraints.max_market_weight_bps")
    _require_bps(constraints.min_idle_reserve_bps, "constraints.min_idle_reserve_bps")
    _require_bps(constraints.max_idle_reserve_bps, "constraints.max_idle_reserve_bps")
    _require_bps(constraints.max_pool_share_bps, "constraints.max_pool_share_bps")
    _require_bps(constraints.max_utilization_bps, "constraints.max_utilization_bps")
    _require_non_negative_int(constraints.min_allocation_units, "constraints.min_allocation_units")
    _require_non_negative_int(constraints.max_oracle_staleness_sec, "constraints.max_oracle_staleness_sec")
    if not (1 <= constraints.max_risk_tier <= 5):
        raise ValidationError(
            f"max_risk_tier must be in 1..5 (got {constraints.max_risk_tier})",
            code="ERR_RISK_TIER_RANGE",
            field="constraints.max_risk_tier",
        )
    if constraints.min_idle_reserve_bps > constraints.max_idle_reserve_bps:
        raise InfeasibleAllocationError(
            f"min_idle_reserve_bps ({constraints.min_idle_reserve_bps}) exceeds "
            f"max_idle_reserve_bps ({constraints.max_idle_reserve_bps})",
            code="ERR_INFEASIBLE_BOUNDS",
            field="constraints.min_idle_reserve_bps",
            details={
                "min_idle_reserve_bps": constraints.min_idle_reserve_bps,
                "max_idle_reserve_bps": constraints.max_idle_reserve_bps,
            },
        )


def validate_run_config(config: RunConfig) -> None:
    """Validate top-level run configuration and enforce paper-only safety guardrail."""
    validate_schema_version(config.schema_version, "config.schema_version")
    if not config.config_id:
        raise ConfigurationError("config_id must be non-empty", code="ERR_INVALID_CONFIG", field="config_id")
    if config.execution_mode != "PAPER_ONLY":
        raise ConfigurationError(
            f"Unsupported execution_mode {config.execution_mode!r}; only 'PAPER_ONLY' is permitted",
            code="ERR_LIVE_EXECUTION_FORBIDDEN",
            field="execution_mode",
            details={"received": config.execution_mode, "allowed": "PAPER_ONLY"},
        )
    if config.horizon_days <= 0:
        raise ConfigurationError("horizon_days must be > 0", code="ERR_INVALID_CONFIG", field="horizon_days")
    if config.compounding_periods_per_year <= 0:
        raise ConfigurationError(
            "compounding_periods_per_year must be > 0",
            code="ERR_INVALID_CONFIG",
            field="compounding_periods_per_year",
        )
    if config.approver_signoffs_required < 1:
        raise ConfigurationError(
            "approver_signoffs_required must be >= 1 for approval-bound paper proposals",
            code="ERR_INVALID_CONFIG",
            field="approver_signoffs_required",
        )
    validate_constraints(config.constraints)


def validate_scenario(scenario: RiskScenario) -> None:
    if not scenario.scenario_id:
        raise ValidationError("scenario_id must be non-empty", code="ERR_INVALID_ID", field="scenario_id")
    if scenario.horizon_days <= 0:
        raise ValidationError("scenario.horizon_days must be > 0", code="ERR_INVALID_HORIZON", field="horizon_days")
    _require_bps(scenario.redemption_demand_bps, "scenario.redemption_demand_bps")
    if scenario.gas_multiplier_bps <= 0:
        raise ValidationError(
            "scenario.gas_multiplier_bps must be > 0",
            code="ERR_INVALID_MULTIPLIER",
            field="gas_multiplier_bps",
        )
    for k, v in scenario.liquidity_haircuts_bps.items():
        _require_bps(v, f"scenario.liquidity_haircuts_bps[{k}]")
    for k, v in scenario.principal_loss_bps.items():
        _require_bps(v, f"scenario.principal_loss_bps[{k}]")


def validate_markets_collection(
    markets: Sequence[LendingMarketSnapshot],
    *,
    portfolio: PortfolioBalance,
    constraints: AllocationConstraints,
    strict_oracle: bool = True,
) -> None:
    if not markets:
        raise ValidationError("At least one lending market snapshot is required", code="ERR_NO_MARKETS", field="markets")
    seen_ids: set[str] = set()
    for market in markets:
        if market.market_id in seen_ids:
            raise ValidationError(
                f"Duplicate market_id {market.market_id!r}",
                code="ERR_DUPLICATE_MARKET",
                field="markets",
            )
        seen_ids.add(market.market_id)
        validate_market(
            market,
            portfolio=portfolio,
            constraints=constraints,
            as_of_utc=portfolio.as_of_utc,
            strict_oracle=strict_oracle,
        )
    known_ids = seen_ids
    for pos in portfolio.positions:
        if pos.market_id not in known_ids:
            raise ValidationError(
                f"Portfolio references unknown market_id {pos.market_id!r}",
                code="ERR_UNKNOWN_POSITION_MARKET",
                field="portfolio.positions",
                details={"market_id": pos.market_id},
            )
