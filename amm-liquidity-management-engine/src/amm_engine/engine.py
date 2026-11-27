"""Simulation orchestration engine connecting pool math, policies, and diagnostics."""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from .errors import AMMStateError, AMMValidationError
from .math_clmm import get_amounts_for_liquidity, get_liquidity_for_amounts, tick_to_sqrt_price_x96
from .models import (
    SCHEMA_VERSION,
    DiagnosticCounters,
    EvaluationMetrics,
    PolicyConfig,
    PoolConfig,
    PositionSnapshot,
    RebalanceCostModel,
    RebalanceEvent,
    SimulationResult,
    SwapEvent,
    SwapExecutionResult,
    TickRange,
)
from .policies import build_centered_tick_range, evaluate_policy, realign_inventory_for_range
from .pool import ConcentratedLiquidityPool
from .validation import (
    compute_canonical_hash,
    validate_cost_model,
    validate_policy_config,
    validate_pool_config,
    validate_swap_sequence,
    validate_tick_range,
)

logger = logging.getLogger("amm_engine")


def _emit_structured_log(event_type: str, payload: Dict[str, object]) -> None:
    if logger.isEnabledFor(logging.INFO):
        record = {"event": event_type, **payload}
        logger.info(json.dumps(record, sort_keys=True))


def run_simulation(
    pool_config: PoolConfig,
    policy_config: PolicyConfig,
    swaps: Sequence[SwapEvent],
    *,
    initial_range: Optional[TickRange] = None,
    initial_liquidity: Optional[int] = None,
    initial_amount0: Optional[int] = None,
    initial_amount1: Optional[int] = None,
    cost_model: Optional[RebalanceCostModel] = None,
) -> SimulationResult:
    """Run a deterministic single-policy simulation over a canonical swap stream."""
    validate_pool_config(pool_config)
    validate_policy_config(policy_config, pool_config.tick_spacing)
    effective_cost_model = cost_model if cost_model is not None else RebalanceCostModel()
    validate_cost_model(effective_cost_model)
    validate_swap_sequence(swaps, require_finalized=pool_config.require_finalized)

    pool = ConcentratedLiquidityPool(pool_config)
    if initial_range is None:
        start_range = build_centered_tick_range(
            pool.tick, policy_config.half_width_ticks, pool_config.tick_spacing
        )
    else:
        validate_tick_range(initial_range, pool_config.tick_spacing)
        start_range = initial_range

    sqrt_lower = tick_to_sqrt_price_x96(start_range.tick_lower)
    sqrt_upper = tick_to_sqrt_price_x96(start_range.tick_upper)

    # Determine initial liquidity & unallocated dust from either explicit L or token budget
    if initial_liquidity is not None:
        if initial_liquidity <= 0:
            raise AMMValidationError("initial_liquidity must be positive", code="INVALID_LIQUIDITY")
        liq_to_mint = initial_liquidity
        _, dep0, dep1 = pool.mint_position("pos-0", start_range, liq_to_mint)
        unalloc0 = 0
        unalloc1 = 0
        total_init_0 = dep0
        total_init_1 = dep1
    elif initial_amount0 is not None and initial_amount1 is not None:
        if initial_amount0 < 0 or initial_amount1 < 0 or (initial_amount0 == 0 and initial_amount1 == 0):
            raise AMMValidationError(
                "Initial token budgets must be non-negative with at least one positive",
                code="INVALID_INITIAL_CAPITAL",
            )
        liq_to_mint = get_liquidity_for_amounts(
            pool.sqrt_price_x96, sqrt_lower, sqrt_upper, initial_amount0, initial_amount1
        )
        if liq_to_mint <= 0:
            raise AMMValidationError(
                "Initial token budgets are too small to mint >= 1 liquidity unit in initial range",
                code="INSUFFICIENT_INITIAL_CAPITAL",
            )
        req0, req1 = get_amounts_for_liquidity(
            pool.sqrt_price_x96, sqrt_lower, sqrt_upper, liq_to_mint, round_up=True
        )
        while liq_to_mint > 0 and (req0 > initial_amount0 or req1 > initial_amount1):
            liq_to_mint -= 1
            if liq_to_mint == 0:
                raise AMMValidationError(
                    "Initial token budgets insufficient after protocol round-up",
                    code="INSUFFICIENT_INITIAL_CAPITAL",
                )
            req0, req1 = get_amounts_for_liquidity(
                pool.sqrt_price_x96, sqrt_lower, sqrt_upper, liq_to_mint, round_up=True
            )
        _, dep0, dep1 = pool.mint_position("pos-0", start_range, liq_to_mint)
        unalloc0 = initial_amount0 - dep0
        unalloc1 = initial_amount1 - dep1
        total_init_0 = initial_amount0
        total_init_1 = initial_amount1
    else:
        raise AMMValidationError(
            "Provide either initial_liquidity or both initial_amount0 and initial_amount1",
            code="MISSING_INITIAL_CAPITAL",
        )

    input_fingerprint = compute_canonical_hash(
        {
            "schema_version": SCHEMA_VERSION,
            "pool_config": pool_config.to_dict(),
            "policy_config": policy_config.to_dict(),
            "cost_model": effective_cost_model.to_dict(),
            "initial_range": start_range.to_dict(),
            "initial_amount0": str(total_init_0),
            "initial_amount1": str(total_init_1),
            "swaps": [s.to_dict() for s in swaps],
        }
    )
    run_id = f"run-{input_fingerprint[:12]}"

    _emit_structured_log(
        "simulation_started",
        {
            "run_id": run_id,
            "policy": policy_config.name,
            "pool_id": pool_config.pool_id,
            "swap_count": len(swaps),
        },
    )

    initial_price = pool.human_price
    initial_value_token1 = pool.value_in_token1(total_init_0, total_init_1, price=initial_price)

    active_pos_id = "pos-0"
    position_counter = 0
    # Cumulative fees earned across all positions (for fee income attribution)
    cumulative_collected_fees_0 = 0
    cumulative_collected_fees_1 = 0
    # Fees held as external cash (not compounded back into LP inventory)
    cash_fees_0 = 0
    cash_fees_1 = 0

    cumulative_gas_cost_token1 = Decimal(0)
    cumulative_swap_cost_token1 = Decimal(0)

    rebalances: List[RebalanceEvent] = []
    snapshots: List[PositionSnapshot] = []
    swap_results: List[SwapExecutionResult] = []
    warnings: List[str] = []

    steps_since_rebalance = 0
    tick_boundary_crossings = 0
    steps_in_range = 0
    steps_out_of_range = 0
    rebalances_skipped_cooldown = 0
    zero_fee_swaps = 0

    def _capture_snapshot(step_index: int, timestamp_s: int, event_id: str) -> PositionSnapshot:
        pos = pool.positions[active_pos_id]
        cur_price = pool.human_price
        a0, a1 = pool.get_position_amounts(active_pos_id)
        uncol0, uncol1 = pool.get_position_uncollected_fees(active_pos_id)

        inv_val = pool.value_in_token1(a0 + unalloc0, a1 + unalloc1, price=cur_price)
        total_fee_val = pool.value_in_token1(
            cumulative_collected_fees_0 + uncol0,
            cumulative_collected_fees_1 + uncol1,
            price=cur_price,
        )
        uncompounded_fee_val = pool.value_in_token1(
            cash_fees_0 + uncol0,
            cash_fees_1 + uncol1,
            price=cur_price,
        )
        hodl_val = pool.value_in_token1(total_init_0, total_init_1, price=cur_price)
        il_val = inv_val - hodl_val
        net_val = inv_val + uncompounded_fee_val - cumulative_gas_cost_token1
        net_pnl = net_val - initial_value_token1
        pnl_vs_hodl = net_val - hodl_val

        return PositionSnapshot(
            step_index=step_index,
            timestamp_s=timestamp_s,
            event_id=event_id,
            sqrt_price_x96=pool.sqrt_price_x96,
            tick=pool.tick,
            price_token1_per_token0=cur_price,
            tick_lower=pos.tick_range.tick_lower,
            tick_upper=pos.tick_range.tick_upper,
            in_range=pos.tick_range.contains_tick(pool.tick),
            liquidity=pos.liquidity,
            amount0=a0,
            amount1=a1,
            unallocated_0=unalloc0,
            unallocated_1=unalloc1,
            uncollected_fees_0=uncol0,
            uncollected_fees_1=uncol1,
            collected_fees_0=cumulative_collected_fees_0,
            collected_fees_1=cumulative_collected_fees_1,
            inventory_value_token1=inv_val,
            fee_income_token1=total_fee_val,
            cumulative_rebalance_cost_token1=cumulative_gas_cost_token1 + cumulative_swap_cost_token1,
            hodl_value_token1=hodl_val,
            impermanent_loss_token1=il_val,
            net_value_token1=net_val,
            net_pnl_token1=net_pnl,
            pnl_vs_hodl_token1=pnl_vs_hodl,
        )

    start_ts = swaps[0].timestamp_s if swaps else 0
    snapshots.append(_capture_snapshot(0, start_ts, "init"))

    for step_idx, swap in enumerate(swaps, start=1):
        swap_res = pool.apply_swap(swap)
        swap_results.append(swap_res)
        tick_boundary_crossings += len(swap_res.ticks_crossed)
        if swap_res.fee_amount == 0:
            zero_fee_swaps += 1

        cur_pos = pool.positions[active_pos_id]
        if cur_pos.tick_range.contains_tick(pool.tick):
            steps_in_range += 1
        else:
            steps_out_of_range += 1

        steps_since_rebalance += 1

        decision, skipped_cooldown = evaluate_policy(
            policy_config,
            step_index=step_idx,
            steps_since_last_rebalance=steps_since_rebalance,
            current_tick=pool.tick,
            current_range=cur_pos.tick_range,
            tick_spacing=pool_config.tick_spacing,
        )
        if skipped_cooldown:
            rebalances_skipped_cooldown += 1

        if decision.should_rebalance and decision.target_range is not None:
            old_range = cur_pos.tick_range
            new_range = decision.target_range

            # 1. Burn active position and collect accrued fees
            burned0, burned1 = pool.burn_position(active_pos_id)
            fee0, fee1 = pool.collect_fees(active_pos_id)
            cumulative_collected_fees_0 += fee0
            cumulative_collected_fees_1 += fee1

            avail0 = burned0 + unalloc0
            avail1 = burned1 + unalloc1
            if policy_config.compound_fees:
                avail0 += fee0
                avail1 += fee1
            else:
                cash_fees_0 += fee0
                cash_fees_1 += fee1

            # 2. Realign inventory to target range ratio with explicit swap cost
            (
                used0,
                used1,
                new_unalloc0,
                new_unalloc1,
                new_liq,
                swap_performed,
                swap_cost_token1,
            ) = realign_inventory_for_range(
                avail0,
                avail1,
                pool.sqrt_price_x96,
                new_range,
                pool_config.token0,
                pool_config.token1,
                effective_cost_model,
            )

            gas_cost_token1 = effective_cost_model.gas_cost_in_token1(include_swap=swap_performed)
            total_rebal_cost = gas_cost_token1 + swap_cost_token1
            cumulative_gas_cost_token1 += gas_cost_token1
            cumulative_swap_cost_token1 += swap_cost_token1

            if new_liq <= 0:
                warnings.append(
                    f"Step {step_idx}: Rebalance produced zero mintable liquidity; inventory kept unallocated."
                )
                unalloc0 = avail0
                unalloc1 = avail1
                dep0, dep1 = 0, 0
            else:
                position_counter += 1
                active_pos_id = f"pos-{position_counter}"
                _, dep0, dep1 = pool.mint_position(active_pos_id, new_range, new_liq)
                if dep0 != used0 or dep1 != used1:
                    raise AMMStateError(
                        "Rebalance mint amount reconciliation mismatch",
                        code="REBALANCE_MINT_MISMATCH",
                        details={"dep0": dep0, "used0": used0, "dep1": dep1, "used1": used1},
                    )
                unalloc0 = new_unalloc0
                unalloc1 = new_unalloc1

            rebal_event = RebalanceEvent(
                step_index=step_idx,
                timestamp_s=swap.timestamp_s,
                reason=decision.reason,
                old_range=old_range,
                new_range=new_range,
                current_tick=pool.tick,
                price_token1_per_token0=pool.human_price,
                amount0_before=avail0,
                amount1_before=avail1,
                amount0_after=dep0,
                amount1_after=dep1,
                unallocated_0=unalloc0,
                unallocated_1=unalloc1,
                fees_collected_0=fee0,
                fees_collected_1=fee1,
                swap_performed=swap_performed,
                gas_cost_token1=gas_cost_token1,
                swap_cost_token1=swap_cost_token1,
                total_cost_token1=total_rebal_cost,
                new_liquidity=new_liq,
            )
            rebalances.append(rebal_event)
            steps_since_rebalance = 0

            _emit_structured_log(
                "rebalance_executed",
                {
                    "run_id": run_id,
                    "step": step_idx,
                    "reason": decision.reason,
                    "gas_cost_token1": str(gas_cost_token1),
                    "swap_cost_token1": str(swap_cost_token1),
                },
            )

        snapshots.append(_capture_snapshot(step_idx, swap.timestamp_s, swap.event_id))

    final_snap = snapshots[-1]

    # Compute max drawdown over net_value_token1 curve
    peak = snapshots[0].net_value_token1
    max_dd = Decimal(0)
    for snap in snapshots:
        if snap.net_value_token1 > peak:
            peak = snap.net_value_token1
        if peak > 0:
            dd = (peak - snap.net_value_token1) / peak * Decimal("100")
            if dd > max_dd:
                max_dd = dd

    total_steps = len(swaps)
    if total_steps > 0:
        time_in_range_pct = Decimal(steps_in_range) / Decimal(total_steps) * Decimal("100")
    else:
        time_in_range_pct = Decimal("100") if snapshots[0].in_range else Decimal("0")

    if initial_value_token1 > 0:
        net_return_pct = (final_snap.net_pnl_token1 / initial_value_token1) * Decimal("100")
        hodl_return_pct = (
            (final_snap.hodl_value_token1 - initial_value_token1) / initial_value_token1
        ) * Decimal("100")
        excess_return_pct = net_return_pct - hodl_return_pct
    else:
        net_return_pct = Decimal(0)
        hodl_return_pct = Decimal(0)
        excess_return_pct = Decimal(0)

    metrics = EvaluationMetrics(
        policy_name=policy_config.name,
        policy_type=policy_config.policy_type,
        initial_value_token1=initial_value_token1,
        final_inventory_value_token1=final_snap.inventory_value_token1,
        total_fee_income_token1=final_snap.fee_income_token1,
        total_rebalance_gas_cost_token1=cumulative_gas_cost_token1,
        total_rebalance_swap_cost_token1=cumulative_swap_cost_token1,
        total_rebalance_cost_token1=cumulative_gas_cost_token1 + cumulative_swap_cost_token1,
        final_hodl_value_token1=final_snap.hodl_value_token1,
        final_impermanent_loss_token1=final_snap.impermanent_loss_token1,
        final_net_value_token1=final_snap.net_value_token1,
        net_pnl_token1=final_snap.net_pnl_token1,
        net_return_pct=net_return_pct,
        hodl_return_pct=hodl_return_pct,
        pnl_vs_hodl_token1=final_snap.pnl_vs_hodl_token1,
        excess_return_vs_hodl_pct=excess_return_pct,
        time_in_range_pct=time_in_range_pct,
        rebalance_count=len(rebalances),
        max_drawdown_pct=max_dd,
    )

    diagnostics = DiagnosticCounters(
        swaps_processed=len(swaps),
        tick_boundary_crossings=tick_boundary_crossings,
        steps_in_range=steps_in_range,
        steps_out_of_range=steps_out_of_range,
        rebalances_executed=len(rebalances),
        rebalances_skipped_cooldown=rebalances_skipped_cooldown,
        zero_fee_swaps=zero_fee_swaps,
        warnings=tuple(warnings),
    )

    _emit_structured_log(
        "simulation_completed",
        {
            "run_id": run_id,
            "policy": policy_config.name,
            "net_pnl_token1": str(metrics.net_pnl_token1),
            "rebalance_count": metrics.rebalance_count,
        },
    )

    return SimulationResult(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        input_hash=input_fingerprint,
        pool_config=pool_config,
        policy_config=policy_config,
        cost_model=effective_cost_model,
        initial_amount0=total_init_0,
        initial_amount1=total_init_1,
        metrics=metrics,
        diagnostics=diagnostics,
        rebalances=tuple(rebalances),
        snapshots=tuple(snapshots),
        swap_results=tuple(swap_results),
    )


def compare_policies(
    pool_config: PoolConfig,
    policies: Sequence[PolicyConfig],
    swaps: Sequence[SwapEvent],
    *,
    initial_range: Optional[TickRange] = None,
    initial_liquidity: Optional[int] = None,
    initial_amount0: Optional[int] = None,
    initial_amount1: Optional[int] = None,
    cost_model: Optional[RebalanceCostModel] = None,
) -> List[SimulationResult]:
    """Evaluate multiple range policies on identical initial state, pool, and swap stream."""
    if not policies:
        raise AMMValidationError("At least one PolicyConfig is required for comparison", code="EMPTY_POLICIES")
    return [
        run_simulation(
            pool_config,
            policy,
            swaps,
            initial_range=initial_range,
            initial_liquidity=initial_liquidity,
            initial_amount0=initial_amount0,
            initial_amount1=initial_amount1,
            cost_model=cost_model,
        )
        for policy in policies
    ]
