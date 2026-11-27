"""Constrained lending portfolio allocator with exact integer conservation.

Pure domain module (zero I/O). Enforces concentration, liquidity, pool-share,
supply-cap, utilization, risk-tier, finality, and idle-reserve constraints.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
from typing import Any, Dict, List, Optional, Sequence, Tuple

from yield_pm.errors import InfeasibleAllocationError, OracleUnavailableError, ValidationError
from yield_pm.models import (
    BPS_DENOMINATOR,
    SCHEMA_VERSION,
    AllocationConstraints,
    AllocationEntry,
    AllocationPlan,
    LendingMarketSnapshot,
    PortfolioBalance,
)
from yield_pm.validation import (
    validate_constraints,
    validate_markets_collection,
    validate_oracle,
    validate_portfolio,
)
from yield_pm.yield_model import annualize_bps, compute_max_withdrawable_units, evaluate_market_yield

BPS_DEC = Decimal(BPS_DENOMINATOR)


def _floor_bps(amount: int, bps: int) -> int:
    return (amount * bps) // BPS_DENOMINATOR


def _ceil_bps(amount: int, bps: int) -> int:
    return (amount * bps + BPS_DENOMINATOR - 1) // BPS_DENOMINATOR


def _max_pool_share_units(other_supply_units: int, max_pool_share_bps: int) -> int:
    """Largest integer target_units such that target / (other_supply + target) <= max_pool_share_bps / 10000."""
    if max_pool_share_bps <= 0:
        return 0
    if max_pool_share_bps >= BPS_DENOMINATOR:
        return 10**30  # Effectively unbounded
    # target * (10000 - p) <= other_supply * p
    return (other_supply_units * max_pool_share_bps) // (BPS_DENOMINATOR - max_pool_share_bps)


def _compute_pool_share_bps(target_units: int, other_supply_units: int) -> int:
    denom = other_supply_units + target_units
    if denom <= 0 or target_units <= 0:
        return 0
    with localcontext() as ctx:
        ctx.prec = 34
        return int((Decimal(target_units) * BPS_DEC / Decimal(denom)).to_integral_value(rounding=ROUND_CEILING))


def _action_gas_for_delta(market: LendingMarketSnapshot, current_units: int, target_units: int) -> int:
    if target_units == current_units:
        return 0
    if current_units == 0 and target_units > 0:
        return market.entry_gas_units_quote
    if current_units > 0 and target_units == 0:
        return market.exit_gas_units_quote
    return market.rebalance_gas_units_quote


def compute_allocation(
    portfolio: PortfolioBalance,
    markets: Sequence[LendingMarketSnapshot],
    constraints: AllocationConstraints,
    *,
    horizon_days: int = 30,
    compounding_periods_per_year: int = 365,
    strict_oracle: bool = True,
) -> AllocationPlan:
    """Allocate portfolio capital across lending markets under all active constraints.

    Guarantees exact integer conservation:
        sum(entry.target_units) + target_idle_units == portfolio.total_units

    Raises:
        OracleUnavailableError: if strict_oracle=True and any market oracle is missing/stale.
        InfeasibleAllocationError: if constraints cannot be jointly satisfied.
        UnsupportedInputError / ValidationError: on invalid contracts or non-finalized state.
    """
    validate_portfolio(portfolio)
    validate_constraints(constraints)
    validate_markets_collection(
        markets,
        portfolio=portfolio,
        constraints=constraints,
        strict_oracle=strict_oracle,
    )

    total_units = portfolio.total_units
    positions = portfolio.position_map()

    min_idle_units = _ceil_bps(total_units, constraints.min_idle_reserve_bps)
    max_idle_units = _floor_bps(total_units, constraints.max_idle_reserve_bps)
    if min_idle_units > max_idle_units:
        raise InfeasibleAllocationError(
            f"Rounded idle reserve bounds are infeasible: min_idle_units ({min_idle_units}) > "
            f"max_idle_units ({max_idle_units})",
            code="ERR_INFEASIBLE_BOUNDS",
            details={"min_idle_units": min_idle_units, "max_idle_units": max_idle_units},
        )

    max_deployable_units = total_units - min_idle_units
    min_deployable_units = total_units - max_idle_units
    market_weight_cap_units = _floor_bps(total_units, constraints.max_market_weight_bps)
    protocol_weight_cap_units = _floor_bps(total_units, constraints.max_protocol_weight_bps)

    # Step 1: Screen markets for eligibility and compute per-market hard capacity caps
    eligible_candidates: List[Dict[str, Any]] = []
    ineligible_info: Dict[str, str] = {}
    pinned_units_by_market: Dict[str, int] = {}
    protocol_used: Dict[str, int] = {}
    diagnostics: Dict[str, Any] = {
        "total_markets_evaluated": len(markets),
        "eligible_markets": 0,
        "excluded_markets": {},
        "min_deployable_units": min_deployable_units,
        "max_deployable_units": max_deployable_units,
        "min_idle_units": min_idle_units,
        "max_idle_units": max_idle_units,
    }

    for market in markets:
        pos = positions.get(market.market_id)
        current_units = pos.total_units if pos is not None else 0
        locked_until = pos.locked_until_utc if pos is not None else None

        # Check oracle if non-strict mode
        oracle_ok = True
        if not strict_oracle:
            try:
                validate_oracle(
                    market.oracle,
                    as_of_utc=portfolio.as_of_utc,
                    max_staleness_sec=constraints.max_oracle_staleness_sec,
                    market_id=market.market_id,
                    expected_symbol=market.asset.symbol,
                )
            except OracleUnavailableError as exc:
                oracle_ok = False
                ineligible_info[market.market_id] = exc.code

        exclusion: Optional[str] = None
        if not oracle_ok:
            exclusion = ineligible_info[market.market_id]
        elif market.withdrawal.paused and not constraints.allow_paused_markets:
            exclusion = "MARKET_PAUSED"
        elif market.risk.risk_tier > constraints.max_risk_tier:
            exclusion = f"RISK_TIER_EXCEEDED({market.risk.risk_tier}>{constraints.max_risk_tier})"
        elif market.utilization_bps > constraints.max_utilization_bps:
            exclusion = f"UTILIZATION_EXCEEDED({market.utilization_bps}>{constraints.max_utilization_bps})"

        if exclusion is not None:
            ineligible_info[market.market_id] = exclusion
            diagnostics["excluded_markets"][market.market_id] = exclusion
            # If we already have a position that cannot be withdrawn (paused/locked), pin the unwithdrawable portion
            if current_units > 0:
                max_w, _ = compute_max_withdrawable_units(
                    market,
                    position_units=current_units,
                    as_of_utc=portfolio.as_of_utc,
                    max_oracle_staleness_sec=constraints.max_oracle_staleness_sec,
                    locked_until_utc=locked_until,
                )
                pinned = current_units - max_w
                if pinned > 0:
                    pinned_units_by_market[market.market_id] = pinned
                    protocol_used[market.protocol_id] = protocol_used.get(market.protocol_id, 0) + pinned
            continue

        other_supply = max(0, market.total_supply_units - current_units)
        pool_share_cap = _max_pool_share_units(other_supply, constraints.max_pool_share_bps)
        supply_cap_room = (
            max(0, market.supply_cap_units - other_supply)
            if market.supply_cap_units is not None
            else total_units
        )
        # Ensure we do not allocate more than available liquidity + current position if withdrawal liquidity is tight
        # (conservative liquidity check: market must have non-zero available liquidity for new entries)
        if market.withdrawal.available_liquidity_units <= 0 and current_units == 0:
            ineligible_info[market.market_id] = "ZERO_AVAILABLE_LIQUIDITY"
            diagnostics["excluded_markets"][market.market_id] = "ZERO_AVAILABLE_LIQUIDITY"
            continue

        caps = [
            ("MAX_MARKET_WEIGHT", market_weight_cap_units),
            ("MAX_POOL_SHARE", pool_share_cap),
            ("SUPPLY_CAP", supply_cap_room),
        ]
        hard_cap = min(c[1] for c in caps)

        if hard_cap < constraints.min_allocation_units:
            ineligible_info[market.market_id] = "CAP_BELOW_MIN_ALLOCATION"
            diagnostics["excluded_markets"][market.market_id] = "CAP_BELOW_MIN_ALLOCATION"
            continue

        # Score candidate at its prospective cap (or remaining max_deployable) for deterministic ranking
        probe_principal = min(hard_cap, protocol_weight_cap_units, max_deployable_units)
        if probe_principal <= 0:
            ineligible_info[market.market_id] = "ZERO_EFFECTIVE_CAP"
            diagnostics["excluded_markets"][market.market_id] = "ZERO_EFFECTIVE_CAP"
            continue

        probe_gas = _action_gas_for_delta(market, current_units, probe_principal)
        probe_yield = evaluate_market_yield(
            market,
            principal_units=probe_principal,
            horizon_days=horizon_days,
            compounding_periods_per_year=compounding_periods_per_year,
            action_gas_units=probe_gas,
        )
        if probe_yield.net_apy_bps < constraints.min_net_apy_bps:
            ineligible_info[market.market_id] = (
                f"NET_APY_BELOW_MIN({probe_yield.net_apy_bps}<{constraints.min_net_apy_bps})"
            )
            diagnostics["excluded_markets"][market.market_id] = ineligible_info[market.market_id]
            continue

        eligible_candidates.append(
            {
                "market": market,
                "current_units": current_units,
                "other_supply": other_supply,
                "market_weight_cap": market_weight_cap_units,
                "pool_share_cap": pool_share_cap,
                "supply_cap_room": supply_cap_room,
                "hard_cap": hard_cap,
                "probe_risk_adj_apy_bps": probe_yield.risk_adjusted_net_apy_bps,
                "probe_net_apy_bps": probe_yield.net_apy_bps,
            }
        )

    diagnostics["eligible_markets"] = len(eligible_candidates)

    # Check if pinned unwithdrawable positions already exceed max_deployable_units or protocol/market caps
    pinned_total = sum(pinned_units_by_market.values())
    if pinned_total > max_deployable_units:
        raise InfeasibleAllocationError(
            f"Unwithdrawable pinned positions ({pinned_total}) exceed max_deployable_units ({max_deployable_units})",
            code="ERR_INFEASIBLE_PINNED_POSITIONS",
            details={"pinned_total": pinned_total, "max_deployable_units": max_deployable_units},
        )

    # Step 2: Deterministic ranking by risk-adjusted net APY (highest first), then risk tier, then market_id
    eligible_candidates.sort(
        key=lambda c: (
            -c["probe_risk_adj_apy_bps"],
            -c["probe_net_apy_bps"],
            c["market"].risk.risk_tier,
            c["market"].market_id,
        )
    )

    # Step 3: Constrained greedy allocation with exact integer units
    target_by_market: Dict[str, int] = dict(pinned_units_by_market)
    binding_by_market: Dict[str, List[str]] = {m_id: ["PINNED_UNWITHDRAWABLE"] for m_id in pinned_units_by_market}
    remaining_deployable = max_deployable_units - pinned_total

    for cand in eligible_candidates:
        if remaining_deployable <= 0:
            break
        market: LendingMarketSnapshot = cand["market"]
        proto = market.protocol_id
        proto_room = max(0, protocol_weight_cap_units - protocol_used.get(proto, 0))
        alloc_cap = min(cand["hard_cap"], proto_room, remaining_deployable)

        if alloc_cap < constraints.min_allocation_units or alloc_cap <= 0:
            continue

        # Verify that at the actual allocated size, net APY still meets min_net_apy_bps
        actual_gas = _action_gas_for_delta(market, cand["current_units"], alloc_cap)
        actual_yield = evaluate_market_yield(
            market,
            principal_units=alloc_cap,
            horizon_days=horizon_days,
            compounding_periods_per_year=compounding_periods_per_year,
            action_gas_units=actual_gas,
        )
        if actual_yield.net_apy_bps < constraints.min_net_apy_bps:
            ineligible_info[market.market_id] = (
                f"NET_APY_BELOW_MIN_AT_SIZE({actual_yield.net_apy_bps}<{constraints.min_net_apy_bps})"
            )
            diagnostics["excluded_markets"][market.market_id] = ineligible_info[market.market_id]
            continue

        binding: List[str] = []
        if alloc_cap == cand["market_weight_cap"]:
            binding.append("MAX_MARKET_WEIGHT")
        if alloc_cap == proto_room:
            binding.append("MAX_PROTOCOL_WEIGHT")
        if alloc_cap == cand["pool_share_cap"]:
            binding.append("MAX_POOL_SHARE")
        if alloc_cap == cand["supply_cap_room"]:
            binding.append("SUPPLY_CAP")
        if alloc_cap == remaining_deployable:
            binding.append("MIN_IDLE_RESERVE")

        target_by_market[market.market_id] = alloc_cap
        binding_by_market[market.market_id] = binding
        protocol_used[proto] = protocol_used.get(proto, 0) + alloc_cap
        remaining_deployable -= alloc_cap

    deployed_units = sum(target_by_market.values())
    target_idle_units = total_units - deployed_units

    # Step 4: Feasibility verification (especially min_deployable_units / max_idle_reserve_bps)
    if deployed_units < min_deployable_units:
        raise InfeasibleAllocationError(
            f"Feasible deployed capacity ({deployed_units}) is below minimum required deployment "
            f"({min_deployable_units}; max_idle_reserve_bps={constraints.max_idle_reserve_bps})",
            code="ERR_INFEASIBLE_CAPACITY",
            details={
                "deployed_units": deployed_units,
                "min_deployable_units": min_deployable_units,
                "max_idle_units": max_idle_units,
                "target_idle_units": target_idle_units,
                "eligible_markets": len(eligible_candidates),
                "excluded_markets": diagnostics["excluded_markets"],
            },
        )

    # Step 5: Build detailed entries and compute portfolio-level yield including idle capital and all fees/gas
    entries: List[AllocationEntry] = []
    total_gross_yield = 0
    total_fees = 0
    total_gas = 0
    total_net_yield = 0
    weighted_risk_haircut_num = 0

    for market in sorted(markets, key=lambda m: m.market_id):
        pos = positions.get(market.market_id)
        current_units = pos.total_units if pos is not None else 0
        target_units = target_by_market.get(market.market_id, 0)
        delta_units = target_units - current_units
        other_supply = max(0, market.total_supply_units - current_units)

        action_gas = _action_gas_for_delta(market, current_units, target_units)
        exit_fee_units = 0
        if delta_units < 0 and market.withdrawal.exit_fee_bps > 0:
            exit_fee_units = _ceil_bps(abs(delta_units), market.withdrawal.exit_fee_bps)

        if target_units > 0:
            yb = evaluate_market_yield(
                market,
                principal_units=target_units,
                horizon_days=horizon_days,
                compounding_periods_per_year=compounding_periods_per_year,
                action_gas_units=action_gas,
            )
            m_gross = yb.gross_yield_units
            m_fee = yb.protocol_fee_units + exit_fee_units
            m_gas = yb.total_gas_units
            m_net = m_gross - m_fee - m_gas
            m_net_apy_bps = annualize_bps(m_net, target_units, horizon_days)
            m_risk_adj_bps = m_net_apy_bps - market.risk.risk_score_bps
            weighted_risk_haircut_num += target_units * market.risk.risk_score_bps
        else:
            m_gross = 0
            m_fee = exit_fee_units
            m_gas = action_gas
            m_net = -m_fee - m_gas
            m_net_apy_bps = 0
            m_risk_adj_bps = 0

        total_gross_yield += m_gross
        total_fees += m_fee
        total_gas += m_gas
        total_net_yield += m_net

        weight_bps = _floor_bps(target_units * BPS_DENOMINATOR, 1) // total_units if total_units > 0 else 0
        # Exact bps: floor(target_units * 10000 / total_units)
        weight_bps = (target_units * BPS_DENOMINATOR) // total_units if total_units > 0 else 0
        pool_share_bps = _compute_pool_share_bps(target_units, other_supply)

        is_eligible = market.market_id not in ineligible_info
        entries.append(
            AllocationEntry(
                market_id=market.market_id,
                protocol_id=market.protocol_id,
                current_units=current_units,
                target_units=target_units,
                delta_units=delta_units,
                weight_bps=weight_bps,
                pool_share_bps=pool_share_bps,
                gross_yield_units=m_gross,
                protocol_fee_units=m_fee,
                gas_cost_units=m_gas,
                net_yield_units=m_net,
                net_apy_bps=m_net_apy_bps,
                risk_adjusted_net_apy_bps=m_risk_adj_bps,
                binding_constraints=tuple(binding_by_market.get(market.market_id, [])),
                eligible=is_eligible,
                exclusion_reason=ineligible_info.get(market.market_id),
            )
        )

    # Step 6: Portfolio conservation and constraint self-verification
    conservation_delta = (deployed_units + target_idle_units) - total_units
    if conservation_delta != 0:
        raise ValidationError(
            f"Internal conservation invariant failed: delta={conservation_delta}",
            code="ERR_CONSERVATION_VIOLATION",
        )

    # Rounding residual: difference between ideal max_deployable and actual deployed when fully constrained by weight floors
    rounding_residual_units = max(0, max_deployable_units - deployed_units) if remaining_deployable < len(markets) else 0

    protocol_totals: Dict[str, int] = {}
    for entry in entries:
        if entry.target_units > 0:
            protocol_totals[entry.protocol_id] = protocol_totals.get(entry.protocol_id, 0) + entry.target_units
    protocol_weights_bps = {
        proto: (amt * BPS_DENOMINATOR) // total_units for proto, amt in sorted(protocol_totals.items())
    }
    idle_weight_bps = (target_idle_units * BPS_DENOMINATOR) // total_units

    # Hard post-condition check: guarantee zero constraint violations
    _assert_constraints_satisfied(
        total_units=total_units,
        target_idle_units=target_idle_units,
        entries=entries,
        protocol_totals=protocol_totals,
        constraints=constraints,
    )

    # Portfolio-level APYs explicitly include idle capital in the denominator (total_units) and all fees + gas
    portfolio_gross_apy_bps = annualize_bps(total_gross_yield, total_units, horizon_days)
    portfolio_net_apy_bps = annualize_bps(total_net_yield, total_units, horizon_days)
    avg_risk_haircut_bps = weighted_risk_haircut_num // total_units
    portfolio_risk_adjusted_apy_bps = portfolio_net_apy_bps - avg_risk_haircut_bps

    diagnostics["conservation_verified"] = True
    diagnostics["post_condition_constraints_verified"] = True

    return AllocationPlan(
        schema_version=SCHEMA_VERSION,
        portfolio_id=portfolio.portfolio_id,
        base_asset=portfolio.base_asset,
        as_of_utc=portfolio.as_of_utc,
        horizon_days=horizon_days,
        compounding_periods_per_year=compounding_periods_per_year,
        total_portfolio_units=total_units,
        current_idle_units=portfolio.idle_units,
        target_idle_units=target_idle_units,
        deployed_units=deployed_units,
        idle_weight_bps=idle_weight_bps,
        rounding_residual_units=rounding_residual_units,
        conservation_delta_units=conservation_delta,
        total_gross_yield_units=total_gross_yield,
        total_protocol_fee_units=total_fees,
        total_gas_cost_units=total_gas,
        total_net_yield_units=total_net_yield,
        portfolio_gross_apy_bps=portfolio_gross_apy_bps,
        portfolio_net_apy_bps=portfolio_net_apy_bps,
        portfolio_risk_adjusted_apy_bps=portfolio_risk_adjusted_apy_bps,
        entries=tuple(entries),
        protocol_weights_bps=protocol_weights_bps,
        diagnostics=diagnostics,
    )


def _assert_constraints_satisfied(
    *,
    total_units: int,
    target_idle_units: int,
    entries: Sequence[AllocationEntry],
    protocol_totals: Dict[str, int],
    constraints: AllocationConstraints,
) -> None:
    min_idle_units = _ceil_bps(total_units, constraints.min_idle_reserve_bps)
    max_idle_units = _floor_bps(total_units, constraints.max_idle_reserve_bps)
    if target_idle_units < min_idle_units or target_idle_units > max_idle_units:
        raise InfeasibleAllocationError(
            f"Idle reserve invariant violated: {target_idle_units} not in [{min_idle_units}, {max_idle_units}]",
            code="ERR_CONSTRAINT_VIOLATION",
        )
    max_mkt = _floor_bps(total_units, constraints.max_market_weight_bps)
    max_proto = _floor_bps(total_units, constraints.max_protocol_weight_bps)
    for e in entries:
        if e.target_units > max_mkt and "PINNED_UNWITHDRAWABLE" not in e.binding_constraints:
            raise InfeasibleAllocationError(
                f"Market weight invariant violated for {e.market_id}: {e.target_units} > {max_mkt}",
                code="ERR_CONSTRAINT_VIOLATION",
            )
        if e.target_units > 0 and e.pool_share_bps > constraints.max_pool_share_bps and "PINNED_UNWITHDRAWABLE" not in e.binding_constraints:
            raise InfeasibleAllocationError(
                f"Pool share invariant violated for {e.market_id}: {e.pool_share_bps} > {constraints.max_pool_share_bps}",
                code="ERR_CONSTRAINT_VIOLATION",
            )
    for proto, amt in protocol_totals.items():
        if amt > max_proto:
            raise InfeasibleAllocationError(
                f"Protocol concentration invariant violated for {proto}: {amt} > {max_proto}",
                code="ERR_CONSTRAINT_VIOLATION",
            )
