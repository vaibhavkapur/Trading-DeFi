"""Independent closed-form reference oracle for linear perpetual futures math.

Implemented separately from PerpetualEngine to serve as an independent verification oracle
for reference fixtures, hand-calculated examples, and discrepancy checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Dict, Tuple

from .domain.precision import ZERO, quantize


@dataclass(frozen=True)
class OracleMarginEvaluation:
    notional: Decimal
    unrealized_pnl: Decimal
    equity: Decimal
    initial_margin: Decimal
    maintenance_margin: Decimal
    should_liquidate: bool


def oracle_notional(size: Decimal, multiplier: Decimal, mark_price: Decimal, decimals: int = 8) -> Decimal:
    return quantize(abs(size) * multiplier * mark_price, decimals)


def oracle_unrealized_pnl(
    size: Decimal,
    multiplier: Decimal,
    entry_price: Decimal,
    mark_price: Decimal,
    decimals: int = 8,
) -> Decimal:
    return quantize(size * multiplier * (mark_price - entry_price), decimals)


def oracle_partial_close_realized_pnl(
    old_size: Decimal,
    close_qty: Decimal,
    multiplier: Decimal,
    entry_price: Decimal,
    exit_price: Decimal,
    decimals: int = 8,
) -> Decimal:
    direction = Decimal("1") if old_size > ZERO else Decimal("-1")
    return quantize(direction * close_qty * multiplier * (exit_price - entry_price), decimals)


def oracle_funding_cashflow(
    size: Decimal,
    multiplier: Decimal,
    basis_price: Decimal,
    funding_rate: Decimal,
    decimals: int = 8,
) -> Decimal:
    """Linear perpetual funding cashflow: negative when paying, positive when receiving."""
    return quantize(-(size * multiplier * basis_price * funding_rate), decimals)


def oracle_evaluate_margin(
    *,
    wallet_balance: Decimal,
    size: Decimal,
    multiplier: Decimal,
    entry_price: Decimal,
    mark_price: Decimal,
    imr: Decimal,
    mmr: Decimal,
    decimals: int = 8,
) -> OracleMarginEvaluation:
    notional = oracle_notional(size, multiplier, mark_price, decimals)
    upnl = oracle_unrealized_pnl(size, multiplier, entry_price, mark_price, decimals)
    equity = quantize(wallet_balance + upnl, decimals)
    im = quantize(notional * imr, decimals)
    mm = quantize(notional * mmr, decimals)
    return OracleMarginEvaluation(
        notional=notional,
        unrealized_pnl=upnl,
        equity=equity,
        initial_margin=im,
        maintenance_margin=mm,
        should_liquidate=(size != ZERO and equity <= mm),
    )


def oracle_liquidation_price_single_position(
    *,
    wallet_balance: Decimal,
    size: Decimal,
    multiplier: Decimal,
    entry_price: Decimal,
    mmr: Decimal,
    decimals: int = 8,
) -> Decimal:
    """Closed-form liquidation mark price solving equity(P) = MMR * |size| * M * P.

    For long (size > 0):
        W + size * M * (P - P_e) = mmr * size * M * P
        P * size * M * (1 - mmr) = size * M * P_e - W
        P_liq = (P_e - W / (size * M)) / (1 - mmr)

    For short (size < 0):
        W - |size| * M * (P - P_e) = mmr * |size| * M * P
        P * |size| * M * (1 + mmr) = W + |size| * M * P_e
        P_liq = (P_e + W / (|size| * M)) / (1 + mmr)
    """
    eff_qty = abs(size) * multiplier
    if size > ZERO:
        price = (entry_price - (wallet_balance / eff_qty)) / (Decimal("1") - mmr)
    else:
        price = (entry_price + (wallet_balance / eff_qty)) / (Decimal("1") + mmr)
    return quantize(price, decimals)


def compare_with_tolerance(
    actual: Dict[str, Decimal],
    expected: Dict[str, Decimal],
    tolerance: Decimal = Decimal("0.00000000"),
) -> Tuple[bool, Dict[str, str]]:
    """Compare named Decimal metrics against reference oracle values within tolerance."""
    discrepancies: Dict[str, str] = {}
    for key, exp_val in expected.items():
        act_val = actual.get(key)
        if act_val is None:
            discrepancies[key] = f"missing (expected {exp_val})"
            continue
        diff = abs(act_val - exp_val)
        if diff > tolerance:
            discrepancies[key] = f"actual={act_val} expected={exp_val} diff={diff} > tol={tolerance}"
    return (len(discrepancies) == 0), discrepancies
