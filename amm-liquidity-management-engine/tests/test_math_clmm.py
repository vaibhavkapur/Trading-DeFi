"""Unit tests for exact Q64.96 / Q128.128 concentrated-liquidity AMM math."""

from __future__ import annotations

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from amm_engine.errors import AMMValidationError
from amm_engine.math_clmm import (
    MAX_SQRT_RATIO,
    MAX_TICK,
    MIN_SQRT_RATIO,
    MIN_TICK,
    Q96,
    analytical_amounts_for_liquidity,
    analytical_impermanent_loss_ratio,
    compute_swap_step,
    get_amount0_delta,
    get_amount1_delta,
    get_amounts_for_liquidity,
    get_liquidity_for_amounts,
    price_to_sqrt_price_x96,
    sqrt_price_x96_to_price,
    sqrt_price_x96_to_tick,
    tick_to_sqrt_price_x96,
)


class TestMathCLMM(unittest.TestCase):
    def test_tick_sqrt_price_roundtrip_and_monotonicity(self) -> None:
        self.assertEqual(tick_to_sqrt_price_x96(0), Q96)
        self.assertEqual(sqrt_price_x96_to_tick(Q96), 0)

        sample_ticks = [
            MIN_TICK,
            -500_000,
            -200_000,
            -600,
            -1,
            0,
            1,
            600,
            200_000,
            500_000,
            MAX_TICK,
        ]
        prev_sqrt = 0
        for t in sample_ticks:
            sp = tick_to_sqrt_price_x96(t)
            self.assertGreater(sp, prev_sqrt)
            self.assertEqual(sqrt_price_x96_to_tick(sp), t)
            if t < MAX_TICK:
                sp_next = tick_to_sqrt_price_x96(t + 1)
                self.assertGreater(sp_next, sp)
                # Midpoint between tick t and t+1 must map back to tick t
                mid = (sp + sp_next) // 2
                if mid < sp_next:
                    self.assertEqual(sqrt_price_x96_to_tick(mid), t)
            prev_sqrt = sp

    def test_tick_and_sqrt_bounds_rejected(self) -> None:
        with self.assertRaises(AMMValidationError) as ctx1:
            tick_to_sqrt_price_x96(MIN_TICK - 1)
        self.assertEqual(ctx1.exception.code, "TICK_OUT_OF_BOUNDS")

        with self.assertRaises(AMMValidationError) as ctx2:
            tick_to_sqrt_price_x96(MAX_TICK + 1)
        self.assertEqual(ctx2.exception.code, "TICK_OUT_OF_BOUNDS")

        with self.assertRaises(AMMValidationError) as ctx3:
            sqrt_price_x96_to_tick(MIN_SQRT_RATIO - 1)
        self.assertEqual(ctx3.exception.code, "SQRT_PRICE_OUT_OF_BOUNDS")

        with self.assertRaises(AMMValidationError) as ctx4:
            sqrt_price_x96_to_tick(MAX_SQRT_RATIO)
        self.assertEqual(ctx4.exception.code, "SQRT_PRICE_OUT_OF_BOUNDS")

    def test_price_conversion_across_decimal_pairs(self) -> None:
        cases = [
            (Decimal("1.0"), 18, 18),
            (Decimal("2000.0"), 18, 6),
            (Decimal("60000.0"), 8, 6),
            (Decimal("0.0005"), 6, 18),
            (Decimal("125.5"), 0, 6),
        ]
        for price, dec0, dec1 in cases:
            sp = price_to_sqrt_price_x96(price, dec0, dec1)
            recovered = sqrt_price_x96_to_price(sp, dec0, dec1)
            rel_err = abs(recovered - price) / price
            self.assertLess(rel_err, Decimal("1e-18"), f"Rel error too high for {cases}")

    def test_protocol_favorable_rounding_direction(self) -> None:
        sa = tick_to_sqrt_price_x96(-600)
        sb = tick_to_sqrt_price_x96(600)
        liq = 123_456_789_012_345_678

        a0_down = get_amount0_delta(sa, sb, liq, round_up=False)
        a0_up = get_amount0_delta(sa, sb, liq, round_up=True)
        self.assertGreaterEqual(a0_up, a0_down)
        self.assertLessEqual(a0_up - a0_down, 2)

        a1_down = get_amount1_delta(sa, sb, liq, round_up=False)
        a1_up = get_amount1_delta(sa, sb, liq, round_up=True)
        self.assertGreaterEqual(a1_up, a1_down)
        self.assertLessEqual(a1_up - a1_down, 1)

        # Round-trip liquidity -> amounts(up) -> liquidity -> amounts(down) never creates tokens
        sp = tick_to_sqrt_price_x96(120)
        dep0, dep1 = get_amounts_for_liquidity(sp, sa, sb, liq, round_up=True)
        liq_back = get_liquidity_for_amounts(sp, sa, sb, dep0, dep1)
        out0, out1 = get_amounts_for_liquidity(sp, sa, sb, liq_back, round_up=False)
        self.assertLessEqual(out0, dep0)
        self.assertLessEqual(out1, dep1)

    def test_reconciles_with_analytical_oracle(self) -> None:
        p0 = Decimal("2000")
        p_low = Decimal("1800")
        p_high = Decimal("2200")
        dec0, dec1 = 18, 6

        sp = price_to_sqrt_price_x96(p0, dec0, dec1)
        sa = price_to_sqrt_price_x96(p_low, dec0, dec1)
        sb = price_to_sqrt_price_x96(p_high, dec0, dec1)

        # Human L_h = 1000 => raw L = L_h * 10^((dec0+dec1)/2) = 1000 * 10^12 = 10^15
        liq_raw = 10**15
        liq_human = Decimal("1000")

        raw0, raw1 = get_amounts_for_liquidity(sp, sa, sb, liq_raw, round_up=False)
        ana0, ana1 = analytical_amounts_for_liquidity(p0, p_low, p_high, liq_human)

        eng0 = Decimal(raw0) / (Decimal(10) ** dec0)
        eng1 = Decimal(raw1) / (Decimal(10) ** dec1)

        self.assertLess(abs(eng0 - ana0), Decimal("1e-6"))
        self.assertLess(abs(eng1 - ana1), Decimal("1e-5"))

        # Analytical IL must be <= 0 when price moves away from P0, and == 0 at P0
        self.assertEqual(analytical_impermanent_loss_ratio(p0, p0, p_low, p_high), Decimal(0))
        self.assertLess(analytical_impermanent_loss_ratio(p0, Decimal("2150"), p_low, p_high), Decimal(0))
        self.assertLess(analytical_impermanent_loss_ratio(p0, Decimal("1850"), p_low, p_high), Decimal(0))

    def test_swap_step_exact_fee_and_conservation(self) -> None:
        sp = tick_to_sqrt_price_x96(0)
        target = tick_to_sqrt_price_x96(-600)
        liq = 10**21
        amount_in = 10 * 10**18
        sqrt_next, consumed_in, amount_out, fee_amt = compute_swap_step(sp, target, liq, amount_in, 3000)

        self.assertLess(sqrt_next, sp)
        self.assertGreater(sqrt_next, target)
        self.assertEqual(consumed_in + fee_amt, amount_in)
        self.assertGreater(amount_out, 0)
        # Fee should be ~0.30% of 10e18 = 3e16
        self.assertAlmostEqual(fee_amt / 10**18, 0.03, places=6)


if __name__ == "__main__":
    unittest.main()
