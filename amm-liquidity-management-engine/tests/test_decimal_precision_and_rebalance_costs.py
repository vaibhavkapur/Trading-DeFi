"""Boundary and failure tests: token decimal precision, rounding invariants, and rebalance P&L."""

from __future__ import annotations

import sys
import unittest
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from amm_engine.adapters.json_fixture import JsonFixtureAdapter
from amm_engine.engine import run_simulation
from amm_engine.errors import AMMValidationError
from amm_engine.math_clmm import align_tick_to_spacing, price_to_sqrt_price_x96, sqrt_price_x96_to_tick
from amm_engine.models import (
    ChainFinality,
    PolicyConfig,
    PolicyType,
    PoolConfig,
    RebalanceCostModel,
    SwapEvent,
    TickRange,
    TokenSpec,
)


class TestDecimalPrecisionAndRebalanceCosts(unittest.TestCase):
    def test_wbtc8_usdc6_asymmetric_decimal_fixture(self) -> None:
        """Required boundary scenario: Token decimal and rounding precision (8 vs 6 decimals)."""
        adapter = JsonFixtureAdapter()
        bundle = adapter.load_scenario(str(PROJECT_ROOT / "data" / "fixtures" / "decimal_precision_edge.json"))
        policy = PolicyConfig("wbtc_passive", PolicyType.PASSIVE, half_width_ticks=1200)

        res = run_simulation(
            bundle.pool_config,
            policy,
            bundle.swaps,
            initial_range=bundle.initial_range,
            initial_amount0=bundle.initial_amount0,
            initial_amount1=bundle.initial_amount1,
            cost_model=bundle.cost_model,
        )

        for snap in res.snapshots:
            # Strict integer base-unit invariants
            self.assertIsInstance(snap.amount0, int)
            self.assertIsInstance(snap.amount1, int)
            self.assertGreaterEqual(snap.amount0, 0)
            self.assertGreaterEqual(snap.amount1, 0)
            self.assertGreaterEqual(snap.uncollected_fees_0, 0)
            self.assertGreaterEqual(snap.uncollected_fees_1, 0)
            # Exact P&L identities
            self.assertEqual(snap.net_pnl_token1, snap.net_value_token1 - res.metrics.initial_value_token1)
            self.assertEqual(snap.pnl_vs_hodl_token1, snap.net_value_token1 - snap.hodl_value_token1)

        # Dust swap (1000 sats) + medium swaps should accrue positive fees in both tokens
        final_snap = res.snapshots[-1]
        self.assertGreater(final_snap.uncollected_fees_0, 0)
        self.assertGreater(final_snap.uncollected_fees_1, 0)

    def test_zero_decimal_vs_18_decimal_and_dust_rejection(self) -> None:
        t0 = TokenSpec("NFTX", 0)
        t1 = TokenSpec("DAI", 18)
        sp = price_to_sqrt_price_x96(Decimal("500"), t0.decimals, t1.decimals)
        center = align_tick_to_spacing(sqrt_price_x96_to_tick(sp), 60)
        cfg = PoolConfig(
            pool_id="dec0-dec18",
            chain_id=1,
            venue="uniswap_v3_sim",
            token0=t0,
            token1=t1,
            fee_pips=3000,
            tick_spacing=60,
            initial_sqrt_price_x96=sp,
        )
        policy = PolicyConfig("dec0_passive", PolicyType.PASSIVE, half_width_ticks=1200)

        # Dust capital too small to mint >= 1 liquidity unit must fail explicitly (no silent 0-L mint)
        with self.assertRaises(AMMValidationError) as ctx:
            run_simulation(
                cfg,
                policy,
                [],
                initial_range=TickRange(center - 1200, center + 1200),
                initial_amount0=0,
                initial_amount1=1,  # 1 wei of DAI with 0 NFTX cannot mint active range
            )
        self.assertEqual(ctx.exception.code, "INSUFFICIENT_INITIAL_CAPITAL")

        # Valid 0-decimal / 18-decimal mint & 1-unit token0 swap
        res = run_simulation(
            cfg,
            policy,
            [SwapEvent("one-unit", 1000, 10, True, 1, finality=ChainFinality.FINALIZED)],
            initial_range=TickRange(center - 1200, center + 1200),
            initial_amount0=100,
            initial_amount1=50_000 * 10**18,
        )
        self.assertGreater(res.snapshots[-1].amount0, 0)
        self.assertGreater(res.snapshots[-1].amount1, 0)

    def test_rebalance_value_conservation_and_fee_compounding_no_double_count(self) -> None:
        weth = TokenSpec("WETH", 18)
        usdc = TokenSpec("USDC", 6)
        sp = price_to_sqrt_price_x96(Decimal("2000"), weth.decimals, usdc.decimals)
        center = align_tick_to_spacing(sqrt_price_x96_to_tick(sp), 10)
        cfg = PoolConfig(
            pool_id="rebal-accounting",
            chain_id=1,
            venue="uniswap_v3_sim",
            token0=weth,
            token1=usdc,
            fee_pips=3000,
            tick_spacing=10,
            initial_sqrt_price_x96=sp,
            background_liquidity=10**17,
        )
        swaps = [
            SwapEvent("s1", 1000, 10, False, 500_000 * 10**6, finality=ChainFinality.FINALIZED),
            SwapEvent("s2", 2000, 20, True, 150 * 10**18, finality=ChainFinality.FINALIZED),
            SwapEvent("s3", 3000, 30, False, 300_000 * 10**6, finality=ChainFinality.FINALIZED),
        ]
        cost_model = RebalanceCostModel(
            gas_units_burn_mint=250_000,
            gas_units_swap=100_000,
            gas_price_gwei=Decimal("20"),
            native_token_price_in_token1=Decimal("2000"),
            rebalance_swap_fee_pips=500,
            rebalance_slippage_bps=Decimal("2"),
        )

        for compound in (False, True):
            with self.subTest(compound_fees=compound):
                pol = PolicyConfig(
                    name=f"periodic_cmp_{compound}",
                    policy_type=PolicyType.PERIODIC,
                    half_width_ticks=600,
                    rebalance_interval_steps=1,
                    compound_fees=compound,
                )
                res = run_simulation(
                    cfg,
                    pol,
                    swaps,
                    initial_range=TickRange(center - 600, center + 600),
                    initial_amount0=10 * 10**18,
                    initial_amount1=20_000 * 10**6,
                    cost_model=cost_model,
                )
                self.assertEqual(len(res.rebalances), 3)
                for rb in res.rebalances:
                    # Value before vs after rebalance must equal -swap_cost_token1 within tiny rounding
                    p = rb.price_token1_per_token0
                    val_before = weth.to_human(rb.amount0_before) * p + usdc.to_human(rb.amount1_before)
                    val_after = (
                        weth.to_human(rb.amount0_after + rb.unallocated_0) * p
                        + usdc.to_human(rb.amount1_after + rb.unallocated_1)
                    )
                    self.assertLess(abs((val_before - val_after) - rb.swap_cost_token1), Decimal("0.01"))
                    expected_gas = cost_model.gas_cost_in_token1(include_swap=rb.swap_performed)
                    self.assertEqual(rb.gas_cost_token1, expected_gas)
                    self.assertEqual(rb.total_cost_token1, rb.gas_cost_token1 + rb.swap_cost_token1)


if __name__ == "__main__":
    unittest.main()
