"""Exact integer token unit arithmetic and decimal contract validation.

All core quantities use exact Python integers in atomic token units (e.g., wei for ETH,
micro-USDC for USDC). Decimals are validated at venue/quote boundaries so silent
decimal mismatches cannot corrupt valuation or inventory accounting.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Dict, Mapping, Optional

from cex_dex_sim.errors import DecimalMismatchError, SchemaValidationError

BPS_DENOMINATOR: int = 10_000
PRICE_SCALE: int = 100_000_000  # 1e8 fixed-point price scaling (human quote per human base)


def ceil_div(numerator: int, denominator: int) -> int:
    """Exact integer ceiling division for non-negative numerator and positive denominator."""
    if denominator <= 0:
        raise ValueError(f"denominator must be positive, got {denominator}")
    if numerator < 0:
        raise ValueError(f"numerator must be non-negative, got {numerator}")
    return (numerator + denominator - 1) // denominator


def bps_fee_ceil(amount_atomic: int, fee_bps: int) -> int:
    """Compute fee in atomic units rounding up so costs are never understated."""
    if amount_atomic < 0:
        raise ValueError(f"amount_atomic must be non-negative, got {amount_atomic}")
    if fee_bps < 0 or fee_bps >= BPS_DENOMINATOR:
        raise ValueError(f"fee_bps must be in [0, {BPS_DENOMINATOR}), got {fee_bps}")
    if amount_atomic == 0 or fee_bps == 0:
        return 0
    return ceil_div(amount_atomic * fee_bps, BPS_DENOMINATOR)


def parse_price_scaled(value: object) -> int:
    """Parse a positive price (str, int, Decimal, or float) into exact integer price_e8."""
    if isinstance(value, bool):
        raise SchemaValidationError("Price cannot be boolean", details={"value": value})
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise SchemaValidationError(f"Invalid decimal price: {value!r}", details={"value": value}) from exc
    if not dec.is_finite() or dec <= 0:
        raise SchemaValidationError(f"Price must be finite and positive, got {value!r}", details={"value": value})
    scaled = dec * Decimal(PRICE_SCALE)
    if scaled != scaled.to_integral_value():
        raise SchemaValidationError(
            f"Price precision exceeds 1e-8 scale: {value!r}",
            details={"value": str(value), "price_scale": PRICE_SCALE},
        )
    return int(scaled)


def decimal_to_atomic(human_amount: object, decimals: int) -> int:
    """Convert a human-readable amount into exact atomic integer units without silent truncation."""
    if isinstance(human_amount, bool):
        raise SchemaValidationError("Amount cannot be boolean", details={"value": human_amount})
    if not isinstance(decimals, int) or decimals < 0 or decimals > 36:
        raise SchemaValidationError(f"Invalid token decimals: {decimals}", details={"decimals": decimals})
    try:
        dec = Decimal(str(human_amount))
    except InvalidOperation as exc:
        raise SchemaValidationError(f"Invalid decimal amount: {human_amount!r}") from exc
    if not dec.is_finite() or dec < 0:
        raise SchemaValidationError(f"Amount must be finite and non-negative, got {human_amount!r}")
    scaled = dec * (Decimal(10) ** decimals)
    if scaled != scaled.to_integral_value():
        raise SchemaValidationError(
            f"Amount {human_amount!r} has more fractional digits than token decimals={decimals}",
            details={"amount": str(human_amount), "decimals": decimals},
        )
    return int(scaled)


def format_atomic(amount_atomic: int, decimals: int, *, precision: Optional[int] = None) -> str:
    """Format atomic integer units as a normalized decimal string for reports."""
    if decimals < 0:
        raise ValueError(f"decimals must be non-negative, got {decimals}")
    sign = "-" if amount_atomic < 0 else ""
    abs_val = abs(amount_atomic)
    dec = Decimal(abs_val) / (Decimal(10) ** decimals)
    if precision is not None:
        quant = Decimal(1) if precision == 0 else Decimal(10) ** (-precision)
        dec = dec.quantize(quant, rounding=ROUND_DOWN)
        return f"{sign}{dec}"
    text = format(dec, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{sign}{text or '0'}"


def compute_quote_atomic(
    base_qty_atomic: int,
    price_e8: int,
    base_decimals: int,
    quote_decimals: int,
    *,
    round_up: bool = False,
) -> int:
    """Convert base atomic quantity to quote atomic quantity at exact price_e8.

    Formula:
        quote_atomic = (base_qty_atomic * price_e8 * 10^quote_decimals) / (10^base_decimals * 10^8)

    Use round_up=True when the trader pays quote (buy), round_up=False when receiving quote (sell).
    """
    if base_qty_atomic < 0:
        raise ValueError(f"base_qty_atomic must be non-negative, got {base_qty_atomic}")
    if price_e8 <= 0:
        raise ValueError(f"price_e8 must be positive, got {price_e8}")
    if base_qty_atomic == 0:
        return 0
    numerator = base_qty_atomic * price_e8 * (10 ** quote_decimals)
    denominator = (10 ** base_decimals) * PRICE_SCALE
    if round_up:
        return ceil_div(numerator, denominator)
    return numerator // denominator


def implied_price_e8(
    base_qty_atomic: int,
    quote_qty_atomic: int,
    base_decimals: int,
    quote_decimals: int,
) -> int:
    """Compute effective execution price in price_e8 units using exact integer math."""
    if base_qty_atomic <= 0 or quote_qty_atomic < 0:
        raise ValueError("base_qty_atomic must be positive and quote_qty_atomic non-negative")
    numerator = quote_qty_atomic * (10 ** base_decimals) * PRICE_SCALE
    denominator = base_qty_atomic * (10 ** quote_decimals)
    return numerator // denominator


def price_diff_bps(actual_price_e8: int, reference_price_e8: int) -> Decimal:
    """Signed basis-point difference: (actual - reference) / reference * 10_000."""
    if reference_price_e8 <= 0:
        raise ValueError(f"reference_price_e8 must be positive, got {reference_price_e8}")
    diff = Decimal(actual_price_e8 - reference_price_e8) * Decimal(BPS_DENOMINATOR)
    return (diff / Decimal(reference_price_e8)).quantize(Decimal("0.0001"))


@dataclass(frozen=True)
class TokenSpec:
    """Canonical token metadata."""

    symbol: str
    decimals: int
    chain_id: Optional[int] = None
    address: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.symbol or not isinstance(self.symbol, str):
            raise SchemaValidationError("Token symbol must be a non-empty string")
        if not isinstance(self.decimals, int) or isinstance(self.decimals, bool) or not (0 <= self.decimals <= 36):
            raise SchemaValidationError(
                f"Token {self.symbol} decimals must be integer in [0, 36], got {self.decimals}",
                details={"symbol": self.symbol, "decimals": self.decimals},
            )


class TokenRegistry:
    """Canonical registry enforcing decimal consistency across all venues and feeds."""

    def __init__(self, tokens: Mapping[str, TokenSpec]) -> None:
        self._tokens: Dict[str, TokenSpec] = {}
        for symbol, spec in tokens.items():
            if symbol != spec.symbol:
                raise SchemaValidationError(
                    f"Token registry key {symbol!r} does not match spec.symbol {spec.symbol!r}"
                )
            self._tokens[symbol] = spec

    def get(self, symbol: str) -> TokenSpec:
        if symbol not in self._tokens:
            raise SchemaValidationError(
                f"Unknown token symbol: {symbol!r}",
                details={"symbol": symbol, "known_symbols": sorted(self._tokens.keys())},
            )
        return self._tokens[symbol]

    def validate_decimals(
        self,
        symbol: str,
        observed_decimals: int,
        *,
        context: str,
        strict: bool = True,
    ) -> TokenSpec:
        """Verify that an external quote, pool, or balance matches canonical decimals."""
        spec = self.get(symbol)
        if observed_decimals != spec.decimals:
            if strict:
                raise DecimalMismatchError(
                    f"Decimal mismatch for {symbol} in {context}: expected {spec.decimals}, got {observed_decimals}",
                    details={
                        "symbol": symbol,
                        "expected_decimals": spec.decimals,
                        "observed_decimals": observed_decimals,
                        "context": context,
                    },
                )
        return spec

    def symbols(self) -> Tuple[str, ...]:
        return tuple(sorted(self._tokens.keys()))


from typing import Tuple  # noqa: E402
