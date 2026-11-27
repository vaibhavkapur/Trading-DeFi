"""Domain correctness tests: reference fixture reconciliation and price crossing range boundaries."""

from __future__ import annotations

import sys
import unittest
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from amm_engine.adapters.json_fixture import JsonFixtureAdapter
from amm_engine.engine import run_simulation
from amm_engine.math_clmm import (
    analytical_amounts_for_liquidity,
    sqrt_price_x96_to_price,
    tick_to_sqrt_price_x96,
)
from amm_engine.models import ChainFinality, PolicyConfig, PolicyType, PoolConfig, SwapEvent, TickRange, TokenSpec
from amm_engine.pool import ConcentratedLiquidityPool


class TestPoolSwapsAndBoundaries(unittest.TestCase):
    def test_reference_hand_calculated_fixture_reconciliation(self) -> None:
        adapter = JsonFixtureAdapter()
        bundle = adapter.load_scenario(str(PROJECT_ROOT / "data" / "fixtures" / "reference_hand_calculated.json"))
        policy = PolicyConfig("ref_passive", PolicyType.PASSIVE, half_width_ticks=600)

        res = run_simulation(
            bundle.pool_config,
            policy,
            bundle.swaps,
            initial_range=bundle.initial_range,
            initial_liquidity=bundle.initial_liquidity,
            cost_model=bundle.cost_model,
        )

        # Verify against independent analytical formula at all 3 snapshots (init, swap1, swap2)
        p_low = sqrt_price_x96_to_price(tick_to_sqrt_price_x96(-600), 18, 18)
        p_high = sqrt_price_x96_to_price(tick_to_sqrt_price_x96(600), 18, 18)
        liq_human = Decimal("1000")

        for snap in res.snapshots:
            ana_x, ana_y = analytical_amounts_for_liquidity(snap.price_token1_per_token0, p_low, p_high, liq_human)
            eng_x = bundle.pool_config.token0.to_human(snap.amount0)
            eng_y = bundle.pool_config.token1.to_human(snap.amount1)
            self.assertLess(abs(eng_x - ana_x), Decimal("1e-15"))
            self.assertLess(abs(eng_y - ana_y), Decimal("1e-15"))

        # Hand-calculated exact swap fees: 0.30% of 10 TKA = 0.03 TKA, 0.30% of 10 TKB = 0.03 TKB
        final_snap = res.snapshots[-1]
        fee0_human = bundle.pool_config.token0.to_human(final_snap.uncollected_fees_0)
        fee1_human = bundle.pool_config.token1.to_human(final_snap.uncollected_fees_1)
        self.assertLess(abs(fee0_human - Decimal("0.03")), Decimal("1e-6"))
        self.assertLess(abs(fee1_human - Decimal("0.03")), Decimal("1e-6"))
        self.assertGreater(res.metrics.pnl_vs_hodl_token1, Decimal("0.059"))

    def test_price_crosses_lower_and_upper_range_boundaries(self) -> None:
        """Required domain correctness scenario: Price crosses range boundaries."""
        adapter = JsonFixtureAdapter()
        bundle = adapter.load_scenario(str(PROJECT_ROOT / "data" / "fixtures" / "boundary_crossing_swaps.json"))
        half_w = (bundle.initial_range.tick_upper - bundle.initial_range.tick_lower) // 2
        policy = PolicyConfig("boundary_passive", PolicyType.PASSIVE, half_width_ticks=half_w)

        res = run_simulation(
            bundle.pool_config,
            policy,
            bundle.swaps,
            initial_range=bundle.initial_range,
            initial_amount0=bundle.initial_amount0,
            initial_amount1=bundle.initial_amount1,
            cost_model=bundle.cost_model,
        )

        # Target prices: [1900, 1650 (below), 1600 (OOR below), 1950 (back in), 2400 (above), 2500 (OOR above), 2000]
        snaps = res.snapshots
        self.assertEqual(len(snaps), 8)  # init + 7 swaps

        # Step 2: Crossed below lower tick -> 100% token0, 0 token1, out of range
        self.assertFalse(snaps[2].in_range)
        self.assertGreater(snaps[2].amount0, 0)
        self.assertEqual(snaps[2].amount1, 0)

        # Step 3: Swap entirely below lower bound -> LP accrues ZERO additional fees
        self.assertFalse(snaps[3].in_range)
        self.assertEqual(snaps[3].uncollected_fees_0, snaps[2].uncollected_fees_0)
        self.assertEqual(snaps[3].uncollected_fees_1, snaps[2].uncollected_fees_1)

        # Step 4: Crossed back in-range -> both tokens > 0 and fees increased
        self.assertTrue(snaps[4].in_range)
        self.assertGreater(snaps[4].amount0, 0)
        self.assertGreater(snaps[4].amount1, 0)
        self.assertGreater(snaps[4].uncollected_fees_1, snaps[3].uncollected_fees_1)

        # Step 5: Crossed above upper tick -> 0 token0, 100% token1, out of range
        self.assertFalse(snaps[5].in_range)
        self.assertEqual(snaps[5].amount0, 0)
        self.assertGreater(snaps[5].amount1, 0)

        # Step 6: Swap entirely above upper bound -> LP accrues ZERO additional fees
        self.assertFalse(snaps[6].in_range)
        self.assertEqual(snaps[6].uncollected_fees_0, snaps[5].uncollected_fees_0)
        self.assertEqual(snaps[6].uncollected_fees_1, snaps[5].uncollected_fees_1)

        # Step 7: Returned to P0=2000 -> back in range, IL near 0, positive net P&L from fees
        self.assertTrue(snaps[7].in_range)
        self.assertGreater(res.diagnostics.tick_boundary_crossings, 0)
        self.assertLess(abs(snaps[7].impermanent_loss_token1), Decimal("0.01"))
        self.assertGreater(snaps[7].fee_income_token1, Decimal("0"))
        self.assertGreater(snaps[7].pnl_vs_hodl_token1, Decimal("0"))

    def test_tick_crossing_active_liquidity_conservation(self) -> None:
        t0 = TokenSpec("T0", 18)
        t1 = TokenSpec("T1", 18)
        bg = 500_000_000_000_000_000_000
        cfg = PoolConfig(
            pool_id="liq-conservation",
            chain_id=1,
            venue="uniswap_v3_sim",
            token0=t0,
            token1=t1,
            fee_pips=3000,
            tick_spacing=60,
            initial_sqrt_price_x96=tick_to_sqrt_price_x96(0),
            background_liquidity=bg,
        )
        pool = ConcentratedLiquidityPool(cfg)
        pos_liq = 1_000_000_000_000_000_000_000
        pool.mint_position("lp-1", TickRange(-120, 120), pos_liq)
        self.assertEqual(pool.active_liquidity, bg + pos_liq)

        # Push price strictly below -120
        sw_down = SwapEvent(
            "sw-down",
            1000,
            10,
            True,
            10**23,
            sqrt_price_limit_x96=tick_to_sqrt_price_x96(-240),
            finality=ChainFinality.FINALIZED,
        )
        res_down = pool.apply_swap(sw_down)
        self.assertIn(-120, res_down.ticks_crossed)
        self.assertEqual(pool.active_liquidity, bg)

        # Push price strictly above +120
        sw_up = SwapEvent(
            "sw-up",
            1010,
            11,
            False,
            10**23,
            sqrt_price_limit_x96=tick_to_sqrt_price_x96(240),
            finality=ChainFinality.FINALIZED,
        )
        res_up = pool.apply_swap(sw_up)
        self.assertEqual(res_up.ticks_crossed, (-120, 120))
        self.assertEqual(pool.active_liquidity, bg)

        # Return to tick 0 -> active liquidity restored exactly
        sw_mid = SwapEvent(
            "sw-mid",
            1020,
            12,
            True,
            10**23,
            sqrt_price_limit_x96=tick_to_sqrt_price_x96(0),
            finality=ChainFinality.FINALIZED,
        )
        res_mid = pool.apply_swap(sw_mid)
        self.assertIn(120, res_mid.ticks_crossed)
        self.assertEqual(pool.active_liquidity, bg + pos_liq)


if __name__ == "__main__":
    unittest.main()
