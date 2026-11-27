"""Integration tests: zero-fee, no-price-change, policy comparisons, and replay determinism."""

from __future__ import annotations

import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from amm_engine.adapters.json_fixture import JsonFixtureAdapter, parse_cost_model, parse_policy_config
from amm_engine.engine import compare_policies, run_simulation
from amm_engine.math_clmm import tick_to_sqrt_price_x96
from amm_engine.models import ChainFinality, PolicyConfig, PolicyType, PoolConfig, SwapEvent, TickRange, TokenSpec


class TestIntegrationScenarios(unittest.TestCase):
    def test_zero_fee_scenario(self) -> None:
        """Required integration scenario: Zero fee rate with price excursion and return."""
        adapter = JsonFixtureAdapter()
        bundle = adapter.load_scenario(str(PROJECT_ROOT / "data" / "fixtures" / "zero_fee_no_price_change.json"))
        policy = PolicyConfig("zero_fee_passive", PolicyType.PASSIVE, half_width_ticks=1200)

        res = run_simulation(
            bundle.pool_config,
            policy,
            bundle.swaps,
            initial_range=bundle.initial_range,
            initial_amount0=bundle.initial_amount0,
            initial_amount1=bundle.initial_amount1,
            cost_model=bundle.cost_model,
        )

        self.assertEqual(res.metrics.total_fee_income_token1, Decimal(0))
        self.assertEqual(res.diagnostics.zero_fee_swaps, len(bundle.swaps))

        # At intermediate price moves (1850 and 2150), IL must be strictly negative and equal to net P&L vs HODL
        self.assertLess(res.snapshots[1].impermanent_loss_token1, Decimal(0))
        self.assertEqual(res.snapshots[1].pnl_vs_hodl_token1, res.snapshots[1].impermanent_loss_token1)
        self.assertLess(res.snapshots[2].impermanent_loss_token1, Decimal(0))

        # Upon return to initial price 2000, IL and net P&L collapse back to ~0
        self.assertLess(abs(res.metrics.final_impermanent_loss_token1), Decimal("0.01"))
        self.assertLess(abs(res.metrics.net_pnl_token1), Decimal("0.01"))

    def test_no_price_change_zero_swaps_and_roundtrip(self) -> None:
        """Required integration scenario: No price change (static and round-trip)."""
        t0 = TokenSpec("T0", 18)
        t1 = TokenSpec("T1", 18)
        cfg = PoolConfig(
            pool_id="flat-price-pool",
            chain_id=1,
            venue="uniswap_v3_sim",
            token0=t0,
            token1=t1,
            fee_pips=3000,
            tick_spacing=60,
            initial_sqrt_price_x96=tick_to_sqrt_price_x96(0),
            background_liquidity=0,
        )
        policy = PolicyConfig("flat_passive", PolicyType.PASSIVE, half_width_ticks=600)

        # Case A: Zero swaps (strictly no price change, zero activity)
        # Note: Uniswap v3 protocol-favorable rounding (mint rounds up, burn rounds down)
        # produces at most 1 wei per token (<= 2e-18 human units) spread between deposit and burn.
        res_empty = run_simulation(
            cfg,
            policy,
            [],
            initial_range=TickRange(-600, 600),
            initial_liquidity=10**21,
        )
        self.assertEqual(res_empty.metrics.total_fee_income_token1, Decimal(0))
        self.assertLessEqual(res_empty.metrics.final_impermanent_loss_token1, Decimal(0))
        self.assertLessEqual(abs(res_empty.metrics.final_impermanent_loss_token1), Decimal("2e-18"))
        self.assertLessEqual(abs(res_empty.metrics.net_pnl_token1), Decimal("2e-18"))
        self.assertLessEqual(abs(res_empty.metrics.pnl_vs_hodl_token1), Decimal("2e-18"))

        # Case B: Round-trip swaps returning to exact initial sqrt_price_x96 -> 0 net price change, positive fees
        swaps = [
            SwapEvent(
                "rt-1",
                1000,
                10,
                True,
                10**22,
                sqrt_price_limit_x96=tick_to_sqrt_price_x96(-120),
                finality=ChainFinality.FINALIZED,
            ),
            SwapEvent(
                "rt-2",
                1010,
                11,
                False,
                10**22,
                sqrt_price_limit_x96=tick_to_sqrt_price_x96(0),
                finality=ChainFinality.FINALIZED,
            ),
        ]
        res_rt = run_simulation(
            cfg,
            policy,
            swaps,
            initial_range=TickRange(-600, 600),
            initial_liquidity=10**21,
        )
        self.assertEqual(res_rt.snapshots[-1].sqrt_price_x96, cfg.initial_sqrt_price_x96)
        self.assertLess(abs(res_rt.metrics.final_impermanent_loss_token1), Decimal("1e-12"))
        self.assertGreater(res_rt.metrics.total_fee_income_token1, Decimal(0))
        self.assertLess(
            abs(res_rt.metrics.net_pnl_token1 - res_rt.metrics.total_fee_income_token1),
            Decimal("1e-12"),
        )

    def test_policy_comparison_and_replay_determinism(self) -> None:
        cfg_data = json.loads((PROJECT_ROOT / "config" / "default_simulation.json").read_text(encoding="utf-8"))
        fixture_path = PROJECT_ROOT / cfg_data["fixture_path"]
        adapter = JsonFixtureAdapter()
        bundle = adapter.load_scenario(str(fixture_path))

        policies = [parse_policy_config(p) for p in cfg_data["policies"]]
        cost_model = parse_cost_model(cfg_data["cost_model"])

        run_a = compare_policies(
            bundle.pool_config,
            policies,
            bundle.swaps,
            initial_range=bundle.initial_range,
            initial_amount0=bundle.initial_amount0,
            initial_amount1=bundle.initial_amount1,
            cost_model=cost_model,
        )
        run_b = compare_policies(
            bundle.pool_config,
            policies,
            bundle.swaps,
            initial_range=bundle.initial_range,
            initial_amount0=bundle.initial_amount0,
            initial_amount1=bundle.initial_amount1,
            cost_model=cost_model,
        )

        self.assertEqual(len(run_a), 4)
        by_name = {r.policy_config.name: r for r in run_a}
        self.assertEqual(by_name["passive_narrow_1200"].metrics.rebalance_count, 0)
        self.assertEqual(by_name["periodic_every_24_steps"].metrics.rebalance_count, 5)
        self.assertGreater(by_name["threshold_edge_100pct"].metrics.rebalance_count, 0)
        self.assertGreater(by_name["threshold_proactive_80pct"].metrics.rebalance_count, 0)

        # Every rebalance across all active policies must carry modeled gas/swap costs > 0
        for res in run_a:
            for rb in res.rebalances:
                self.assertGreater(rb.gas_cost_token1, Decimal(0))
                self.assertEqual(rb.total_cost_token1, rb.gas_cost_token1 + rb.swap_cost_token1)

        # Bit-exact replay determinism across runs
        for r1, r2 in zip(run_a, run_b):
            self.assertEqual(r1.run_id, r2.run_id)
            self.assertEqual(r1.input_hash, r2.input_hash)
            self.assertEqual(r1.to_dict(include_snapshots=True), r2.to_dict(include_snapshots=True))


if __name__ == "__main__":
    unittest.main()
