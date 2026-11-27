"""Exact concentrated-liquidity AMM math (Uniswap v3 fixed-point integer arithmetic).

Design principles:
- Zero floating-point (`float`) operations in state transitions or balance math.
- All token amounts are exact integer base units (`int`).
- Square-root prices use Q64.96 fixed-point integers (`sqrt_price_x96 = floor(sqrt(P_raw) * 2^96)`),
  where `P_raw = raw_token1 / raw_token0 = P_human * 10^(dec1 - dec0)`.
- Fee accumulators use Q128.128 fixed-point integers with unsigned 256-bit wrap semantics.
- Protocol-favorable rounding:
    * Mint / deposit required amounts round UP (`round_up=True`).
    * Burn / withdrawal returned amounts round DOWN (`round_up=False`).
    * Fees owed round DOWN (`floor`).
- Also includes independent arbitrary-precision `Decimal` analytical oracle helpers
  for verifying fixed-point deviations and documenting precision tolerances.
"""

from __future__ import annotations

from decimal import Decimal, localcontext
from functools import lru_cache
from typing import Tuple

from .errors import AMMStateError, AMMValidationError

# Fixed-point constants
Q96: int = 1 << 96
Q128: int = 1 << 128
UINT256_MOD: int = 1 << 256
FEE_DENOMINATOR: int = 1_000_000  # 100% = 1,000,000 pips (hundredths of a bip)

# Canonical Uniswap v3 tick bounds
MIN_TICK: int = -887_272
MAX_TICK: int = 887_272

# Precision context used exclusively for tick <-> sqrtPriceX96 exact computation and human conversions
_HIGH_PREC = 80


def mul_div(a: int, b: int, denominator: int) -> int:
    """Exact floor((a * b) / denominator) using Python arbitrary-precision integers."""
    if denominator <= 0:
        raise AMMValidationError(
            "Denominator must be strictly positive",
            code="INVALID_DENOMINATOR",
            details={"denominator": denominator},
        )
    if a < 0 or b < 0:
        raise AMMValidationError(
            "mul_div expects non-negative operands",
            code="NEGATIVE_OPERAND",
            details={"a": a, "b": b},
        )
    return (a * b) // denominator


def mul_div_rounding_up(a: int, b: int, denominator: int) -> int:
    """Exact ceil((a * b) / denominator) using Python arbitrary-precision integers."""
    if denominator <= 0:
        raise AMMValidationError(
            "Denominator must be strictly positive",
            code="INVALID_DENOMINATOR",
            details={"denominator": denominator},
        )
    if a < 0 or b < 0:
        raise AMMValidationError(
            "mul_div_rounding_up expects non-negative operands",
            code="NEGATIVE_OPERAND",
            details={"a": a, "b": b},
        )
    product = a * b
    result, remainder = divmod(product, denominator)
    if remainder > 0:
        result += 1
    return result


def div_rounding_up(numerator: int, denominator: int) -> int:
    """Exact ceil(numerator / denominator) for non-negative numerator and positive denominator."""
    if denominator <= 0:
        raise AMMValidationError(
            "Denominator must be strictly positive",
            code="INVALID_DENOMINATOR",
            details={"denominator": denominator},
        )
    if numerator < 0:
        raise AMMValidationError(
            "Numerator must be non-negative",
            code="NEGATIVE_OPERAND",
            details={"numerator": numerator},
        )
    q, r = divmod(numerator, denominator)
    return q + (1 if r > 0 else 0)


@lru_cache(maxsize=65536)
def tick_to_sqrt_price_x96(tick: int) -> int:
    """Convert an integer tick to Q64.96 sqrtPriceX96 = floor(sqrt(1.0001^tick) * 2^96).

    Computed with 80-digit Decimal precision (~265 bits), ensuring exact last-bit accuracy
    and strict monotonicity across the full [MIN_TICK, MAX_TICK] domain.
    """
    if not isinstance(tick, int) or isinstance(tick, bool):
        raise AMMValidationError(
            "Tick must be an integer",
            code="INVALID_TICK_TYPE",
            details={"tick": repr(tick)},
        )
    if tick < MIN_TICK or tick > MAX_TICK:
        raise AMMValidationError(
            f"Tick {tick} out of bounds [{MIN_TICK}, {MAX_TICK}]",
            code="TICK_OUT_OF_BOUNDS",
            details={"tick": tick, "min_tick": MIN_TICK, "max_tick": MAX_TICK},
        )
    if tick == 0:
        return Q96
    with localcontext() as ctx:
        ctx.prec = _HIGH_PREC
        base = Decimal("1.0001")
        # Compute 1.0001^(tick / 2) = (1.0001^|tick|).sqrt(), inverting if tick < 0
        abs_tick = abs(tick)
        ratio = base ** abs_tick
        sqrt_ratio = ratio.sqrt()
        if tick < 0:
            sqrt_ratio = Decimal(1) / sqrt_ratio
        scaled = sqrt_ratio * Decimal(Q96)
        return int(scaled)


MIN_SQRT_RATIO: int = tick_to_sqrt_price_x96(MIN_TICK)
MAX_SQRT_RATIO: int = tick_to_sqrt_price_x96(MAX_TICK) + 1


def sqrt_price_x96_to_tick(sqrt_price_x96: int) -> int:
    """Return the greatest integer tick `t` such that `tick_to_sqrt_price_x96(t) <= sqrt_price_x96`.

    Exact binary search (at most 21 iterations) guarantees exact inverse consistency
    with `tick_to_sqrt_price_x96`.
    """
    if not isinstance(sqrt_price_x96, int) or isinstance(sqrt_price_x96, bool):
        raise AMMValidationError(
            "sqrt_price_x96 must be an integer",
            code="INVALID_SQRT_PRICE_TYPE",
        )
    if sqrt_price_x96 < MIN_SQRT_RATIO or sqrt_price_x96 >= MAX_SQRT_RATIO:
        raise AMMValidationError(
            "sqrt_price_x96 out of valid bounds",
            code="SQRT_PRICE_OUT_OF_BOUNDS",
            details={
                "sqrt_price_x96": str(sqrt_price_x96),
                "min_sqrt_ratio": str(MIN_SQRT_RATIO),
                "max_sqrt_ratio": str(MAX_SQRT_RATIO),
            },
        )
    lo = MIN_TICK
    hi = MAX_TICK
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if tick_to_sqrt_price_x96(mid) <= sqrt_price_x96:
            lo = mid
        else:
            hi = mid - 1
    return lo


def price_to_sqrt_price_x96(
    price_token1_per_token0: Decimal,
    decimals0: int,
    decimals1: int,
) -> int:
    """Convert human price (token1 per 1 token0) to Q64.96 sqrtPriceX96."""
    if price_token1_per_token0 <= 0:
        raise AMMValidationError(
            "Human price must be strictly positive",
            code="NON_POSITIVE_PRICE",
            details={"price": str(price_token1_per_token0)},
        )
    with localcontext() as ctx:
        ctx.prec = _HIGH_PREC
        scale = Decimal(10) ** (decimals1 - decimals0)
        raw_price = price_token1_per_token0 * scale
        sqrt_p = raw_price.sqrt()
        sqrt_price_x96 = int(sqrt_p * Decimal(Q96))
    if sqrt_price_x96 < MIN_SQRT_RATIO or sqrt_price_x96 >= MAX_SQRT_RATIO:
        raise AMMValidationError(
            "Converted sqrt_price_x96 is outside valid CLMM tick bounds",
            code="SQRT_PRICE_OUT_OF_BOUNDS",
            details={"price": str(price_token1_per_token0), "sqrt_price_x96": str(sqrt_price_x96)},
        )
    return sqrt_price_x96


def sqrt_price_x96_to_price(
    sqrt_price_x96: int,
    decimals0: int,
    decimals1: int,
) -> Decimal:
    """Convert Q64.96 sqrtPriceX96 to human price (token1 per 1 token0)."""
    if sqrt_price_x96 <= 0:
        raise AMMValidationError(
            "sqrt_price_x96 must be strictly positive",
            code="NON_POSITIVE_SQRT_PRICE",
        )
    with localcontext() as ctx:
        ctx.prec = 50
        sqrt_p = Decimal(sqrt_price_x96) / Decimal(Q96)
        raw_price = sqrt_p * sqrt_p
        scale = Decimal(10) ** (decimals0 - decimals1)
        return raw_price * scale


def align_tick_to_spacing(tick: int, tick_spacing: int, *, round_up: bool = False) -> int:
    """Align a tick to the nearest valid multiple of `tick_spacing` within bounds."""
    if tick_spacing <= 0:
        raise AMMValidationError(
            "tick_spacing must be positive",
            code="INVALID_TICK_SPACING",
            details={"tick_spacing": tick_spacing},
        )
    if round_up:
        aligned = -((-tick) // tick_spacing) * tick_spacing
    else:
        aligned = (tick // tick_spacing) * tick_spacing
    min_aligned = -((-MIN_TICK) // tick_spacing) * tick_spacing
    max_aligned = (MAX_TICK // tick_spacing) * tick_spacing
    return max(min_aligned, min(max_aligned, aligned))


def get_liquidity_for_amount0(
    sqrt_ratio_a_x96: int,
    sqrt_ratio_b_x96: int,
    amount0: int,
) -> int:
    """Compute max liquidity L supported by `amount0` across [sqrt_a, sqrt_b] (floor)."""
    if amount0 < 0:
        raise AMMValidationError("amount0 cannot be negative", code="NEGATIVE_AMOUNT")
    if sqrt_ratio_a_x96 > sqrt_ratio_b_x96:
        sqrt_ratio_a_x96, sqrt_ratio_b_x96 = sqrt_ratio_b_x96, sqrt_ratio_a_x96
    if sqrt_ratio_a_x96 == sqrt_ratio_b_x96 or amount0 == 0:
        return 0
    intermediate = mul_div(sqrt_ratio_a_x96, sqrt_ratio_b_x96, Q96)
    return mul_div(amount0, intermediate, sqrt_ratio_b_x96 - sqrt_ratio_a_x96)


def get_liquidity_for_amount1(
    sqrt_ratio_a_x96: int,
    sqrt_ratio_b_x96: int,
    amount1: int,
) -> int:
    """Compute max liquidity L supported by `amount1` across [sqrt_a, sqrt_b] (floor)."""
    if amount1 < 0:
        raise AMMValidationError("amount1 cannot be negative", code="NEGATIVE_AMOUNT")
    if sqrt_ratio_a_x96 > sqrt_ratio_b_x96:
        sqrt_ratio_a_x96, sqrt_ratio_b_x96 = sqrt_ratio_b_x96, sqrt_ratio_a_x96
    if sqrt_ratio_a_x96 == sqrt_ratio_b_x96 or amount1 == 0:
        return 0
    return mul_div(amount1, Q96, sqrt_ratio_b_x96 - sqrt_ratio_a_x96)


def get_liquidity_for_amounts(
    sqrt_ratio_x96: int,
    sqrt_ratio_a_x96: int,
    sqrt_ratio_b_x96: int,
    amount0: int,
    amount1: int,
) -> int:
    """Compute maximum liquidity L for given token0/token1 budget at current sqrt price."""
    if sqrt_ratio_a_x96 > sqrt_ratio_b_x96:
        sqrt_ratio_a_x96, sqrt_ratio_b_x96 = sqrt_ratio_b_x96, sqrt_ratio_a_x96
    if sqrt_ratio_x96 <= sqrt_ratio_a_x96:
        return get_liquidity_for_amount0(sqrt_ratio_a_x96, sqrt_ratio_b_x96, amount0)
    if sqrt_ratio_x96 < sqrt_ratio_b_x96:
        liq0 = get_liquidity_for_amount0(sqrt_ratio_x96, sqrt_ratio_b_x96, amount0)
        liq1 = get_liquidity_for_amount1(sqrt_ratio_a_x96, sqrt_ratio_x96, amount1)
        return min(liq0, liq1)
    return get_liquidity_for_amount1(sqrt_ratio_a_x96, sqrt_ratio_b_x96, amount1)


def get_amount0_delta(
    sqrt_ratio_a_x96: int,
    sqrt_ratio_b_x96: int,
    liquidity: int,
    *,
    round_up: bool,
) -> int:
    """Compute token0 delta for liquidity across [sqrt_a, sqrt_b].

    Formula: L * (sqrt_b - sqrt_a) * Q96 / (sqrt_a * sqrt_b)
    """
    if liquidity < 0:
        raise AMMValidationError("liquidity cannot be negative", code="NEGATIVE_LIQUIDITY")
    if sqrt_ratio_a_x96 > sqrt_ratio_b_x96:
        sqrt_ratio_a_x96, sqrt_ratio_b_x96 = sqrt_ratio_b_x96, sqrt_ratio_a_x96
    if sqrt_ratio_a_x96 <= 0:
        raise AMMValidationError("sqrt_ratio must be positive", code="NON_POSITIVE_SQRT_PRICE")
    if liquidity == 0 or sqrt_ratio_a_x96 == sqrt_ratio_b_x96:
        return 0
    numerator1 = liquidity << 96
    numerator2 = sqrt_ratio_b_x96 - sqrt_ratio_a_x96
    if round_up:
        step1 = mul_div_rounding_up(numerator1, numerator2, sqrt_ratio_b_x96)
        return div_rounding_up(step1, sqrt_ratio_a_x96)
    return mul_div(numerator1, numerator2, sqrt_ratio_b_x96) // sqrt_ratio_a_x96


def get_amount1_delta(
    sqrt_ratio_a_x96: int,
    sqrt_ratio_b_x96: int,
    liquidity: int,
    *,
    round_up: bool,
) -> int:
    """Compute token1 delta for liquidity across [sqrt_a, sqrt_b].

    Formula: L * (sqrt_b - sqrt_a) / Q96
    """
    if liquidity < 0:
        raise AMMValidationError("liquidity cannot be negative", code="NEGATIVE_LIQUIDITY")
    if sqrt_ratio_a_x96 > sqrt_ratio_b_x96:
        sqrt_ratio_a_x96, sqrt_ratio_b_x96 = sqrt_ratio_b_x96, sqrt_ratio_a_x96
    if liquidity == 0 or sqrt_ratio_a_x96 == sqrt_ratio_b_x96:
        return 0
    diff = sqrt_ratio_b_x96 - sqrt_ratio_a_x96
    if round_up:
        return mul_div_rounding_up(liquidity, diff, Q96)
    return mul_div(liquidity, diff, Q96)


def get_amounts_for_liquidity(
    sqrt_ratio_x96: int,
    sqrt_ratio_a_x96: int,
    sqrt_ratio_b_x96: int,
    liquidity: int,
    *,
    round_up: bool = False,
) -> Tuple[int, int]:
    """Compute (amount0, amount1) for a position with `liquidity` over [sqrt_a, sqrt_b]."""
    if sqrt_ratio_a_x96 > sqrt_ratio_b_x96:
        sqrt_ratio_a_x96, sqrt_ratio_b_x96 = sqrt_ratio_b_x96, sqrt_ratio_a_x96
    if sqrt_ratio_x96 <= sqrt_ratio_a_x96:
        amount0 = get_amount0_delta(sqrt_ratio_a_x96, sqrt_ratio_b_x96, liquidity, round_up=round_up)
        return amount0, 0
    if sqrt_ratio_x96 < sqrt_ratio_b_x96:
        amount0 = get_amount0_delta(sqrt_ratio_x96, sqrt_ratio_b_x96, liquidity, round_up=round_up)
        amount1 = get_amount1_delta(sqrt_ratio_a_x96, sqrt_ratio_x96, liquidity, round_up=round_up)
        return amount0, amount1
    amount1 = get_amount1_delta(sqrt_ratio_a_x96, sqrt_ratio_b_x96, liquidity, round_up=round_up)
    return 0, amount1


def get_next_sqrt_price_from_amount0_rounding_up(
    sqrt_px96: int,
    liquidity: int,
    amount: int,
    *,
    add: bool,
) -> int:
    """Compute next sqrtPriceX96 after adding or removing token0 (exact Uniswap v3 SqrtPriceMath)."""
    if amount == 0:
        return sqrt_px96
    if liquidity <= 0:
        raise AMMStateError("Cannot compute price delta with zero liquidity", code="ZERO_LIQUIDITY")
    numerator1 = liquidity << 96
    if add:
        # Exact formula without 256-bit overflow: ceil((L * Q96 * sqrtP) / (L * Q96 + amount * sqrtP))
        denominator = numerator1 + amount * sqrt_px96
        return mul_div_rounding_up(numerator1, sqrt_px96, denominator)
    else:
        product = amount * sqrt_px96
        if numerator1 <= product:
            raise AMMStateError("Token0 removal exceeds available liquidity", code="LIQUIDITY_UNDERFLOW")
        denominator = numerator1 - product
        return mul_div_rounding_up(numerator1, sqrt_px96, denominator)


def get_next_sqrt_price_from_amount1_rounding_down(
    sqrt_px96: int,
    liquidity: int,
    amount: int,
    *,
    add: bool,
) -> int:
    """Compute next sqrtPriceX96 after adding or removing token1 (exact Uniswap v3 SqrtPriceMath)."""
    if amount == 0:
        return sqrt_px96
    if liquidity <= 0:
        raise AMMStateError("Cannot compute price delta with zero liquidity", code="ZERO_LIQUIDITY")
    if add:
        quotient = (amount << 96) // liquidity
        return sqrt_px96 + quotient
    else:
        quotient = div_rounding_up(amount << 96, liquidity)
        if sqrt_px96 <= quotient:
            raise AMMStateError("Token1 removal exceeds available price", code="PRICE_UNDERFLOW")
        return sqrt_px96 - quotient


def get_next_sqrt_price_from_input(
    sqrt_px96: int,
    liquidity: int,
    amount_in: int,
    zero_for_one: bool,
) -> int:
    """Compute next sqrtPriceX96 given an exact input amount."""
    if zero_for_one:
        return get_next_sqrt_price_from_amount0_rounding_up(sqrt_px96, liquidity, amount_in, add=True)
    return get_next_sqrt_price_from_amount1_rounding_down(sqrt_px96, liquidity, amount_in, add=True)


def compute_swap_step(
    sqrt_ratio_current_x96: int,
    sqrt_ratio_target_x96: int,
    liquidity: int,
    amount_remaining: int,
    fee_pips: int,
) -> Tuple[int, int, int, int]:
    """Compute a single exact-input swap step within one constant-liquidity tick interval.

    Returns:
        (sqrt_ratio_next_x96, amount_in, amount_out, fee_amount)
    """
    if amount_remaining < 0:
        raise AMMValidationError("Exact-input swap requires non-negative amount_remaining", code="NEGATIVE_AMOUNT")
    if fee_pips < 0 or fee_pips >= FEE_DENOMINATOR:
        raise AMMValidationError(
            f"fee_pips must be in [0, {FEE_DENOMINATOR - 1}]",
            code="INVALID_FEE_PIPS",
            details={"fee_pips": fee_pips},
        )
    if amount_remaining == 0 or sqrt_ratio_current_x96 == sqrt_ratio_target_x96:
        return sqrt_ratio_current_x96, 0, 0, 0

    zero_for_one = sqrt_ratio_current_x96 >= sqrt_ratio_target_x96

    if liquidity == 0:
        # Zero active liquidity across this interval: price jumps directly to target with 0 swap amounts
        return sqrt_ratio_target_x96, 0, 0, 0

    amount_remaining_less_fee = mul_div(amount_remaining, FEE_DENOMINATOR - fee_pips, FEE_DENOMINATOR)

    if zero_for_one:
        amount_in_max = get_amount0_delta(
            sqrt_ratio_target_x96, sqrt_ratio_current_x96, liquidity, round_up=True
        )
    else:
        amount_in_max = get_amount1_delta(
            sqrt_ratio_current_x96, sqrt_ratio_target_x96, liquidity, round_up=True
        )

    if amount_remaining_less_fee >= amount_in_max:
        sqrt_ratio_next_x96 = sqrt_ratio_target_x96
        amount_in = amount_in_max
    else:
        sqrt_ratio_next_x96 = get_next_sqrt_price_from_input(
            sqrt_ratio_current_x96, liquidity, amount_remaining_less_fee, zero_for_one
        )
        # Clamp defensively against rounding overshooting target
        if zero_for_one and sqrt_ratio_next_x96 < sqrt_ratio_target_x96:
            sqrt_ratio_next_x96 = sqrt_ratio_target_x96
        elif not zero_for_one and sqrt_ratio_next_x96 > sqrt_ratio_target_x96:
            sqrt_ratio_next_x96 = sqrt_ratio_target_x96

        if zero_for_one:
            amount_in = get_amount0_delta(
                sqrt_ratio_next_x96, sqrt_ratio_current_x96, liquidity, round_up=True
            )
        else:
            amount_in = get_amount1_delta(
                sqrt_ratio_current_x96, sqrt_ratio_next_x96, liquidity, round_up=True
            )

    reached_target = sqrt_ratio_next_x96 == sqrt_ratio_target_x96

    if zero_for_one:
        amount_out = get_amount1_delta(
            sqrt_ratio_next_x96, sqrt_ratio_current_x96, liquidity, round_up=False
        )
    else:
        amount_out = get_amount0_delta(
            sqrt_ratio_current_x96, sqrt_ratio_next_x96, liquidity, round_up=False
        )

    if fee_pips == 0:
        fee_amount = 0
    elif not reached_target:
        # Entire remaining input was consumed; fee is remainder above net amount_in
        fee_amount = max(0, amount_remaining - amount_in)
    else:
        fee_amount = mul_div_rounding_up(amount_in, fee_pips, FEE_DENOMINATOR - fee_pips)

    return sqrt_ratio_next_x96, amount_in, amount_out, fee_amount


def sub_uint256(a: int, b: int) -> int:
    """Modular uint256 subtraction matching Uniswap v3 fee-growth wrap semantics."""
    return (a - b) % UINT256_MOD


def add_uint256(a: int, b: int) -> int:
    """Modular uint256 addition matching Uniswap v3 fee-growth wrap semantics."""
    return (a + b) % UINT256_MOD


def compute_fee_growth_inside(
    tick_current: int,
    tick_lower: int,
    tick_upper: int,
    fee_growth_global_x128: int,
    fee_growth_outside_lower_x128: int,
    fee_growth_outside_upper_x128: int,
) -> int:
    """Compute exact Q128.128 fee growth inside [tick_lower, tick_upper)."""
    if tick_current >= tick_lower:
        fee_growth_below = fee_growth_outside_lower_x128
    else:
        fee_growth_below = sub_uint256(fee_growth_global_x128, fee_growth_outside_lower_x128)

    if tick_current < tick_upper:
        fee_growth_above = fee_growth_outside_upper_x128
    else:
        fee_growth_above = sub_uint256(fee_growth_global_x128, fee_growth_outside_upper_x128)

    return sub_uint256(sub_uint256(fee_growth_global_x128, fee_growth_below), fee_growth_above)


def compute_fees_owed(
    fee_growth_inside_x128: int,
    fee_growth_inside_last_x128: int,
    liquidity: int,
) -> int:
    """Compute exact integer base-unit fees owed since last position checkpoint (floor)."""
    if liquidity <= 0:
        return 0
    delta = sub_uint256(fee_growth_inside_x128, fee_growth_inside_last_x128)
    return mul_div(delta, liquidity, Q128)


# ---------------------------------------------------------------------------
# Independent Analytical Decimal Oracle (for M1/M3 baseline verification)
# ---------------------------------------------------------------------------


def analytical_amounts_for_liquidity(
    price_human: Decimal,
    price_lower_human: Decimal,
    price_upper_human: Decimal,
    liquidity_human: Decimal,
) -> Tuple[Decimal, Decimal]:
    """Continuous real-valued concentrated-liquidity formula in human units.

    Given human-scaled L_h:
      - If P <= P_a: x = L_h * (1/sqrt(P_a) - 1/sqrt(P_b)), y = 0
      - If P_a < P < P_b: x = L_h * (1/sqrt(P) - 1/sqrt(P_b)), y = L_h * (sqrt(P) - sqrt(P_a))
      - If P >= P_b: x = 0, y = L_h * (sqrt(P_b) - sqrt(P_a))
    """
    with localcontext() as ctx:
        ctx.prec = 50
        sp = price_human.sqrt()
        sa = price_lower_human.sqrt()
        sb = price_upper_human.sqrt()
        if sp <= sa:
            return liquidity_human * (Decimal(1) / sa - Decimal(1) / sb), Decimal(0)
        if sp < sb:
            return liquidity_human * (Decimal(1) / sp - Decimal(1) / sb), liquidity_human * (sp - sa)
        return Decimal(0), liquidity_human * (sb - sa)


def analytical_impermanent_loss_ratio(
    price_initial: Decimal,
    price_final: Decimal,
    price_lower: Decimal,
    price_upper: Decimal,
) -> Decimal:
    """Closed-form concentrated-liquidity IL ratio: (V_LP(P1) / V_HODL(P1)) - 1.

    Always <= 0 for any price_final != price_initial when price_initial in [price_lower, price_upper].
    """
    with localcontext() as ctx:
        ctx.prec = 50
        x0, y0 = analytical_amounts_for_liquidity(price_initial, price_lower, price_upper, Decimal(1))
        x1, y1 = analytical_amounts_for_liquidity(price_final, price_lower, price_upper, Decimal(1))
        v_hodl = x0 * price_final + y0
        v_lp = x1 * price_final + y1
        if v_hodl == 0:
            return Decimal(0)
        return (v_lp / v_hodl) - Decimal(1)
