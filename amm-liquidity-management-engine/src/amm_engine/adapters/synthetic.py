"""Deterministic seeded synthetic swap-stream generator for offline research."""

from __future__ import annotations

import math
import random
from decimal import Decimal
from typing import List, Tuple

from ..math_clmm import price_to_sqrt_price_x96
from ..models import ChainFinality, PoolConfig, SwapEvent


class SyntheticSwapGenerator:
    """Generates reproducible swap events driven by a seeded stochastic price/order-flow process.

    Note: Uses Python's `random.Random(seed)` exclusively inside this offline generator;
    core pool math receives exact integer base-unit SwapEvents with zero randomness.
    """

    @staticmethod
    def generate_swaps(
        pool_config: PoolConfig,
        *,
        num_steps: int,
        seed: int = 42,
        start_timestamp_s: int = 1_700_000_000,
        step_interval_s: int = 3_600,
        start_block: int = 18_500_000,
        blocks_per_step: int = 300,
        base_token0_swap_human: Decimal = Decimal("12.5"),
        base_token1_swap_human: Decimal = Decimal("25000"),
        drift_bias: float = 0.04,
        volatility_scale: float = 0.65,
    ) -> Tuple[SwapEvent, ...]:
        """Generate a reproducible multi-step sequence of SwapEvents."""
        rng = random.Random(seed)
        events: List[SwapEvent] = []

        # Create alternating mean-reverting + trending regimes so policies experience
        # both sustained trend breakouts and choppy oscillation.
        regime = 1.0
        for step in range(num_steps):
            if step > 0 and step % 24 == 0:
                regime = -regime

            # Sample direction with slight regime drift
            p_zero_for_one = 0.5 - (drift_bias * regime)
            zero_for_one = rng.random() < p_zero_for_one

            # Lognormal order size multiplier
            size_mult = math.exp(rng.gauss(0.0, volatility_scale))
            size_mult = max(0.15, min(size_mult, 4.5))
            mult_dec = Decimal(f"{size_mult:.6f}")

            if zero_for_one:
                raw_amount = max(1, pool_config.token0.to_raw(base_token0_swap_human * mult_dec))
            else:
                raw_amount = max(1, pool_config.token1.to_raw(base_token1_swap_human * mult_dec))

            events.append(
                SwapEvent(
                    event_id=f"syn-{seed}-{step + 1:04d}",
                    timestamp_s=start_timestamp_s + (step + 1) * step_interval_s,
                    block_number=start_block + (step + 1) * blocks_per_step,
                    zero_for_one=zero_for_one,
                    amount_in=raw_amount,
                    sqrt_price_limit_x96=0,
                    finality=ChainFinality.FINALIZED,
                    venue=pool_config.venue,
                )
            )
        return tuple(events)

    @staticmethod
    def price_path_to_targeted_swaps(
        pool_config: PoolConfig,
        target_prices: List[Decimal],
        *,
        start_timestamp_s: int = 1_700_000_000,
        step_interval_s: int = 3_600,
        start_block: int = 18_500_000,
        blocks_per_step: int = 300,
        max_input_token0_raw: int = 10**24,
        max_input_token1_raw: int = 10**24,
    ) -> Tuple[SwapEvent, ...]:
        """Convert an explicit target price path into price-limited SwapEvents.

        Each swap carries an exact `sqrt_price_limit_x96` corresponding to the target price,
        forcing the pool to move cleanly to that price along the CLMM curve while accruing
        exact fees along the traversed liquidity intervals.
        """
        events: List[SwapEvent] = []
        prev_sqrt = pool_config.initial_sqrt_price_x96
        for idx, target_p in enumerate(target_prices):
            target_sqrt = price_to_sqrt_price_x96(
                target_p, pool_config.token0.decimals, pool_config.token1.decimals
            )
            if target_sqrt == prev_sqrt:
                continue
            zero_for_one = target_sqrt < prev_sqrt
            amount_in = max_input_token0_raw if zero_for_one else max_input_token1_raw
            events.append(
                SwapEvent(
                    event_id=f"path-{idx + 1:04d}",
                    timestamp_s=start_timestamp_s + (idx + 1) * step_interval_s,
                    block_number=start_block + (idx + 1) * blocks_per_step,
                    zero_for_one=zero_for_one,
                    amount_in=amount_in,
                    sqrt_price_limit_x96=target_sqrt,
                    finality=ChainFinality.FINALIZED,
                    venue=pool_config.venue,
                )
            )
            prev_sqrt = target_sqrt
        return tuple(events)
