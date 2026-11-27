"""Pure domain indicator calculation: deviation, depth, dispersion, outlier quarantine, and risk scoring."""

from __future__ import annotations

import statistics
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from ..config import EngineConfig
from ..models import (
    SCHEMA_VERSION,
    NormalizedPoolDepthObservation,
    NormalizedPriceObservation,
    NormalizedReserveAttestation,
    ObservationStatus,
    RiskIndicatorSnapshot,
    RiskRegime,
    deterministic_id,
    format_utc_timestamp,
)
from ..observability import DiagnosticCounters


def _clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, value))


def _quarantine_manipulated_outliers(
    fresh_prices: List[NormalizedPriceObservation],
    peg_target: Decimal,
    config: EngineConfig,
    counters: Optional[DiagnosticCounters] = None,
) -> Tuple[List[NormalizedPriceObservation], List[NormalizedPriceObservation]]:
    """Detect and quarantine single-venue manipulated/spoofed prints using robust median + MAD.

    Only quarantines strict minority outliers (< 50% of fresh venues) so genuine broad-market
    depegs across multiple venues are never discarded.
    """
    if len(fresh_prices) < 3:
        return list(fresh_prices), []

    prices_float = [float(obs.price_usd) for obs in fresh_prices]
    med = statistics.median(prices_float)
    abs_devs = [abs(p - med) for p in prices_float]
    mad = statistics.median(abs_devs)

    bps_floor_price = float(peg_target) * (config.consensus.outlier_abs_bps_floor / 10_000.0)
    threshold = max(config.consensus.outlier_mad_multiplier * mad, bps_floor_price)

    outliers: List[NormalizedPriceObservation] = []
    clean: List[NormalizedPriceObservation] = []
    for obs, p_val in zip(fresh_prices, prices_float):
        if abs(p_val - med) > threshold:
            outliers.append(obs)
        else:
            clean.append(obs)

    # Guardrail: only quarantine if outliers are a strict minority of fresh venues
    if outliers and len(outliers) < len(fresh_prices) / 2.0:
        if counters is not None:
            counters.manipulated_outliers_quarantined += len(outliers)
        return clean, outliers
    return list(fresh_prices), []


def compute_risk_indicators(
    *,
    stablecoin: str,
    window_id: str,
    evaluation_timestamp: datetime,
    normalized_prices: List[NormalizedPriceObservation],
    normalized_pools: List[NormalizedPoolDepthObservation],
    normalized_attestations: List[NormalizedReserveAttestation],
    config: EngineConfig,
    counters: Optional[DiagnosticCounters] = None,
) -> RiskIndicatorSnapshot:
    """Compute transparent multi-source peg deviation, depth, venue dispersion, and composite risk."""
    spec = config.get_stablecoin(stablecoin)
    peg_float = float(spec.peg_target_usd)

    coin_prices = [p for p in normalized_prices if p.stablecoin == spec.symbol]
    coin_pools = [p for p in normalized_pools if p.stablecoin == spec.symbol]
    coin_atts = [a for a in normalized_attestations if a.stablecoin == spec.symbol]

    stale_obs = [p for p in coin_prices if p.status == ObservationStatus.STALE]
    unfinalized_obs = [p for p in coin_prices if p.status == ObservationStatus.UNFINALIZED]
    fresh_candidates = [p for p in coin_prices if p.status == ObservationStatus.FRESH]

    # Deduplicate by venue keeping the newest fresh observation per venue
    latest_by_venue: Dict[str, NormalizedPriceObservation] = {}
    for obs in fresh_candidates:
        prev = latest_by_venue.get(obs.venue)
        if prev is None or obs.source_timestamp > prev.source_timestamp:
            latest_by_venue[obs.venue] = obs
    deduped_fresh = sorted(latest_by_venue.values(), key=lambda o: o.venue)

    clean_fresh, quarantined_obs = _quarantine_manipulated_outliers(
        deduped_fresh, spec.peg_target_usd, config, counters
    )

    fresh_venue_names = sorted({o.venue for o in clean_fresh})
    stale_venues = sorted({o.venue for o in stale_obs})
    unfinalized_venues = sorted({o.venue for o in unfinalized_obs})
    quarantined_venues = sorted({o.venue for o in quarantined_obs})

    expected_set = set(spec.expected_venues)
    missing_venues = sorted(expected_set - set(fresh_venue_names))
    if counters is not None and missing_venues:
        counters.missing_venues_detected += len(missing_venues)

    expected_count = len(spec.expected_venues)
    fresh_count = len(clean_fresh)
    # Coverage counts expected venues that produced a clean fresh quote
    covered_expected = len(expected_set.intersection(fresh_venue_names))
    venue_coverage_ratio = round(covered_expected / expected_count, 6) if expected_count > 0 else 0.0

    quorum_met = fresh_count >= config.consensus.min_fresh_venues
    if not quorum_met and counters is not None:
        counters.quorum_failures += 1

    consensus_price: Optional[float] = None
    median_price: Optional[float] = None
    peg_deviation_bps: Optional[float] = None
    abs_peg_deviation_bps: Optional[float] = None
    median_deviation_bps: Optional[float] = None
    venue_spread_bps: Optional[float] = None
    venue_mad_bps: Optional[float] = None
    latest_source_ts: Optional[datetime] = None

    if clean_fresh:
        latest_source_ts = max(o.source_timestamp for o in clean_fresh)
        fresh_price_floats = [float(o.price_usd) for o in clean_fresh]
        median_price = round(statistics.median(fresh_price_floats), 9)

        # Depth-weighted consensus price using exact Decimal math where positive depth exists
        total_depth = sum((o.quote_depth_usd for o in clean_fresh), Decimal(0))
        if total_depth > 0:
            weighted_sum = sum((o.price_usd * o.quote_depth_usd for o in clean_fresh), Decimal(0))
            consensus_price = round(float(weighted_sum / total_depth), 9)
        else:
            consensus_price = median_price

        peg_deviation_bps = round(((consensus_price - peg_float) / peg_float) * 10_000.0, 6)
        abs_peg_deviation_bps = round(abs(peg_deviation_bps), 6)
        median_deviation_bps = round(((median_price - peg_float) / peg_float) * 10_000.0, 6)

        venue_spread_bps = round(
            ((max(fresh_price_floats) - min(fresh_price_floats)) / peg_float) * 10_000.0, 6
        )
        mad_price = statistics.median([abs(p - median_price) for p in fresh_price_floats])
        venue_mad_bps = round((mad_price / peg_float) * 10_000.0, 6)

    # Pool depth & liquidity indicators (fresh finalized pools only)
    fresh_pools = [p for p in coin_pools if p.status == ObservationStatus.FRESH]
    aggregate_depth_usd = round(sum(float(p.usable_depth_2pct_usd) for p in fresh_pools), 2)
    if fresh_pools:
        depth_drawdown_pct = round(
            max(0.0, ((spec.baseline_depth_usd - aggregate_depth_usd) / spec.baseline_depth_usd) * 100.0),
            6,
        )
        max_pool_imbalance_ratio = round(max(p.imbalance_ratio for p in fresh_pools), 6)
        slippage_proxy_bps: Optional[float] = (
            round((config.consensus.reference_trade_usd / aggregate_depth_usd) * 200.0, 6)
            if aggregate_depth_usd > 0
            else None
        )
    else:
        depth_drawdown_pct = 0.0
        max_pool_imbalance_ratio = 0.5
        slippage_proxy_bps = None

    # Reserve attestation metrics (most recent report_timestamp)
    latest_att: Optional[NormalizedReserveAttestation] = None
    if coin_atts:
        latest_att = max(coin_atts, key=lambda a: a.report_timestamp)
        backing_ratio: Optional[float] = latest_att.backing_ratio
        liquid_reserve_ratio: Optional[float] = latest_att.liquid_reserve_ratio
        attestation_age_days: Optional[float] = latest_att.attestation_age_days
        attestation_caveat = (
            f"Attestation {latest_att.attestation_id} is {latest_att.attestation_age_days:.1f} days old "
            f"({latest_att.scope_note}); delayed snapshot is not a real-time solvency guarantee."
        )
    else:
        backing_ratio = None
        liquid_reserve_ratio = None
        attestation_age_days = None
        attestation_caveat = (
            "No public reserve attestation provided for this evaluation window; solvency unverified."
        )

    # Transparent bounded [0, 100] sub-scores
    t = config.risk_thresholds
    if abs_peg_deviation_bps is not None:
        deviation_score = _clamp((abs_peg_deviation_bps / t.deviation_critical_bps) * 100.0)
    else:
        deviation_score = 100.0  # Total blind spot (no fresh price)

    if fresh_pools:
        imbalance_excess = max(0.0, max_pool_imbalance_ratio - 0.50) / (t.imbalance_critical_ratio - 0.50)
        depth_liquidity_score = _clamp(
            0.50 * _clamp(depth_drawdown_pct) + 0.50 * _clamp(imbalance_excess * 100.0)
        )
    else:
        depth_liquidity_score = 0.0

    spread_component = (
        _clamp((venue_spread_bps / t.dispersion_critical_bps) * 100.0)
        if venue_spread_bps is not None
        else 100.0
    )
    coverage_penalty = _clamp((1.0 - venue_coverage_ratio) * 100.0)
    dispersion_score = _clamp(0.70 * spread_component + 0.30 * coverage_penalty)

    if latest_att is not None:
        backing_deficit = _clamp(max(0.0, (1.0 - latest_att.backing_ratio) * 1000.0))
        illiquidity = _clamp(max(0.0, (1.0 - latest_att.liquid_reserve_ratio) * 100.0))
        staleness = _clamp(
            (latest_att.attestation_age_days / float(config.freshness.max_attestation_age_days)) * 100.0
        )
        reserve_transparency_score = _clamp(0.50 * backing_deficit + 0.30 * illiquidity + 0.20 * staleness)
    else:
        reserve_transparency_score = 50.0  # Unobserved reserve attestation carries neutral-elevated transparency risk

    w = config.risk_weights
    composite_risk_score = round(
        _clamp(
            w.deviation * deviation_score
            + w.depth_liquidity * depth_liquidity_score
            + w.venue_dispersion * dispersion_score
            + w.reserve_transparency * reserve_transparency_score
        ),
        6,
    )

    if not quorum_met:
        risk_regime = RiskRegime.DEGRADED_DATA
    elif composite_risk_score >= t.critical_score:
        risk_regime = RiskRegime.CRITICAL
    elif composite_risk_score >= t.warning_score:
        risk_regime = RiskRegime.WARNING
    elif composite_risk_score >= t.elevated_score:
        risk_regime = RiskRegime.ELEVATED
    else:
        risk_regime = RiskRegime.NORMAL

    evidence_refs: Dict[str, Any] = {
        "fresh_observations": [
            {
                "observation_id": o.observation_id,
                "venue": o.venue,
                "price_usd": float(o.price_usd),
                "quote_depth_usd": float(o.quote_depth_usd),
                "source_timestamp": format_utc_timestamp(o.source_timestamp),
                "age_seconds": o.age_seconds,
                "finality": o.finality.value,
            }
            for o in clean_fresh
        ],
        "stale_observations": [
            {
                "observation_id": o.observation_id,
                "venue": o.venue,
                "source_timestamp": format_utc_timestamp(o.source_timestamp),
                "age_seconds": o.age_seconds,
                "reason": o.rejection_reason,
            }
            for o in stale_obs
        ],
        "quarantined_observations": [
            {
                "observation_id": o.observation_id,
                "venue": o.venue,
                "price_usd": float(o.price_usd),
                "source_timestamp": format_utc_timestamp(o.source_timestamp),
                "reason": "Quarantined as manipulated/outlier deviation from fresh consensus median.",
            }
            for o in quarantined_obs
        ],
        "unfinalized_observations": [
            {
                "observation_id": o.observation_id,
                "venue": o.venue,
                "finality": o.finality.value,
                "source_timestamp": format_utc_timestamp(o.source_timestamp),
                "reason": o.rejection_reason,
            }
            for o in unfinalized_obs
        ],
        "fresh_pools": [
            {
                "observation_id": p.observation_id,
                "venue": p.venue,
                "pool_id": p.pool_id,
                "usable_depth_2pct_usd": float(p.usable_depth_2pct_usd),
                "imbalance_ratio": p.imbalance_ratio,
                "source_timestamp": format_utc_timestamp(p.source_timestamp),
            }
            for p in fresh_pools
        ],
        "attestation_ref": (
            {
                "attestation_id": latest_att.attestation_id,
                "report_timestamp": format_utc_timestamp(latest_att.report_timestamp),
                "backing_ratio": latest_att.backing_ratio,
                "liquid_reserve_ratio": latest_att.liquid_reserve_ratio,
            }
            if latest_att is not None
            else None
        ),
    }

    snapshot_id = deterministic_id(
        "snap",
        {
            "stablecoin": spec.symbol,
            "window_id": window_id,
            "evaluation_timestamp": format_utc_timestamp(evaluation_timestamp),
            "fresh_obs_ids": [o.observation_id for o in clean_fresh],
            "pool_obs_ids": [p.observation_id for p in fresh_pools],
            "composite_risk_score": composite_risk_score,
        },
    )

    if counters is not None:
        counters.snapshots_computed += 1

    return RiskIndicatorSnapshot(
        snapshot_id=snapshot_id,
        schema_version=SCHEMA_VERSION,
        window_id=window_id,
        stablecoin=spec.symbol,
        evaluation_timestamp=evaluation_timestamp,
        latest_source_timestamp=latest_source_ts,
        quorum_met=quorum_met,
        consensus_price_usd=consensus_price,
        median_price_usd=median_price,
        peg_deviation_bps=peg_deviation_bps,
        abs_peg_deviation_bps=abs_peg_deviation_bps,
        median_deviation_bps=median_deviation_bps,
        venue_spread_bps=venue_spread_bps,
        venue_mad_bps=venue_mad_bps,
        fresh_venue_count=fresh_count,
        expected_venue_count=expected_count,
        missing_venues=missing_venues,
        stale_venues=stale_venues,
        quarantined_venues=quarantined_venues,
        unfinalized_venues=unfinalized_venues,
        venue_coverage_ratio=venue_coverage_ratio,
        aggregate_depth_usd=aggregate_depth_usd,
        depth_drawdown_pct=depth_drawdown_pct,
        max_pool_imbalance_ratio=max_pool_imbalance_ratio,
        slippage_proxy_bps=slippage_proxy_bps,
        backing_ratio=backing_ratio,
        liquid_reserve_ratio=liquid_reserve_ratio,
        attestation_age_days=attestation_age_days,
        attestation_caveat=attestation_caveat,
        deviation_score=round(deviation_score, 6),
        depth_liquidity_score=round(depth_liquidity_score, 6),
        dispersion_score=round(dispersion_score, 6),
        reserve_transparency_score=round(reserve_transparency_score, 6),
        composite_risk_score=composite_risk_score,
        risk_regime=risk_regime,
        evidence_refs=evidence_refs,
    )
