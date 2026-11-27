"""Pure domain mathematics for net yield, compounding, gas, rate shocks, and withdrawal limits.

Zero I/O: all inputs are canonical immutable models with exact integer token units.
Rounding policy:
  - Gross yield token units: ROUND_FLOOR (never overstate yield)
  - Protocol fees and gas token units: ROUND_CEILING (never understate costs)
  - Annualized APY in bps: ROUND_HALF_EVEN
"""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, localcontext
from typing import List, Optional, Tuple

from yield_pm.errors import OracleUnavailableError, ValidationError, WithdrawalRestrictedError
from yield_pm.models import (
    BPS_DENOMINATOR,
    LendingMarketSnapshot,
    MarketYieldBreakdown,
)
from yield_pm.validation import parse_utc_timestamp, validate_oracle

DAYS_PER_YEAR = Decimal(365)
BPS_DEC = Decimal(BPS_DENOMINATOR)


def _kinked_borrow_apr_bps(
    utilization_bps: int,
    kink_bps: int,
    slope1_bps: int,
    slope2_bps: int,
) -> Decimal:
    u = Decimal(max(0, min(BPS_DENOMINATOR, utilization_bps)))
    k = Decimal(max(1, min(BPS_DENOMINATOR - 1, kink_bps)))
    s1 = Decimal(slope1_bps)
    s2 = Decimal(slope2_bps)
    if u <= k:
        return (u / k) * s1
    excess = (u - k) / (BPS_DEC - k)
    return s1 + excess * s2


def compute_shocked_apr_bps(
    market: LendingMarketSnapshot,
    *,
    rate_shock_bps: int = 0,
    utilization_shock_bps: int = 0,
) -> Tuple[int, int]:
    """Return (effective_supply_apr_bps, effective_utilization_bps) under rate and utilization shocks.

    Uses the market's kinked rate curve delta for utilization moves plus any additive rate shock.
    Supply APR is floored at 0 bps (principal losses are modeled separately).
    """
    base_u = market.utilization_bps
    new_u = max(0, min(BPS_DENOMINATOR, base_u + utilization_shock_bps))

    curve_delta_bps = Decimal(0)
    if new_u != base_u:
        with localcontext() as ctx:
            ctx.prec = 34
            old_borrow = _kinked_borrow_apr_bps(
                base_u, market.kink_utilization_bps, market.slope1_bps, market.slope2_bps
            )
            new_borrow = _kinked_borrow_apr_bps(
                new_u, market.kink_utilization_bps, market.slope1_bps, market.slope2_bps
            )
            net_factor = Decimal(BPS_DENOMINATOR - market.protocol_fee_bps) / BPS_DEC
            old_implied_supply = old_borrow * (Decimal(base_u) / BPS_DEC) * net_factor
            new_implied_supply = new_borrow * (Decimal(new_u) / BPS_DEC) * net_factor
            curve_delta_bps = new_implied_supply - old_implied_supply

    shocked_supply = Decimal(market.supply_apr_bps) + curve_delta_bps + Decimal(rate_shock_bps)
    effective_supply_apr_bps = max(0, int(shocked_supply.to_integral_value(rounding=ROUND_HALF_EVEN)))
    return effective_supply_apr_bps, new_u


def scale_gas_units(base_gas_units: int, gas_multiplier_bps: int = BPS_DENOMINATOR) -> int:
    """Scale integer quote-asset gas cost by gas_multiplier_bps, rounding UP conservatively."""
    if base_gas_units <= 0:
        return 0
    if gas_multiplier_bps <= 0:
        raise ValidationError("gas_multiplier_bps must be positive", code="ERR_INVALID_MULTIPLIER")
    with localcontext() as ctx:
        ctx.prec = 34
        scaled = (Decimal(base_gas_units) * Decimal(gas_multiplier_bps)) / BPS_DEC
        return int(scaled.to_integral_value(rounding=ROUND_CEILING))


def _compound_growth_factor(
    apr_bps: int,
    horizon_days: int,
    compounding_periods_per_year: int,
) -> Decimal:
    """Compute exact growth factor over horizon_days for given APR bps and compounding frequency."""
    if apr_bps <= 0 or horizon_days <= 0:
        return Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 34
        r = Decimal(apr_bps) / BPS_DEC
        t_years = Decimal(horizon_days) / DAYS_PER_YEAR
        if compounding_periods_per_year <= 1:
            return r * t_years
        n = Decimal(compounding_periods_per_year)
        period_rate = r / n
        total_periods = n * t_years
        if total_periods == total_periods.to_integral_value():
            return ((Decimal(1) + period_rate) ** int(total_periods)) - Decimal(1)
        # Exact Decimal exponentiation: exp(total_periods * ln(1 + period_rate)) - 1
        return (total_periods * (Decimal(1) + period_rate).ln()).exp() - Decimal(1)


def annualize_bps(yield_units: int, principal_units: int, horizon_days: int) -> int:
    """Annualize a horizon yield in integer units to integer basis points (ROUND_HALF_EVEN)."""
    if principal_units <= 0 or horizon_days <= 0:
        return 0
    with localcontext() as ctx:
        ctx.prec = 34
        ratio = (Decimal(yield_units) / Decimal(principal_units)) * (DAYS_PER_YEAR / Decimal(horizon_days)) * BPS_DEC
        return int(ratio.to_integral_value(rounding=ROUND_HALF_EVEN))


def evaluate_market_yield(
    market: LendingMarketSnapshot,
    *,
    principal_units: int,
    horizon_days: int,
    compounding_periods_per_year: int = 365,
    action_gas_units: Optional[int] = None,
    gas_multiplier_bps: int = BPS_DENOMINATOR,
    rate_shock_bps: int = 0,
    utilization_shock_bps: int = 0,
    optimize_compounding: bool = True,
) -> MarketYieldBreakdown:
    """Calculate gross yield, protocol fees, compounding gas, action gas, and net APY in exact integers."""
    if principal_units < 0:
        raise ValidationError("principal_units must be non-negative", code="ERR_NEGATIVE_AMOUNT")
    if horizon_days <= 0:
        raise ValidationError("horizon_days must be > 0", code="ERR_INVALID_HORIZON")
    if compounding_periods_per_year <= 0:
        raise ValidationError("compounding_periods_per_year must be > 0", code="ERR_INVALID_COMPOUNDING")

    eff_supply_apr_bps, _ = compute_shocked_apr_bps(
        market,
        rate_shock_bps=rate_shock_bps,
        utilization_shock_bps=utilization_shock_bps,
    )
    eff_reward_apr_bps = max(0, market.reward_apr_bps)
    total_gross_apr_bps = eff_supply_apr_bps + eff_reward_apr_bps

    base_action_gas = market.entry_gas_units_quote if action_gas_units is None else action_gas_units
    scaled_action_gas = scale_gas_units(base_action_gas, gas_multiplier_bps)

    if principal_units == 0:
        return MarketYieldBreakdown(
            market_id=market.market_id,
            protocol_id=market.protocol_id,
            principal_units=0,
            horizon_days=horizon_days,
            compounding_periods_per_year=compounding_periods_per_year,
            effective_compounding_events=0,
            effective_supply_apr_bps=eff_supply_apr_bps,
            effective_reward_apr_bps=eff_reward_apr_bps,
            gross_apy_bps=total_gross_apr_bps,
            gross_yield_units=0,
            protocol_fee_units=0,
            action_gas_units=scaled_action_gas,
            compound_gas_units=0,
            total_gas_units=scaled_action_gas,
            net_yield_units=-scaled_action_gas,
            net_apy_bps=0,
            risk_haircut_bps=market.risk.risk_score_bps,
            risk_adjusted_net_apy_bps=0,
        )

    def _compute_for_mode(use_compounding: bool) -> Tuple[int, int, int, int, int]:
        n_per_year = compounding_periods_per_year if use_compounding else 1
        growth = _compound_growth_factor(total_gross_apr_bps, horizon_days, n_per_year)
        with localcontext() as ctx:
            ctx.prec = 34
            gross_units = int((Decimal(principal_units) * growth).to_integral_value(rounding=ROUND_FLOOR))
            fee_units = int(
                (Decimal(gross_units) * Decimal(market.protocol_fee_bps) / BPS_DEC).to_integral_value(
                    rounding=ROUND_CEILING
                )
            )
        # Count manual compounding transactions (auto-compounding pools have compound_gas_units_quote == 0)
        if use_compounding and compounding_periods_per_year > 1 and market.compound_gas_units_quote > 0:
            compound_events = max(0, (horizon_days * compounding_periods_per_year) // 365)
            compound_gas = scale_gas_units(market.compound_gas_units_quote * compound_events, gas_multiplier_bps)
        else:
            compound_events = (
                max(0, (horizon_days * compounding_periods_per_year) // 365)
                if (use_compounding and compounding_periods_per_year > 1)
                else 0
            )
            compound_gas = 0
        net_units = gross_units - fee_units - scaled_action_gas - compound_gas
        return gross_units, fee_units, compound_events, compound_gas, net_units

    comp_gross, comp_fee, comp_events, comp_gas, comp_net = _compute_for_mode(True)
    if optimize_compounding and compounding_periods_per_year > 1 and market.compound_gas_units_quote > 0:
        simp_gross, simp_fee, simp_events, simp_gas, simp_net = _compute_for_mode(False)
        if simp_net > comp_net:
            comp_gross, comp_fee, comp_events, comp_gas, comp_net = (
                simp_gross,
                simp_fee,
                simp_events,
                simp_gas,
                simp_net,
            )

    total_gas = scaled_action_gas + comp_gas
    gross_apy_bps = annualize_bps(comp_gross, principal_units, horizon_days)
    net_apy_bps = annualize_bps(comp_net, principal_units, horizon_days)
    risk_haircut_bps = market.risk.risk_score_bps
    risk_adjusted_net_apy_bps = net_apy_bps - risk_haircut_bps

    return MarketYieldBreakdown(
        market_id=market.market_id,
        protocol_id=market.protocol_id,
        principal_units=principal_units,
        horizon_days=horizon_days,
        compounding_periods_per_year=compounding_periods_per_year,
        effective_compounding_events=comp_events,
        effective_supply_apr_bps=eff_supply_apr_bps,
        effective_reward_apr_bps=eff_reward_apr_bps,
        gross_apy_bps=gross_apy_bps,
        gross_yield_units=comp_gross,
        protocol_fee_units=comp_fee,
        action_gas_units=scaled_action_gas,
        compound_gas_units=comp_gas,
        total_gas_units=total_gas,
        net_yield_units=comp_net,
        net_apy_bps=net_apy_bps,
        risk_haircut_bps=risk_haircut_bps,
        risk_adjusted_net_apy_bps=risk_adjusted_net_apy_bps,
    )


def compute_max_withdrawable_units(
    market: LendingMarketSnapshot,
    *,
    position_units: int,
    as_of_utc: str,
    max_oracle_staleness_sec: int = 3600,
    locked_until_utc: Optional[str] = None,
    raise_on_restriction: bool = False,
) -> Tuple[int, Tuple[str, ...]]:
    """Determine maximum immediately withdrawable integer units and restriction reason codes.

    When raise_on_restriction=True, raises OracleUnavailableError or WithdrawalRestrictedError
    if the market is paused, missing a valid oracle, or under active lockup/cooldown.
    """
    reasons: List[str] = []
    if position_units <= 0:
        return 0, ()

    # Oracle check first: automated withdrawal cannot price collateral or validate peg without an oracle
    try:
        validate_oracle(
            market.oracle,
            as_of_utc=as_of_utc,
            max_staleness_sec=max_oracle_staleness_sec,
            market_id=market.market_id,
            expected_symbol=market.asset.symbol,
        )
    except OracleUnavailableError:
        if raise_on_restriction:
            raise
        reasons.append("ORACLE_MISSING")
        return 0, tuple(reasons)

    w = market.withdrawal
    if w.paused:
        if raise_on_restriction:
            raise WithdrawalRestrictedError(
                f"Withdrawals are paused for market {market.market_id!r}",
                code="ERR_WITHDRAWAL_PAUSED",
                field=f"markets[{market.market_id}].withdrawal.paused",
                details={"market_id": market.market_id},
            )
        reasons.append("PAUSED")
        return 0, tuple(reasons)

    if w.cooldown_sec > 0:
        if raise_on_restriction:
            raise WithdrawalRestrictedError(
                f"Market {market.market_id!r} enforces a {w.cooldown_sec}s withdrawal cooldown",
                code="ERR_WITHDRAWAL_COOLDOWN",
                details={"market_id": market.market_id, "cooldown_sec": w.cooldown_sec},
            )
        reasons.append("COOLDOWN")
        return 0, tuple(reasons)

    if locked_until_utc is not None:
        as_of_dt = parse_utc_timestamp(as_of_utc, "as_of_utc")
        lock_dt = parse_utc_timestamp(locked_until_utc, "locked_until_utc")
        if lock_dt > as_of_dt:
            if raise_on_restriction:
                raise WithdrawalRestrictedError(
                    f"Position in {market.market_id!r} is locked until {locked_until_utc}",
                    code="ERR_POSITION_LOCKED",
                    details={"market_id": market.market_id, "locked_until_utc": locked_until_utc},
                )
            reasons.append("POSITION_LOCKED")
            return 0, tuple(reasons)

    cap = position_units
    if w.available_liquidity_units < cap:
        cap = w.available_liquidity_units
        reasons.append("LIQUIDITY_EXHAUSTED")
    if w.max_withdrawal_per_epoch_units is not None and w.max_withdrawal_per_epoch_units < cap:
        cap = w.max_withdrawal_per_epoch_units
        reasons.append("EPOCH_CAP")
    if w.max_withdrawal_per_tx_units is not None and w.max_withdrawal_per_tx_units < cap:
        cap = w.max_withdrawal_per_tx_units
        reasons.append("TX_CAP")

    return max(0, cap), tuple(reasons)
