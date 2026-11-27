"""Pure CEX L2 order book fill simulator using exact integer arithmetic.

Guarantees:
- Never fills beyond available book liquidity.
- Respects limit prices and FOK/IOC time-in-force semantics.
- Computes taker fees conservatively (rounding up in quote atomic units).
"""

from __future__ import annotations

from typing import Optional, Tuple

from cex_dex_sim.domain.models import (
    CexFillResult,
    CexOrderBookSnapshot,
    LegStatus,
    OrderBookLevel,
    OrderTimeInForce,
    Side,
)
from cex_dex_sim.domain.units import bps_fee_ceil, compute_quote_atomic, implied_price_e8


def compute_book_mid_price_e8(book: CexOrderBookSnapshot) -> Optional[int]:
    """Compute integer midpoint between best bid and best ask, or None if one-sided."""
    if not book.bids or not book.asks:
        return None
    return (book.bids[0].price_e8 + book.asks[0].price_e8) // 2


def simulate_cex_fill(
    book: CexOrderBookSnapshot,
    side: Side,
    requested_base_atomic: int,
    *,
    taker_fee_bps: int,
    time_in_force: OrderTimeInForce = OrderTimeInForce.FOK,
    limit_price_e8: Optional[int] = None,
    force_reject: bool = False,
) -> CexFillResult:
    """Walk the CEX order book to simulate a fill without mutating the input snapshot."""
    if requested_base_atomic <= 0:
        raise ValueError(f"requested_base_atomic must be positive, got {requested_base_atomic}")

    if force_reject:
        return CexFillResult(
            venue=book.venue,
            side=side,
            requested_base_atomic=requested_base_atomic,
            filled_base_atomic=0,
            unfilled_base_atomic=requested_base_atomic,
            gross_quote_atomic=0,
            fee_quote_atomic=0,
            net_quote_atomic=0,
            vwap_price_e8=None,
            levels_consumed=0,
            status=LegStatus.REJECTED,
            reject_reason="FORCED_CEX_REJECT",
        )

    levels: Tuple[OrderBookLevel, ...] = book.asks if side == Side.BUY else book.bids
    if not levels:
        return CexFillResult(
            venue=book.venue,
            side=side,
            requested_base_atomic=requested_base_atomic,
            filled_base_atomic=0,
            unfilled_base_atomic=requested_base_atomic,
            gross_quote_atomic=0,
            fee_quote_atomic=0,
            net_quote_atomic=0,
            vwap_price_e8=None,
            levels_consumed=0,
            status=LegStatus.REJECTED,
            reject_reason="EMPTY_ORDER_BOOK",
        )

    remaining = requested_base_atomic
    filled_base = 0
    gross_quote = 0
    levels_consumed = 0

    for level in levels:
        if remaining <= 0:
            break
        if level.size_base_atomic <= 0:
            continue

        if limit_price_e8 is not None:
            if side == Side.BUY and level.price_e8 > limit_price_e8:
                break
            if side == Side.SELL and level.price_e8 < limit_price_e8:
                break

        take_base = min(remaining, level.size_base_atomic)
        level_quote = compute_quote_atomic(
            take_base,
            level.price_e8,
            book.base_decimals,
            book.quote_decimals,
            round_up=(side == Side.BUY),
        )
        filled_base += take_base
        gross_quote += level_quote
        remaining -= take_base
        levels_consumed += 1

    # Strict invariant: never fill beyond available liquidity
    assert filled_base <= requested_base_atomic
    assert remaining == requested_base_atomic - filled_base

    if filled_base == 0:
        reason = "LIMIT_PRICE_UNFILLABLE" if limit_price_e8 is not None else "INSUFFICIENT_LIQUIDITY"
        return CexFillResult(
            venue=book.venue,
            side=side,
            requested_base_atomic=requested_base_atomic,
            filled_base_atomic=0,
            unfilled_base_atomic=requested_base_atomic,
            gross_quote_atomic=0,
            fee_quote_atomic=0,
            net_quote_atomic=0,
            vwap_price_e8=None,
            levels_consumed=0,
            status=LegStatus.REJECTED,
            reject_reason=reason,
        )

    if remaining > 0 and time_in_force == OrderTimeInForce.FOK:
        return CexFillResult(
            venue=book.venue,
            side=side,
            requested_base_atomic=requested_base_atomic,
            filled_base_atomic=0,
            unfilled_base_atomic=requested_base_atomic,
            gross_quote_atomic=0,
            fee_quote_atomic=0,
            net_quote_atomic=0,
            vwap_price_e8=None,
            levels_consumed=0,
            status=LegStatus.REJECTED,
            reject_reason="FOK_INSUFFICIENT_LIQUIDITY",
        )

    fee_quote = bps_fee_ceil(gross_quote, taker_fee_bps)
    if side == Side.BUY:
        net_quote = gross_quote + fee_quote
    else:
        net_quote = max(0, gross_quote - fee_quote)

    vwap = implied_price_e8(filled_base, gross_quote, book.base_decimals, book.quote_decimals)
    status = LegStatus.FILLED if remaining == 0 else LegStatus.PARTIAL_FILL

    return CexFillResult(
        venue=book.venue,
        side=side,
        requested_base_atomic=requested_base_atomic,
        filled_base_atomic=filled_base,
        unfilled_base_atomic=remaining,
        gross_quote_atomic=gross_quote,
        fee_quote_atomic=fee_quote,
        net_quote_atomic=net_quote,
        vwap_price_e8=vwap,
        levels_consumed=levels_consumed,
        status=status,
        reject_reason=None,
    )
