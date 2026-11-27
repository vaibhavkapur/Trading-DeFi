"""Canonical input validation, schema checks, and deterministic fingerprinting."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Dict, Optional, Sequence

from .errors import AMMUnsupportedError, AMMValidationError
from .math_clmm import FEE_DENOMINATOR, MAX_SQRT_RATIO, MAX_TICK, MIN_SQRT_RATIO, MIN_TICK
from .models import (
    ChainFinality,
    PolicyConfig,
    PolicyType,
    PoolConfig,
    RebalanceCostModel,
    SwapEvent,
    TickRange,
    TokenSpec,
)

SUPPORTED_VENUES = frozenset({"uniswap_v3_sim", "uniswap_v3_mock", "clmm_offline"})
MAX_TOKEN_DECIMALS = 30


def validate_token_spec(token: TokenSpec, label: str = "token") -> None:
    if not token.symbol or not isinstance(token.symbol, str):
        raise AMMValidationError(
            f"{label}.symbol must be a non-empty string",
            code="INVALID_TOKEN_SYMBOL",
            details={"label": label},
        )
    if not isinstance(token.decimals, int) or isinstance(token.decimals, bool):
        raise AMMValidationError(
            f"{label}.decimals must be an integer",
            code="INVALID_TOKEN_DECIMALS",
            details={"label": label, "decimals": repr(token.decimals)},
        )
    if token.decimals < 0 or token.decimals > MAX_TOKEN_DECIMALS:
        raise AMMValidationError(
            f"{label}.decimals must be in [0, {MAX_TOKEN_DECIMALS}]",
            code="TOKEN_DECIMALS_OUT_OF_RANGE",
            details={"label": label, "decimals": token.decimals},
        )


def validate_pool_config(config: PoolConfig) -> None:
    if not config.pool_id or not isinstance(config.pool_id, str):
        raise AMMValidationError("pool_id must be a non-empty string", code="INVALID_POOL_ID")
    if not isinstance(config.chain_id, int) or isinstance(config.chain_id, bool) or config.chain_id <= 0:
        raise AMMValidationError(
            "chain_id must be a positive integer",
            code="INVALID_CHAIN_ID",
            details={"chain_id": repr(config.chain_id)},
        )
    if config.venue not in SUPPORTED_VENUES:
        raise AMMUnsupportedError(
            f"Unsupported venue '{config.venue}'. Supported venues: {sorted(SUPPORTED_VENUES)}",
            code="UNSUPPORTED_VENUE",
            details={"venue": config.venue, "supported": sorted(SUPPORTED_VENUES)},
        )
    validate_token_spec(config.token0, "token0")
    validate_token_spec(config.token1, "token1")
    if (
        not isinstance(config.fee_pips, int)
        or isinstance(config.fee_pips, bool)
        or config.fee_pips < 0
        or config.fee_pips >= FEE_DENOMINATOR
    ):
        raise AMMValidationError(
            f"fee_pips must be an integer in [0, {FEE_DENOMINATOR - 1}]",
            code="INVALID_FEE_PIPS",
            details={"fee_pips": repr(config.fee_pips)},
        )
    if (
        not isinstance(config.tick_spacing, int)
        or isinstance(config.tick_spacing, bool)
        or config.tick_spacing <= 0
    ):
        raise AMMValidationError(
            "tick_spacing must be a positive integer",
            code="INVALID_TICK_SPACING",
            details={"tick_spacing": repr(config.tick_spacing)},
        )
    if (
        not isinstance(config.initial_sqrt_price_x96, int)
        or isinstance(config.initial_sqrt_price_x96, bool)
        or config.initial_sqrt_price_x96 < MIN_SQRT_RATIO
        or config.initial_sqrt_price_x96 >= MAX_SQRT_RATIO
    ):
        raise AMMValidationError(
            "initial_sqrt_price_x96 is outside valid CLMM bounds",
            code="INVALID_INITIAL_SQRT_PRICE",
            details={"initial_sqrt_price_x96": str(config.initial_sqrt_price_x96)},
        )
    if (
        not isinstance(config.background_liquidity, int)
        or isinstance(config.background_liquidity, bool)
        or config.background_liquidity < 0
    ):
        raise AMMValidationError(
            "background_liquidity must be a non-negative integer",
            code="INVALID_BACKGROUND_LIQUIDITY",
        )


def validate_tick_range(tick_range: TickRange, tick_spacing: int) -> None:
    if (
        not isinstance(tick_range.tick_lower, int)
        or isinstance(tick_range.tick_lower, bool)
        or not isinstance(tick_range.tick_upper, int)
        or isinstance(tick_range.tick_upper, bool)
    ):
        raise AMMValidationError("Tick bounds must be integers", code="INVALID_TICK_TYPE")
    if tick_range.tick_lower >= tick_range.tick_upper:
        raise AMMValidationError(
            f"tick_lower ({tick_range.tick_lower}) must be strictly less than tick_upper ({tick_range.tick_upper})",
            code="INVALID_TICK_ORDER",
            details={"tick_lower": tick_range.tick_lower, "tick_upper": tick_range.tick_upper},
        )
    if tick_range.tick_lower < MIN_TICK or tick_range.tick_upper > MAX_TICK:
        raise AMMValidationError(
            f"Tick range [{tick_range.tick_lower}, {tick_range.tick_upper}] exceeds [{MIN_TICK}, {MAX_TICK}]",
            code="TICK_OUT_OF_BOUNDS",
            details={"tick_lower": tick_range.tick_lower, "tick_upper": tick_range.tick_upper},
        )
    if tick_range.tick_lower % tick_spacing != 0 or tick_range.tick_upper % tick_spacing != 0:
        raise AMMValidationError(
            f"Ticks [{tick_range.tick_lower}, {tick_range.tick_upper}] must align to tick_spacing={tick_spacing}",
            code="TICK_SPACING_MISALIGNED",
            details={
                "tick_lower": tick_range.tick_lower,
                "tick_upper": tick_range.tick_upper,
                "tick_spacing": tick_spacing,
            },
        )


def validate_swap_event(
    event: SwapEvent,
    *,
    require_finalized: bool = True,
    prev_timestamp_s: Optional[int] = None,
    prev_block_number: Optional[int] = None,
) -> None:
    if not event.event_id or not isinstance(event.event_id, str):
        raise AMMValidationError("SwapEvent.event_id must be a non-empty string", code="INVALID_EVENT_ID")
    if not isinstance(event.timestamp_s, int) or isinstance(event.timestamp_s, bool) or event.timestamp_s < 0:
        raise AMMValidationError(
            "SwapEvent.timestamp_s must be a non-negative integer",
            code="INVALID_TIMESTAMP",
            details={"event_id": event.event_id, "timestamp_s": repr(event.timestamp_s)},
        )
    if not isinstance(event.block_number, int) or isinstance(event.block_number, bool) or event.block_number < 0:
        raise AMMValidationError(
            "SwapEvent.block_number must be a non-negative integer",
            code="INVALID_BLOCK_NUMBER",
            details={"event_id": event.event_id, "block_number": repr(event.block_number)},
        )
    if prev_timestamp_s is not None and event.timestamp_s < prev_timestamp_s:
        raise AMMValidationError(
            f"Non-monotonic timestamp at {event.event_id}: {event.timestamp_s} < {prev_timestamp_s}",
            code="NON_MONOTONIC_TIMESTAMP",
            details={"event_id": event.event_id, "timestamp_s": event.timestamp_s, "prev": prev_timestamp_s},
        )
    if prev_block_number is not None and event.block_number < prev_block_number:
        raise AMMValidationError(
            f"Non-monotonic block_number at {event.event_id}: {event.block_number} < {prev_block_number}",
            code="NON_MONOTONIC_BLOCK",
            details={"event_id": event.event_id, "block_number": event.block_number, "prev": prev_block_number},
        )
    if not isinstance(event.amount_in, int) or isinstance(event.amount_in, bool) or event.amount_in <= 0:
        raise AMMValidationError(
            f"SwapEvent.amount_in must be a strictly positive integer at {event.event_id}",
            code="INVALID_SWAP_AMOUNT",
            details={"event_id": event.event_id, "amount_in": repr(event.amount_in)},
        )
    if not isinstance(event.sqrt_price_limit_x96, int) or isinstance(event.sqrt_price_limit_x96, bool):
        raise AMMValidationError(
            "SwapEvent.sqrt_price_limit_x96 must be an integer",
            code="INVALID_SQRT_PRICE_LIMIT",
        )
    if event.sqrt_price_limit_x96 != 0 and (
        event.sqrt_price_limit_x96 < MIN_SQRT_RATIO or event.sqrt_price_limit_x96 >= MAX_SQRT_RATIO
    ):
        raise AMMValidationError(
            "SwapEvent.sqrt_price_limit_x96 is out of bounds",
            code="SQRT_PRICE_LIMIT_OUT_OF_BOUNDS",
            details={"event_id": event.event_id, "sqrt_price_limit_x96": str(event.sqrt_price_limit_x96)},
        )
    if require_finalized and event.finality != ChainFinality.FINALIZED:
        raise AMMValidationError(
            f"Event {event.event_id} has finality='{event.finality.value}', but pool requires 'finalized'",
            code="UNFINALIZED_EVENT",
            details={"event_id": event.event_id, "finality": event.finality.value},
        )


def validate_swap_sequence(events: Sequence[SwapEvent], *, require_finalized: bool = True) -> None:
    seen_ids = set()
    prev_ts: Optional[int] = None
    prev_blk: Optional[int] = None
    for event in events:
        if event.event_id in seen_ids:
            raise AMMValidationError(
                f"Duplicate event_id '{event.event_id}' in swap sequence",
                code="DUPLICATE_EVENT_ID",
                details={"event_id": event.event_id},
            )
        seen_ids.add(event.event_id)
        validate_swap_event(
            event,
            require_finalized=require_finalized,
            prev_timestamp_s=prev_ts,
            prev_block_number=prev_blk,
        )
        prev_ts = event.timestamp_s
        prev_blk = event.block_number


def validate_cost_model(cost_model: RebalanceCostModel) -> None:
    if cost_model.gas_units_burn_mint < 0 or cost_model.gas_units_swap < 0:
        raise AMMValidationError("Gas units cannot be negative", code="NEGATIVE_GAS_UNITS")
    if cost_model.gas_price_gwei < 0:
        raise AMMValidationError("gas_price_gwei cannot be negative", code="NEGATIVE_GAS_PRICE")
    if cost_model.native_token_price_in_token1 < 0:
        raise AMMValidationError(
            "native_token_price_in_token1 cannot be negative",
            code="NEGATIVE_NATIVE_PRICE",
        )
    if cost_model.rebalance_swap_fee_pips < 0 or cost_model.rebalance_swap_fee_pips >= FEE_DENOMINATOR:
        raise AMMValidationError(
            "rebalance_swap_fee_pips must be in [0, 999999]",
            code="INVALID_REBALANCE_FEE",
        )
    if cost_model.rebalance_slippage_bps < 0 or cost_model.rebalance_slippage_bps >= Decimal("10000"):
        raise AMMValidationError(
            "rebalance_slippage_bps must be in [0, 10000)",
            code="INVALID_SLIPPAGE_BPS",
        )


def validate_policy_config(policy: PolicyConfig, tick_spacing: int) -> None:
    if not policy.name or not isinstance(policy.name, str):
        raise AMMValidationError("PolicyConfig.name must be a non-empty string", code="INVALID_POLICY_NAME")
    if not isinstance(policy.policy_type, PolicyType):
        raise AMMUnsupportedError(
            f"Unsupported policy_type: {policy.policy_type!r}",
            code="UNSUPPORTED_POLICY_TYPE",
        )
    if (
        not isinstance(policy.half_width_ticks, int)
        or isinstance(policy.half_width_ticks, bool)
        or policy.half_width_ticks <= 0
    ):
        raise AMMValidationError(
            "half_width_ticks must be a positive integer",
            code="INVALID_HALF_WIDTH",
        )
    if policy.half_width_ticks % tick_spacing != 0:
        raise AMMValidationError(
            f"half_width_ticks ({policy.half_width_ticks}) must be a multiple of tick_spacing ({tick_spacing})",
            code="HALF_WIDTH_MISALIGNED",
            details={"half_width_ticks": policy.half_width_ticks, "tick_spacing": tick_spacing},
        )
    if policy.min_cooldown_steps < 0:
        raise AMMValidationError("min_cooldown_steps cannot be negative", code="INVALID_COOLDOWN")
    if policy.policy_type == PolicyType.PERIODIC:
        if policy.rebalance_interval_steps is None or policy.rebalance_interval_steps <= 0:
            raise AMMValidationError(
                "PERIODIC policy requires positive rebalance_interval_steps",
                code="MISSING_REBALANCE_INTERVAL",
            )
    if policy.policy_type == PolicyType.THRESHOLD:
        if policy.threshold_ratio is None or policy.threshold_ratio <= 0:
            raise AMMValidationError(
                "THRESHOLD policy requires positive threshold_ratio",
                code="MISSING_THRESHOLD_RATIO",
            )


def compute_canonical_hash(payload: Dict[str, Any]) -> str:
    """Return a stable SHA-256 hex digest over canonical sorted JSON."""
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()
