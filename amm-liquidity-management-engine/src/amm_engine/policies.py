"""Range management policies and rebalance inventory/cost calculation (pure domain)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Optional, Tuple

from .errors import AMMUnsupportedError
from .math_clmm import (
    FEE_DENOMINATOR,
    Q96,
    align_tick_to_spacing,
    get_amounts_for_liquidity,
    get_liquidity_for_amounts,
    tick_to_sqrt_price_x96,
)
from .models import (
    PolicyConfig,
    PolicyType,
    RebalanceCostModel,
    TickRange,
    TokenSpec,
)
from .validation import validate_policy_config


@dataclass(frozen=True)
class RebalanceDecision:
    should_rebalance: bool
    reason: str
    target_range: Optional[TickRange] = None


def build_centered_tick_range(
    current_tick: int,
    half_width_ticks: int,
    tick_spacing: int,
) -> TickRange:
    """Construct an aligned TickRange centered as closely as possible around `current_tick`."""
    center = align_tick_to_spacing(current_tick, tick_spacing, round_up=False)
    tick_lower = align_tick_to_spacing(center - half_width_ticks, tick_spacing, round_up=False)
    tick_upper = align_tick_to_spacing(center + half_width_ticks, tick_spacing, round_up=True)
    if tick_lower >= tick_upper:
        tick_upper = tick_lower + 2 * tick_spacing
    return TickRange(tick_lower=tick_lower, tick_upper=tick_upper)


def evaluate_policy(
    policy: PolicyConfig,
    *,
    step_index: int,
    steps_since_last_rebalance: int,
    current_tick: int,
    current_range: TickRange,
    tick_spacing: int,
) -> Tuple[RebalanceDecision, bool]:
    """Decide whether to rebalance after a swap step.

    Returns:
        (decision, skipped_due_to_cooldown)
    """
    validate_policy_config(policy, tick_spacing)

    if policy.policy_type == PolicyType.PASSIVE:
        return RebalanceDecision(should_rebalance=False, reason="passive_hold"), False

    if policy.policy_type == PolicyType.PERIODIC:
        assert policy.rebalance_interval_steps is not None
        if step_index > 0 and step_index % policy.rebalance_interval_steps == 0:
            if steps_since_last_rebalance < policy.min_cooldown_steps:
                return RebalanceDecision(should_rebalance=False, reason="cooldown"), True
            target = build_centered_tick_range(current_tick, policy.half_width_ticks, tick_spacing)
            return (
                RebalanceDecision(
                    should_rebalance=True,
                    reason=f"periodic_interval_{policy.rebalance_interval_steps}",
                    target_range=target,
                ),
                False,
            )
        return RebalanceDecision(should_rebalance=False, reason="interval_not_reached"), False

    if policy.policy_type == PolicyType.THRESHOLD:
        assert policy.threshold_ratio is not None
        midpoint = (Decimal(current_range.tick_lower) + Decimal(current_range.tick_upper)) / Decimal(2)
        half_span = (Decimal(current_range.tick_upper) - Decimal(current_range.tick_lower)) / Decimal(2)
        drift_ratio = abs(Decimal(current_tick) - midpoint) / half_span
        out_of_range = not current_range.contains_tick(current_tick)

        triggered = out_of_range or (drift_ratio >= policy.threshold_ratio)
        if triggered:
            if steps_since_last_rebalance < policy.min_cooldown_steps:
                return RebalanceDecision(should_rebalance=False, reason="cooldown"), True
            target = build_centered_tick_range(current_tick, policy.half_width_ticks, tick_spacing)
            reason = "out_of_range_breach" if out_of_range else f"threshold_drift_{drift_ratio:.3f}"
            return (
                RebalanceDecision(
                    should_rebalance=True,
                    reason=reason,
                    target_range=target,
                ),
                False,
            )
        return RebalanceDecision(should_rebalance=False, reason="within_threshold"), False

    raise AMMUnsupportedError(f"Unsupported policy_type: {policy.policy_type}", code="UNSUPPORTED_POLICY_TYPE")


def realign_inventory_for_range(
    amount0: int,
    amount1: int,
    sqrt_price_x96: int,
    target_range: TickRange,
    token0: TokenSpec,
    token1: TokenSpec,
    cost_model: RebalanceCostModel,
) -> Tuple[int, int, int, int, int, bool, Decimal]:
    """Compute inventory realignment swap (if needed) and new mintable liquidity.

    Realignment swap fees and slippage are deducted explicitly from the swapped output
    so inventory balances and reported `swap_cost_token1` reconcile with zero double-counting.

    Returns:
        (used0, used1, unallocated0, unallocated1, new_liquidity, swap_performed, swap_cost_token1)
    """
    sqrt_lower = tick_to_sqrt_price_x96(target_range.tick_lower)
    sqrt_upper = tick_to_sqrt_price_x96(target_range.tick_upper)

    if amount0 == 0 and amount1 == 0:
        return 0, 0, 0, 0, 0, False, Decimal(0)

    # Probe target token composition for unit liquidity at current sqrt_price_x96
    probe_liq = 10**18
    u0, u1 = get_amounts_for_liquidity(sqrt_price_x96, sqrt_lower, sqrt_upper, probe_liq, round_up=False)

    with localcontext() as ctx:
        ctx.prec = 60
        sqrt_p = Decimal(sqrt_price_x96) / Decimal(Q96)
        raw_price = sqrt_p * sqrt_p  # raw token1 per raw token0
        human_price = raw_price * (Decimal(10) ** (token0.decimals - token1.decimals))

        effective_cost_rate = (
            Decimal(cost_model.rebalance_swap_fee_pips) / Decimal(FEE_DENOMINATOR)
            + cost_model.rebalance_slippage_bps / Decimal("10000")
        )

        # Target raw value split
        u0_val = Decimal(u0) * raw_price
        u1_val = Decimal(u1)
        u_total_val = u0_val + u1_val

        avail0 = amount0
        avail1 = amount1
        swap_performed = False
        swap_cost_token1 = Decimal(0)

        if u_total_val > 0 and u0_val > 0 and u1_val > 0:
            # Exact post-cost realignment solving (a1' / (a0' * raw_price)) == (u1_val / u0_val)
            ratio_1_to_0 = u1_val / u0_val
            keep_frac = Decimal(1) - effective_cost_rate
            a0_val = Decimal(avail0) * raw_price
            a1_val = Decimal(avail1)

            if ratio_1_to_0 * a0_val > a1_val + raw_price:
                # Excess token0: sell delta0 for token1
                delta0 = int((ratio_1_to_0 * a0_val - a1_val) / ((ratio_1_to_0 + keep_frac) * raw_price))
                delta0 = max(0, min(delta0, avail0))
                net_token1_raw = int(Decimal(delta0) * raw_price * keep_frac)
                if delta0 > 0 and net_token1_raw > 0:
                    swap_performed = True
                    swap_cost_token1 = token0.to_human(delta0) * human_price * effective_cost_rate
                    avail0 -= delta0
                    avail1 += net_token1_raw
            elif a1_val > ratio_1_to_0 * a0_val + Decimal(1):
                # Excess token1: sell delta1 for token0
                delta1 = int((a1_val - ratio_1_to_0 * a0_val) / (Decimal(1) + ratio_1_to_0 * keep_frac))
                delta1 = max(0, min(delta1, avail1))
                net_token0_raw = int((Decimal(delta1) / raw_price) * keep_frac)
                if delta1 > 0 and net_token0_raw > 0:
                    swap_performed = True
                    swap_cost_token1 = token1.to_human(delta1) * effective_cost_rate
                    avail1 -= delta1
                    avail0 += net_token0_raw
        elif u0_val == 0 and u1_val > 0 and avail0 > 0:
            # Range completely below current price (100% token1 needed)
            delta0 = avail0
            net_token1_raw = int(Decimal(delta0) * raw_price * (Decimal(1) - effective_cost_rate))
            if net_token1_raw > 0:
                swap_performed = True
                swap_cost_token1 = token0.to_human(delta0) * human_price * effective_cost_rate
                avail0 = 0
                avail1 += net_token1_raw
        elif u1_val == 0 and u0_val > 0 and avail1 > 0:
            # Range completely above current price (100% token0 needed)
            delta1 = avail1
            net_token0_raw = int((Decimal(delta1) / raw_price) * (Decimal(1) - effective_cost_rate))
            if net_token0_raw > 0:
                swap_performed = True
                swap_cost_token1 = token1.to_human(delta1) * effective_cost_rate
                avail1 = 0
                avail0 += net_token0_raw

    new_liq = get_liquidity_for_amounts(sqrt_price_x96, sqrt_lower, sqrt_upper, avail0, avail1)
    if new_liq == 0:
        return 0, 0, avail0, avail1, 0, swap_performed, swap_cost_token1

    # Ensure protocol round-up mint amounts fit within available integer balances
    used0, used1 = get_amounts_for_liquidity(sqrt_price_x96, sqrt_lower, sqrt_upper, new_liq, round_up=True)
    while new_liq > 0 and (used0 > avail0 or used1 > avail1):
        new_liq -= 1
        if new_liq == 0:
            used0, used1 = 0, 0
            break
        used0, used1 = get_amounts_for_liquidity(sqrt_price_x96, sqrt_lower, sqrt_upper, new_liq, round_up=True)

    unallocated0 = avail0 - used0
    unallocated1 = avail1 - used1
    return used0, used1, unallocated0, unallocated1, new_liq, swap_performed, swap_cost_token1
