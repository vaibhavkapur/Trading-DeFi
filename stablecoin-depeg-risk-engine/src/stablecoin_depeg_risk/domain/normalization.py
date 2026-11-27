"""Pure domain normalization of raw price, pool depth, and reserve attestation inputs.

All boundary integer units are converted using Decimal arithmetic.
Freshness and chain finality gating are strictly enforced so no stale or
unfinalized observation can silently enter consensus calculations.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Iterable, List, Optional

from ..config import EngineConfig
from ..models import (
    CENTS_SCALE,
    MICRO_USD_SCALE,
    ChainFinality,
    NormalizedPoolDepthObservation,
    NormalizedPriceObservation,
    NormalizedReserveAttestation,
    ObservationStatus,
    RawPoolDepthObservation,
    RawPriceObservation,
    RawReserveAttestation,
)
from ..observability import DiagnosticCounters

MAX_FUTURE_SKEW_SECONDS = 5.0


def normalize_price_observations(
    raw_prices: Iterable[RawPriceObservation],
    evaluation_timestamp: datetime,
    config: EngineConfig,
    counters: Optional[DiagnosticCounters] = None,
) -> List[NormalizedPriceObservation]:
    """Normalize raw price quotes with exact Decimal unit conversion and strict freshness/finality gates."""
    normalized: List[NormalizedPriceObservation] = []
    max_age = float(config.freshness.max_price_age_seconds)

    for raw in raw_prices:
        # Validate asset is registered in engine config
        config.get_stablecoin(raw.stablecoin)
        if counters is not None:
            counters.prices_ingested += 1

        price_usd = Decimal(raw.price_micro_usd) / MICRO_USD_SCALE
        depth_usd = Decimal(raw.quote_depth_usd_cents) / CENTS_SCALE
        age_seconds = (evaluation_timestamp - raw.source_timestamp).total_seconds()

        status = ObservationStatus.FRESH
        reason: Optional[str] = None

        if raw.finality == ChainFinality.REORGED:
            status = ObservationStatus.UNFINALIZED
            reason = "Observation marked reorged."
            if counters is not None:
                counters.unfinalized_rejected += 1
        elif (
            raw.chain_id != "offchain"
            and config.freshness.require_finalized_onchain
            and raw.finality != ChainFinality.FINALIZED
        ):
            status = ObservationStatus.UNFINALIZED
            reason = f"On-chain observation finality '{raw.finality.value}' does not meet finalized policy."
            if counters is not None:
                counters.unfinalized_rejected += 1
        elif age_seconds > max_age:
            status = ObservationStatus.STALE
            reason = (
                f"Observation age {age_seconds:.1f}s exceeds max_price_age_seconds ({max_age:.1f}s)."
            )
            if counters is not None:
                counters.stale_prices_rejected += 1
        elif age_seconds < -MAX_FUTURE_SKEW_SECONDS:
            status = ObservationStatus.STALE
            reason = (
                f"Observation source_timestamp is {-age_seconds:.1f}s in the future "
                f"(exceeds {MAX_FUTURE_SKEW_SECONDS:.1f}s skew limit)."
            )
            if counters is not None:
                counters.stale_prices_rejected += 1

        normalized.append(
            NormalizedPriceObservation(
                observation_id=raw.observation_id,
                stablecoin=raw.stablecoin,
                venue=raw.venue,
                venue_type=raw.venue_type,
                price_usd=price_usd,
                price_micro_usd=raw.price_micro_usd,
                quote_depth_usd=depth_usd,
                source_timestamp=raw.source_timestamp,
                ingest_timestamp=raw.ingest_timestamp,
                age_seconds=round(age_seconds, 6),
                chain_id=raw.chain_id,
                finality=raw.finality,
                block_number=raw.block_number,
                status=status,
                rejection_reason=reason,
            )
        )
    return normalized


def normalize_pool_observations(
    raw_pools: Iterable[RawPoolDepthObservation],
    evaluation_timestamp: datetime,
    config: EngineConfig,
    counters: Optional[DiagnosticCounters] = None,
) -> List[NormalizedPoolDepthObservation]:
    """Normalize AMM pool reserves from exact integer base units and compute pool imbalance."""
    normalized: List[NormalizedPoolDepthObservation] = []
    max_age = float(config.freshness.max_pool_age_seconds)

    for raw in raw_pools:
        config.get_stablecoin(raw.stablecoin)
        if counters is not None:
            counters.pools_ingested += 1

        stable_scale = Decimal(10) ** raw.stablecoin_decimals
        counter_scale = Decimal(10) ** raw.counter_decimals
        stable_reserve = Decimal(raw.stablecoin_reserve_units) / stable_scale
        counter_reserve = Decimal(raw.counter_reserve_units) / counter_scale
        usable_depth = Decimal(raw.usable_depth_2pct_usd_cents) / CENTS_SCALE

        total_tokens = stable_reserve + counter_reserve
        imbalance_ratio = float(stable_reserve / total_tokens) if total_tokens > 0 else 0.5
        age_seconds = (evaluation_timestamp - raw.source_timestamp).total_seconds()

        status = ObservationStatus.FRESH
        reason: Optional[str] = None

        if raw.finality == ChainFinality.REORGED:
            status = ObservationStatus.UNFINALIZED
            reason = "Pool observation marked reorged."
            if counters is not None:
                counters.unfinalized_rejected += 1
        elif (
            raw.chain_id != "offchain"
            and config.freshness.require_finalized_onchain
            and raw.finality != ChainFinality.FINALIZED
        ):
            status = ObservationStatus.UNFINALIZED
            reason = f"Pool finality '{raw.finality.value}' does not meet finalized policy."
            if counters is not None:
                counters.unfinalized_rejected += 1
        elif age_seconds > max_age or age_seconds < -MAX_FUTURE_SKEW_SECONDS:
            status = ObservationStatus.STALE
            reason = f"Pool observation age {age_seconds:.1f}s outside freshness window [0, {max_age:.1f}]s."
            if counters is not None:
                counters.stale_pools_rejected += 1

        normalized.append(
            NormalizedPoolDepthObservation(
                observation_id=raw.observation_id,
                stablecoin=raw.stablecoin,
                venue=raw.venue,
                pool_id=raw.pool_id,
                stablecoin_reserve=stable_reserve,
                counter_reserve=counter_reserve,
                usable_depth_2pct_usd=usable_depth,
                imbalance_ratio=round(imbalance_ratio, 6),
                source_timestamp=raw.source_timestamp,
                age_seconds=round(age_seconds, 6),
                chain_id=raw.chain_id,
                finality=raw.finality,
                block_number=raw.block_number,
                status=status,
                rejection_reason=reason,
            )
        )
    return normalized


def normalize_attestations(
    raw_attestations: Iterable[RawReserveAttestation],
    evaluation_timestamp: datetime,
    config: EngineConfig,
    counters: Optional[DiagnosticCounters] = None,
) -> List[NormalizedReserveAttestation]:
    """Normalize issuer reserve attestations with explicit reporting-delay staleness flags."""
    normalized: List[NormalizedReserveAttestation] = []
    max_days = float(config.freshness.max_attestation_age_days)

    for raw in raw_attestations:
        spec = config.get_stablecoin(raw.stablecoin)
        if counters is not None:
            counters.attestations_ingested += 1

        scale = Decimal(10) ** raw.token_decimals
        supply_tokens = Decimal(raw.circulating_supply_units) / scale
        supply_peg_usd = supply_tokens * spec.peg_target_usd
        attested_usd = Decimal(raw.attested_reserves_usd_cents) / CENTS_SCALE
        liquid_usd = Decimal(raw.liquid_reserves_usd_cents) / CENTS_SCALE

        backing_ratio = float(attested_usd / supply_peg_usd)
        liquid_ratio = float(liquid_usd / supply_peg_usd)
        age_days = max(0.0, (evaluation_timestamp - raw.report_timestamp).total_seconds() / 86400.0)

        normalized.append(
            NormalizedReserveAttestation(
                attestation_id=raw.attestation_id,
                stablecoin=raw.stablecoin,
                issuer=raw.issuer,
                auditor=raw.auditor,
                report_timestamp=raw.report_timestamp,
                published_timestamp=raw.published_timestamp,
                circulating_supply_tokens=supply_tokens,
                attested_reserves_usd=attested_usd,
                liquid_reserves_usd=liquid_usd,
                backing_ratio=round(backing_ratio, 6),
                liquid_reserve_ratio=round(liquid_ratio, 6),
                attestation_age_days=round(age_days, 6),
                is_stale=age_days > max_days,
                scope_note=raw.scope_note,
            )
        )
    return normalized
