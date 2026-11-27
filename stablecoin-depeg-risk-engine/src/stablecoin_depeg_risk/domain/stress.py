"""Deterministic and fixed-seed stochastic redemption & contagion stress engine."""

from __future__ import annotations

import math
import random
from typing import Dict, List, Optional

from ..models import (
    ContagionImpact,
    ContractValidationError,
    RedemptionProfile,
    RedemptionStressRequest,
    RedemptionStressResult,
    deterministic_id,
)
from ..observability import DiagnosticCounters


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return sorted_vals[lo]
    frac = rank - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _compute_single_path_depeg_bps(
    *,
    profile: RedemptionProfile,
    redemption_wave_pct: float,
    horizon_days: int,
    rail_impairment_pct: float,
    secondary_shrink_pct: float,
) -> float:
    """Compute structural depeg severity in basis points for one redemption stress realization."""
    wave_pct = max(0.0, min(1.0, redemption_wave_pct))
    rail_imp = max(0.0, min(1.0, rail_impairment_pct))
    sec_shrink = max(0.0, min(0.99, secondary_shrink_pct))

    total_demand = profile.circulating_supply_usd * wave_pct
    effective_primary_capacity = (
        profile.daily_redemption_capacity_usd * (1.0 - rail_imp) * horizon_days
    )
    queue_overflow = max(0.0, total_demand - effective_primary_capacity)
    liquid_shortfall = max(0.0, total_demand - profile.liquid_reserves_usd)

    stressed_secondary_depth = max(1.0, profile.secondary_market_depth_usd * (1.0 - sec_shrink))
    overflow_ratio = queue_overflow / stressed_secondary_depth

    # 1. Base redemption & settlement latency friction
    latency_friction_bps = (profile.settlement_latency_hours / 24.0) * 8.0 * (1.0 + rail_imp)
    base_friction_bps = profile.redemption_fee_bps + latency_friction_bps

    # 2. Secondary-market liquidity impact (concave + linear depth impact)
    secondary_impact_bps = (
        (35.0 * math.sqrt(overflow_ratio) + 12.0 * overflow_ratio) if overflow_ratio > 0.0 else 0.0
    )

    # 3. Fire-sale liquidation haircut when liquid reserves are exhausted
    shortfall_share = liquid_shortfall / profile.circulating_supply_usd
    fire_sale_bps = shortfall_share * profile.fire_sale_haircut_bps * profile.panic_multiplier

    # 4. Direct solvency impairment if total demand exceeds realizable liquid + haircutted illiquid reserves
    realizable_reserves = profile.liquid_reserves_usd + profile.illiquid_reserves_usd * max(
        0.0, 1.0 - (profile.fire_sale_haircut_bps / 10_000.0)
    )
    insolvency_gap = max(0.0, total_demand - realizable_reserves)
    insolvency_bps = (insolvency_gap / profile.circulating_supply_usd) * 10_000.0

    total_bps = base_friction_bps + secondary_impact_bps + fire_sale_bps + insolvency_bps
    return min(9900.0, max(0.0, total_bps))


def run_redemption_stress(
    request: RedemptionStressRequest,
    profile: RedemptionProfile,
    contagion_matrix: Dict[str, Dict[str, float]],
    *,
    volatility_scale: float = 0.15,
    counters: Optional[DiagnosticCounters] = None,
) -> RedemptionStressResult:
    """Execute deterministic and fixed-seed Monte Carlo redemption/contagion stress test."""
    if request.stablecoin != profile.stablecoin:
        raise ContractValidationError(
            "ERR_INCONSISTENT_STATE",
            "stablecoin",
            f"Stress request asset '{request.stablecoin}' does not match profile '{profile.stablecoin}'.",
        )

    total_demand = profile.circulating_supply_usd * request.redemption_wave_pct
    effective_daily_capacity = profile.daily_redemption_capacity_usd * (
        1.0 - request.banking_rail_impairment_pct
    )
    effective_primary_capacity = effective_daily_capacity * request.horizon_days
    liquid_shortfall = max(0.0, total_demand - profile.liquid_reserves_usd)
    queue_overflow = max(0.0, total_demand - effective_primary_capacity)

    det_depeg_bps = round(
        _compute_single_path_depeg_bps(
            profile=profile,
            redemption_wave_pct=request.redemption_wave_pct,
            horizon_days=request.horizon_days,
            rail_impairment_pct=request.banking_rail_impairment_pct,
            secondary_shrink_pct=request.secondary_liquidity_shrink_pct,
        ),
        4,
    )
    det_price = round(max(0.01, 1.0 - det_depeg_bps / 10_000.0), 6)

    # Reserve exhaustion day calculation
    exhaustion_day: Optional[int] = None
    if profile.liquid_reserves_usd == 0.0 and total_demand > 0.0:
        exhaustion_day = 1
    elif total_demand > profile.liquid_reserves_usd:
        daily_demand = total_demand / float(request.horizon_days)
        for day in range(1, request.horizon_days + 1):
            if daily_demand * day > profile.liquid_reserves_usd:
                exhaustion_day = day
                break

    # Isolated fixed-seed RNG for reproducible stochastic stress distribution
    rng = random.Random(request.seed)
    mc_samples: List[float] = []
    for _ in range(request.monte_carlo_trials):
        wave_shock = request.redemption_wave_pct * max(0.25, rng.gauss(1.0, volatility_scale))
        rail_shock = request.banking_rail_impairment_pct + rng.gauss(0.0, volatility_scale * 0.5)
        shrink_shock = request.secondary_liquidity_shrink_pct + rng.gauss(0.0, volatility_scale * 0.4)
        sample_bps = _compute_single_path_depeg_bps(
            profile=profile,
            redemption_wave_pct=wave_shock,
            horizon_days=request.horizon_days,
            rail_impairment_pct=rail_shock,
            secondary_shrink_pct=shrink_shock,
        )
        mc_samples.append(sample_bps)

    mc_samples.sort()
    mc_mean = round(sum(mc_samples) / len(mc_samples), 4)
    mc_p95 = round(_percentile(mc_samples, 95.0), 4)
    mc_p99 = round(_percentile(mc_samples, 99.0), 4)
    mc_max = round(mc_samples[-1], 4)

    # Contagion propagation across collateral / liquidity exposure weights
    contagion_impacts: List[ContagionImpact] = []
    exposures = contagion_matrix.get(request.stablecoin, {})
    for target_coin in sorted(exposures.keys()):
        weight = float(exposures[target_coin])
        if weight < 0.0 or weight > 1.0:
            raise ContractValidationError(
                "ERR_OUT_OF_RANGE",
                f"contagion_matrix.{request.stablecoin}.{target_coin}",
                f"Exposure weight must be in [0.0, 1.0], got {weight}.",
            )
        target_bps = round(min(9900.0, det_depeg_bps * weight), 4)
        target_px = round(max(0.01, 1.0 - target_bps / 10_000.0), 6)
        contagion_impacts.append(
            ContagionImpact(
                target_stablecoin=target_coin,
                exposure_weight=weight,
                projected_depeg_bps=target_bps,
                projected_price_usd=target_px,
            )
        )

    boundary_flags: List[str] = []
    if profile.liquid_reserves_usd == 0.0:
        boundary_flags.append("ZERO_LIQUID_RESERVES")
    if request.banking_rail_impairment_pct >= 1.0 or effective_primary_capacity == 0.0:
        boundary_flags.append("RAIL_COMPLETELY_FROZEN")
    if liquid_shortfall > 0.0:
        boundary_flags.append("LIQUID_RESERVES_EXHAUSTED")
    realizable_total = profile.liquid_reserves_usd + profile.illiquid_reserves_usd * (
        1.0 - profile.fire_sale_haircut_bps / 10_000.0
    )
    if total_demand > realizable_total:
        boundary_flags.append("INSOLVENCY_BOUNDARY_BREACHED")

    result_id = deterministic_id(
        "str",
        {
            "scenario_id": request.scenario_id,
            "stablecoin": request.stablecoin,
            "seed": request.seed,
            "trials": request.monte_carlo_trials,
            "det_depeg_bps": det_depeg_bps,
            "mc_p99": mc_p99,
        },
    )

    if counters is not None:
        counters.stress_scenarios_executed += 1

    return RedemptionStressResult(
        result_id=result_id,
        scenario_id=request.scenario_id,
        name=request.name,
        stablecoin=request.stablecoin,
        seed=request.seed,
        monte_carlo_trials=request.monte_carlo_trials,
        horizon_days=request.horizon_days,
        total_redemption_demand_usd=round(total_demand, 2),
        effective_primary_capacity_usd=round(effective_primary_capacity, 2),
        liquid_reserve_shortfall_usd=round(liquid_shortfall, 2),
        queue_overflow_to_secondary_usd=round(queue_overflow, 2),
        deterministic_depeg_bps=det_depeg_bps,
        deterministic_stressed_price_usd=det_price,
        mc_mean_depeg_bps=mc_mean,
        mc_p95_depeg_bps=mc_p95,
        mc_p99_depeg_bps=mc_p99,
        mc_max_depeg_bps=mc_max,
        reserve_exhaustion_day=exhaustion_day,
        contagion_impacts=contagion_impacts,
        boundary_flags=boundary_flags,
        assumptions_note=(
            "Synthetic stylized redemption/contagion simulation using assumed capacity, "
            "haircut, and liquidity shrink parameters; not a solvency guarantee or live execution forecast."
        ),
    )
