"""Stress withdrawal evaluator quantifying redeemable vs. unredeemable balances under shocks.

Pure domain module (zero I/O). Applies rate shocks, utilization spikes, liquidity haircuts,
paused withdrawals, missing oracles, gas multipliers, and principal loss scenarios.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Dict, List, Optional, Sequence, Tuple

from yield_pm.models import (
    BPS_DENOMINATOR,
    SCHEMA_VERSION,
    AllocationPlan,
    LendingMarketSnapshot,
    PortfolioBalance,
    PortfolioPosition,
    RiskScenario,
    StressWithdrawalEntry,
    StressWithdrawalReport,
    WithdrawalRestrictions,
)
from yield_pm.validation import validate_portfolio, validate_scenario
from yield_pm.yield_model import (
    annualize_bps,
    compute_max_withdrawable_units,
    compute_shocked_apr_bps,
    evaluate_market_yield,
    scale_gas_units,
)


def _lookup_shock(mapping: Dict[str, int], market_id: str, default: int = 0) -> int:
    if market_id in mapping:
        return mapping[market_id]
    return mapping.get("*", default)


def apply_scenario_to_market(
    market: LendingMarketSnapshot,
    scenario: RiskScenario,
) -> LendingMarketSnapshot:
    """Return a new LendingMarketSnapshot with scenario shocks applied (non-mutating)."""
    rate_shock = _lookup_shock(scenario.rate_shocks_bps, market.market_id, 0)
    util_shock = _lookup_shock(scenario.utilization_shocks_bps, market.market_id, 0)
    liq_haircut = _lookup_shock(scenario.liquidity_haircuts_bps, market.market_id, 0)

    new_apr_bps, new_util_bps = compute_shocked_apr_bps(
        market,
        rate_shock_bps=rate_shock,
        utilization_shock_bps=util_shock,
    )

    # Available liquidity reduced by both utilization increase and explicit liquidity haircut
    util_implied_avail = (market.total_supply_units * (BPS_DENOMINATOR - new_util_bps)) // BPS_DENOMINATOR
    base_avail = min(market.withdrawal.available_liquidity_units, util_implied_avail)
    stressed_avail = (base_avail * (BPS_DENOMINATOR - liq_haircut)) // BPS_DENOMINATOR

    paused = market.withdrawal.paused or (market.market_id in scenario.paused_markets)
    oracle = None if market.market_id in scenario.missing_oracle_markets else market.oracle

    stressed_withdrawal = replace(
        market.withdrawal,
        paused=paused,
        available_liquidity_units=max(0, stressed_avail),
    )
    return replace(
        market,
        supply_apr_bps=new_apr_bps,
        utilization_bps=new_util_bps,
        withdrawal=stressed_withdrawal,
        oracle=oracle,
    )


def portfolio_from_allocation_plan(plan: AllocationPlan) -> PortfolioBalance:
    """Convert an AllocationPlan into a post-rebalance PortfolioBalance for stress evaluation."""
    positions = tuple(
        PortfolioPosition(market_id=e.market_id, principal_units=e.target_units, accrued_yield_units=0)
        for e in plan.entries
        if e.target_units > 0
    )
    return PortfolioBalance(
        portfolio_id=plan.portfolio_id,
        base_asset=plan.base_asset,
        idle_units=plan.target_idle_units,
        positions=positions,
        as_of_utc=plan.as_of_utc,
    )


def evaluate_stress_withdrawal(
    portfolio: PortfolioBalance,
    markets: Sequence[LendingMarketSnapshot],
    scenario: RiskScenario,
    *,
    max_oracle_staleness_sec: int = 3600,
    redemption_units_override: Optional[int] = None,
) -> StressWithdrawalReport:
    """Evaluate portfolio liquidity and unredeemable balances under a stress scenario."""
    validate_portfolio(portfolio)
    validate_scenario(scenario)

    market_map = {m.market_id: m for m in markets}
    total_units = portfolio.total_units

    if redemption_units_override is not None:
        requested_total = min(total_units, max(0, redemption_units_override))
    else:
        requested_total = (total_units * scenario.redemption_demand_bps) // BPS_DENOMINATOR

    # Step 1: Apply shocks to all markets referenced in portfolio
    stressed_markets: Dict[str, LendingMarketSnapshot] = {
        m.market_id: apply_scenario_to_market(m, scenario) for m in markets
    }

    # Step 2: Tap idle cash first (instant, zero fee, zero gas)
    redeemed_from_idle = min(portfolio.idle_units, requested_total)
    remaining_demand = requested_total - redeemed_from_idle

    # Step 3: Assess maximum withdrawable and unredeemable balance for every held position
    position_assessments: List[Dict[str, object]] = []
    for pos in portfolio.positions:
        if pos.total_units <= 0:
            continue
        stressed_m = stressed_markets[pos.market_id]
        loss_bps = _lookup_shock(scenario.principal_loss_bps, pos.market_id, 0)
        principal_loss = (pos.total_units * loss_bps + BPS_DENOMINATOR - 1) // BPS_DENOMINATOR
        post_loss_units = max(0, pos.total_units - principal_loss)

        max_withdrawable, reasons = compute_max_withdrawable_units(
            stressed_m,
            position_units=post_loss_units,
            as_of_utc=portfolio.as_of_utc,
            max_oracle_staleness_sec=max_oracle_staleness_sec,
            locked_until_utc=pos.locked_until_utc,
            raise_on_restriction=False,
        )
        unredeemable_units = max(0, post_loss_units - max_withdrawable)
        all_reasons = list(reasons)
        if principal_loss > 0:
            all_reasons.append("PRINCIPAL_LOSS_HAIRCUT")

        est_exit_gas = scale_gas_units(stressed_m.exit_gas_units_quote, scenario.gas_multiplier_bps)
        position_assessments.append(
            {
                "pos": pos,
                "market": stressed_m,
                "principal_loss": principal_loss,
                "post_loss_units": post_loss_units,
                "max_withdrawable": max_withdrawable,
                "unredeemable_units": unredeemable_units,
                "reasons": tuple(all_reasons),
                "exit_fee_bps": stressed_m.withdrawal.exit_fee_bps,
                "exit_gas": est_exit_gas,
            }
        )

    # Deterministic redemption order: liquid/cheapest markets first
    position_assessments.sort(
        key=lambda a: (
            0 if int(a["max_withdrawable"]) > 0 else 1,  # type: ignore[arg-type]
            int(a["exit_fee_bps"]),  # type: ignore[arg-type]
            int(a["exit_gas"]),  # type: ignore[arg-type]
            -int(a["max_withdrawable"]),  # type: ignore[arg-type]
            str(a["pos"].market_id),  # type: ignore[attr-defined]
        )
    )

    # Step 4: Execute redemption waterfall across positions
    results: List[StressWithdrawalEntry] = []
    total_gross_from_markets = 0
    total_net_from_markets = 0
    total_exit_fees = 0
    total_gas = 0
    total_principal_loss = 0
    total_unredeemable = 0
    stressed_net_yield_total = 0

    for item in position_assessments:
        pos: PortfolioPosition = item["pos"]  # type: ignore[assignment]
        stressed_m: LendingMarketSnapshot = item["market"]  # type: ignore[assignment]
        principal_loss: int = item["principal_loss"]  # type: ignore[assignment]
        post_loss_units: int = item["post_loss_units"]  # type: ignore[assignment]
        max_withdrawable: int = item["max_withdrawable"]  # type: ignore[assignment]
        unredeemable_units: int = item["unredeemable_units"]  # type: ignore[assignment]
        reasons: Tuple[str, ...] = item["reasons"]  # type: ignore[assignment]
        exit_gas: int = item["exit_gas"]  # type: ignore[assignment]

        # How much we attempt to pull from this market during the waterfall
        req_here = min(post_loss_units, remaining_demand)
        gross_redeemed = min(req_here, max_withdrawable)

        if gross_redeemed > 0:
            exit_fee = (
                gross_redeemed * stressed_m.withdrawal.exit_fee_bps + BPS_DENOMINATOR - 1
            ) // BPS_DENOMINATOR
            gas_here = exit_gas
            net_redeemed = max(0, gross_redeemed - exit_fee - gas_here)
            remaining_demand = max(0, remaining_demand - gross_redeemed)
        else:
            exit_fee = 0
            gas_here = 0
            net_redeemed = 0

        # Evaluate stressed yield on remaining post-loss balance (for horizon visibility)
        if post_loss_units > 0 and "ORACLE_MISSING" not in reasons:
            yb = evaluate_market_yield(
                stressed_m,
                principal_units=post_loss_units,
                horizon_days=scenario.horizon_days,
                compounding_periods_per_year=scenario.compounding_periods_per_year,
                action_gas_units=0,
                gas_multiplier_bps=scenario.gas_multiplier_bps,
            )
            stressed_net_yield_total += yb.net_yield_units

        total_gross_from_markets += gross_redeemed
        total_net_from_markets += net_redeemed
        total_exit_fees += exit_fee
        total_gas += gas_here
        total_principal_loss += principal_loss
        total_unredeemable += unredeemable_units

        results.append(
            StressWithdrawalEntry(
                market_id=pos.market_id,
                protocol_id=stressed_m.protocol_id,
                position_units=pos.total_units,
                principal_loss_units=principal_loss,
                post_loss_position_units=post_loss_units,
                requested_units=req_here,
                gross_redeemed_units=gross_redeemed,
                exit_fee_units=exit_fee,
                gas_cost_units=gas_here,
                net_redeemed_units=net_redeemed,
                unredeemable_units=unredeemable_units,
                stressed_available_liquidity_units=stressed_m.withdrawal.available_liquidity_units,
                stressed_supply_apr_bps=stressed_m.supply_apr_bps,
                stressed_utilization_bps=stressed_m.utilization_bps,
                reason_codes=reasons,
            )
        )

    # Sort output stably by market_id
    results.sort(key=lambda r: r.market_id)

    total_net_redeemed = redeemed_from_idle + total_net_from_markets
    redemption_shortfall = max(0, requested_total - total_net_redeemed)
    liquidity_coverage_bps = (
        min(BPS_DENOMINATOR, (total_net_redeemed * BPS_DENOMINATOR) // requested_total)
        if requested_total > 0
        else BPS_DENOMINATOR
    )
    unredeemable_share_bps = (
        (total_unredeemable * BPS_DENOMINATOR) // total_units if total_units > 0 else 0
    )
    stressed_portfolio_net_apy_bps = annualize_bps(
        stressed_net_yield_total - total_principal_loss,
        total_units,
        scenario.horizon_days,
    )

    diagnostics = {
        "redemption_demand_bps": scenario.redemption_demand_bps,
        "gas_multiplier_bps": scenario.gas_multiplier_bps,
        "markets_with_unredeemable_balances": [r.market_id for r in results if r.unredeemable_units > 0],
        "paused_markets_hit": [r.market_id for r in results if "PAUSED" in r.reason_codes],
        "oracle_missing_markets_hit": [r.market_id for r in results if "ORACLE_MISSING" in r.reason_codes],
        "markets_evaluated": len(market_map),
    }

    return StressWithdrawalReport(
        schema_version=SCHEMA_VERSION,
        scenario_id=scenario.scenario_id,
        scenario_name=scenario.name,
        portfolio_id=portfolio.portfolio_id,
        as_of_utc=portfolio.as_of_utc,
        total_portfolio_units=total_units,
        requested_redemption_units=requested_total,
        redeemed_from_idle_units=redeemed_from_idle,
        redeemed_from_markets_gross_units=total_gross_from_markets,
        redeemed_from_markets_net_units=total_net_from_markets,
        total_net_redeemed_units=total_net_redeemed,
        total_exit_fee_units=total_exit_fees,
        total_gas_cost_units=total_gas,
        total_principal_loss_units=total_principal_loss,
        total_unredeemable_units=total_unredeemable,
        redemption_shortfall_units=redemption_shortfall,
        liquidity_coverage_bps=liquidity_coverage_bps,
        unredeemable_share_bps=unredeemable_share_bps,
        stressed_portfolio_net_apy_bps=stressed_portfolio_net_apy_bps,
        market_results=tuple(results),
        diagnostics=diagnostics,
    )
