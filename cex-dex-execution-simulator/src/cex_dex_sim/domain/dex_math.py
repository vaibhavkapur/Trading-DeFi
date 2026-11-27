"""Pure constant-product DEX AMM swap and gas cost math using exact integer arithmetic.

Follows exact Uniswap V2 integer rounding rules:
- Exact-in swap: amount_out = floor((amount_in * (10000 - fee_bps) * reserve_out) / (reserve_in * 10000 + amount_in * (10000 - fee_bps)))
- Exact-out swap: amount_in = floor((reserve_in * amount_out * 10000) / ((reserve_out - amount_out) * (10000 - fee_bps))) + 1

Guarantees:
- Never drains a pool reserve to zero or fills beyond available liquidity.
- Enforces optional max slippage tolerance against pre-swap spot price.
- Accounts for gas in native atomic units and quote atomic units.
"""

from __future__ import annotations

from typing import Optional, Tuple

from cex_dex_sim.domain.models import DexPoolState, DexSwapResult, GasSnapshot, LegStatus, Side
from cex_dex_sim.domain.units import (
    BPS_DENOMINATOR,
    bps_fee_ceil,
    compute_quote_atomic,
    implied_price_e8,
)
from cex_dex_sim.errors import InsufficientLiquidityError


def compute_pool_spot_price_e8(pool: DexPoolState) -> int:
    """Instantaneous marginal spot price (quote per base) scaled by 1e8."""
    if pool.reserve_base_atomic <= 0 or pool.reserve_quote_atomic <= 0:
        raise InsufficientLiquidityError(
            f"Pool {pool.pool_id} has zero reserve",
            details={
                "pool_id": pool.pool_id,
                "reserve_base_atomic": pool.reserve_base_atomic,
                "reserve_quote_atomic": pool.reserve_quote_atomic,
            },
        )
    return implied_price_e8(
        pool.reserve_base_atomic,
        pool.reserve_quote_atomic,
        pool.base_decimals,
        pool.quote_decimals,
    )


def quote_amm_out(
    amount_in_atomic: int,
    reserve_in_atomic: int,
    reserve_out_atomic: int,
    lp_fee_bps: int,
) -> int:
    """Uniswap V2 exact-input integer swap output (floor rounding)."""
    if amount_in_atomic <= 0:
        raise ValueError(f"amount_in_atomic must be positive, got {amount_in_atomic}")
    if reserve_in_atomic <= 0 or reserve_out_atomic <= 0:
        raise InsufficientLiquidityError("Pool reserves must be positive")
    if lp_fee_bps < 0 or lp_fee_bps >= BPS_DENOMINATOR:
        raise ValueError(f"lp_fee_bps out of range: {lp_fee_bps}")

    fee_factor = BPS_DENOMINATOR - lp_fee_bps
    amount_in_with_fee = amount_in_atomic * fee_factor
    numerator = amount_in_with_fee * reserve_out_atomic
    denominator = reserve_in_atomic * BPS_DENOMINATOR + amount_in_with_fee
    amount_out = numerator // denominator
    if amount_out >= reserve_out_atomic:
        raise InsufficientLiquidityError("Swap would exhaust output reserve")
    return amount_out


def quote_amm_in(
    amount_out_atomic: int,
    reserve_in_atomic: int,
    reserve_out_atomic: int,
    lp_fee_bps: int,
) -> int:
    """Uniswap V2 exact-output integer required input (ceil+1 rounding)."""
    if amount_out_atomic <= 0:
        raise ValueError(f"amount_out_atomic must be positive, got {amount_out_atomic}")
    if reserve_in_atomic <= 0 or reserve_out_atomic <= 0:
        raise InsufficientLiquidityError("Pool reserves must be positive")
    if amount_out_atomic >= reserve_out_atomic:
        raise InsufficientLiquidityError(
            "Requested output meets or exceeds available pool reserve",
            details={
                "requested_out_atomic": amount_out_atomic,
                "reserve_out_atomic": reserve_out_atomic,
            },
        )
    if lp_fee_bps < 0 or lp_fee_bps >= BPS_DENOMINATOR:
        raise ValueError(f"lp_fee_bps out of range: {lp_fee_bps}")

    fee_factor = BPS_DENOMINATOR - lp_fee_bps
    numerator = reserve_in_atomic * amount_out_atomic * BPS_DENOMINATOR
    denominator = (reserve_out_atomic - amount_out_atomic) * fee_factor
    return (numerator // denominator) + 1


def compute_gas_cost(gas_units: int, gas_snapshot: GasSnapshot) -> Tuple[int, int]:
    """Return (gas_cost_native_atomic, gas_cost_quote_atomic) using exact integer rounding up."""
    if gas_units < 0:
        raise ValueError(f"gas_units must be non-negative, got {gas_units}")
    if gas_snapshot.gas_price_wei < 0:
        raise ValueError(f"gas_price_wei must be non-negative, got {gas_snapshot.gas_price_wei}")
    gas_native = gas_units * gas_snapshot.gas_price_wei
    if gas_native == 0:
        return 0, 0
    gas_quote = compute_quote_atomic(
        gas_native,
        gas_snapshot.native_price_quote_e8,
        gas_snapshot.native_decimals,
        gas_snapshot.quote_decimals,
        round_up=True,
    )
    return gas_native, gas_quote


def simulate_dex_swap(
    pool: DexPoolState,
    gas: GasSnapshot,
    side: Side,
    requested_base_atomic: int,
    *,
    gas_units: int,
    max_slippage_bps: Optional[int] = None,
) -> DexSwapResult:
    """Simulate a DEX swap for exact base quantity on a constant-product pool.

    - Side.BUY: buy exact `requested_base_atomic` out of pool by paying quote in.
    - Side.SELL: sell exact `requested_base_atomic` into pool and receive quote out.
    """
    if requested_base_atomic <= 0:
        raise ValueError(f"requested_base_atomic must be positive, got {requested_base_atomic}")

    gas_native, gas_quote = compute_gas_cost(gas_units, gas)
    spot_before = compute_pool_spot_price_e8(pool)

    # Reject if pool liquidity cannot satisfy exact base output (BUY) or would yield 0 quote (SELL)
    if side == Side.BUY:
        if requested_base_atomic >= pool.reserve_base_atomic:
            return DexSwapResult(
                venue=pool.venue,
                pool_id=pool.pool_id,
                side=side,
                requested_base_atomic=requested_base_atomic,
                executed_base_atomic=0,
                gross_quote_atomic=0,
                lp_fee_quote_atomic=0,
                gas_units=gas_units,
                gas_cost_native_atomic=0,
                gas_cost_quote_atomic=0,
                net_quote_atomic=0,
                effective_price_e8=None,
                spot_price_before_e8=spot_before,
                spot_price_after_e8=spot_before,
                new_reserve_base_atomic=pool.reserve_base_atomic,
                new_reserve_quote_atomic=pool.reserve_quote_atomic,
                status=LegStatus.REJECTED,
                reject_reason="INSUFFICIENT_POOL_LIQUIDITY",
            )
        gross_quote_in = quote_amm_in(
            requested_base_atomic,
            pool.reserve_quote_atomic,
            pool.reserve_base_atomic,
            pool.lp_fee_bps,
        )
        lp_fee_quote = bps_fee_ceil(gross_quote_in, pool.lp_fee_bps)
        new_res_base = pool.reserve_base_atomic - requested_base_atomic
        new_res_quote = pool.reserve_quote_atomic + gross_quote_in
        eff_price = implied_price_e8(
            requested_base_atomic, gross_quote_in, pool.base_decimals, pool.quote_decimals
        )
        spot_after = implied_price_e8(
            new_res_base, new_res_quote, pool.base_decimals, pool.quote_decimals
        )

        # Slippage check against pre-swap spot price
        if max_slippage_bps is not None:
            max_allowed_price = (spot_before * (BPS_DENOMINATOR + max_slippage_bps)) // BPS_DENOMINATOR
            if eff_price > max_allowed_price:
                return DexSwapResult(
                    venue=pool.venue,
                    pool_id=pool.pool_id,
                    side=side,
                    requested_base_atomic=requested_base_atomic,
                    executed_base_atomic=0,
                    gross_quote_atomic=0,
                    lp_fee_quote_atomic=0,
                    gas_units=gas_units,
                    gas_cost_native_atomic=gas_native,
                    gas_cost_quote_atomic=gas_quote,
                    net_quote_atomic=gas_quote,  # Failed on-chain tx still burns gas if reverted on-chain
                    effective_price_e8=None,
                    spot_price_before_e8=spot_before,
                    spot_price_after_e8=spot_before,
                    new_reserve_base_atomic=pool.reserve_base_atomic,
                    new_reserve_quote_atomic=pool.reserve_quote_atomic,
                    status=LegStatus.REJECTED,
                    reject_reason="SLIPPAGE_LIMIT_EXCEEDED",
                )

        # Constant-product invariant check
        assert new_res_base * new_res_quote >= pool.reserve_base_atomic * pool.reserve_quote_atomic
        net_quote = gross_quote_in + gas_quote
        return DexSwapResult(
            venue=pool.venue,
            pool_id=pool.pool_id,
            side=side,
            requested_base_atomic=requested_base_atomic,
            executed_base_atomic=requested_base_atomic,
            gross_quote_atomic=gross_quote_in,
            lp_fee_quote_atomic=lp_fee_quote,
            gas_units=gas_units,
            gas_cost_native_atomic=gas_native,
            gas_cost_quote_atomic=gas_quote,
            net_quote_atomic=net_quote,
            effective_price_e8=eff_price,
            spot_price_before_e8=spot_before,
            spot_price_after_e8=spot_after,
            new_reserve_base_atomic=new_res_base,
            new_reserve_quote_atomic=new_res_quote,
            status=LegStatus.FILLED,
            reject_reason=None,
        )

    # Side.SELL: exact base in -> quote out
    gross_quote_out = quote_amm_out(
        requested_base_atomic,
        pool.reserve_base_atomic,
        pool.reserve_quote_atomic,
        pool.lp_fee_bps,
    )
    if gross_quote_out <= 0:
        return DexSwapResult(
            venue=pool.venue,
            pool_id=pool.pool_id,
            side=side,
            requested_base_atomic=requested_base_atomic,
            executed_base_atomic=0,
            gross_quote_atomic=0,
            lp_fee_quote_atomic=0,
            gas_units=gas_units,
            gas_cost_native_atomic=0,
            gas_cost_quote_atomic=0,
            net_quote_atomic=0,
            effective_price_e8=None,
            spot_price_before_e8=spot_before,
            spot_price_after_e8=spot_before,
            new_reserve_base_atomic=pool.reserve_base_atomic,
            new_reserve_quote_atomic=pool.reserve_quote_atomic,
            status=LegStatus.REJECTED,
            reject_reason="DUST_OUTPUT_ZERO",
        )

    # Equivalent no-fee output to measure explicit LP fee share in quote units
    no_fee_out = quote_amm_out(
        requested_base_atomic,
        pool.reserve_base_atomic,
        pool.reserve_quote_atomic,
        0,
    )
    lp_fee_quote = max(0, no_fee_out - gross_quote_out)

    new_res_base = pool.reserve_base_atomic + requested_base_atomic
    new_res_quote = pool.reserve_quote_atomic - gross_quote_out
    eff_price = implied_price_e8(
        requested_base_atomic, gross_quote_out, pool.base_decimals, pool.quote_decimals
    )
    spot_after = implied_price_e8(
        new_res_base, new_res_quote, pool.base_decimals, pool.quote_decimals
    )

    if max_slippage_bps is not None:
        min_allowed_price = (spot_before * (BPS_DENOMINATOR - max_slippage_bps)) // BPS_DENOMINATOR
        if eff_price < min_allowed_price:
            return DexSwapResult(
                venue=pool.venue,
                pool_id=pool.pool_id,
                side=side,
                requested_base_atomic=requested_base_atomic,
                executed_base_atomic=0,
                gross_quote_atomic=0,
                lp_fee_quote_atomic=0,
                gas_units=gas_units,
                gas_cost_native_atomic=gas_native,
                gas_cost_quote_atomic=gas_quote,
                net_quote_atomic=-gas_quote,
                effective_price_e8=None,
                spot_price_before_e8=spot_before,
                spot_price_after_e8=spot_before,
                new_reserve_base_atomic=pool.reserve_base_atomic,
                new_reserve_quote_atomic=pool.reserve_quote_atomic,
                status=LegStatus.REJECTED,
                reject_reason="SLIPPAGE_LIMIT_EXCEEDED",
            )

    assert new_res_base * new_res_quote >= pool.reserve_base_atomic * pool.reserve_quote_atomic
    net_quote = gross_quote_out - gas_quote
    return DexSwapResult(
        venue=pool.venue,
        pool_id=pool.pool_id,
        side=side,
        requested_base_atomic=requested_base_atomic,
        executed_base_atomic=requested_base_atomic,
        gross_quote_atomic=gross_quote_out,
        lp_fee_quote_atomic=lp_fee_quote,
        gas_units=gas_units,
        gas_cost_native_atomic=gas_native,
        gas_cost_quote_atomic=gas_quote,
        net_quote_atomic=net_quote,
        effective_price_e8=eff_price,
        spot_price_before_e8=spot_before,
        spot_price_after_e8=spot_after,
        new_reserve_base_atomic=new_res_base,
        new_reserve_quote_atomic=new_res_quote,
        status=LegStatus.FILLED,
        reject_reason=None,
    )
