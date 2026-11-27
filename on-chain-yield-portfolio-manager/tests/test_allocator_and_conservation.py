"""Integration and regression tests for constrained allocation, rounding conservation, and infeasibility."""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from yield_pm.adapters import SyntheticFixtureAdapter, load_run_config  # noqa: E402
from yield_pm.allocator import compute_allocation  # noqa: E402
from yield_pm.errors import InfeasibleAllocationError  # noqa: E402
from yield_pm.models import AllocationConstraints, PortfolioBalance, PortfolioPosition  # noqa: E402


class TestAllocatorAndConservation(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_run_config(ROOT / "config" / "default.json")
        self.adapter = SyntheticFixtureAdapter(ROOT / "data" / "fixtures" / "synthetic_lending_markets.json")
        self.portfolio = self.adapter.load_portfolio()
        self.markets = self.adapter.load_snapshots()

    def test_multi_market_allocation_satisfies_every_constraint(self) -> None:
        plan = compute_allocation(
            portfolio=self.portfolio,
            markets=self.markets,
            constraints=self.config.constraints,
            horizon_days=self.config.horizon_days,
            compounding_periods_per_year=self.config.compounding_periods_per_year,
        )
        c = self.config.constraints
        self.assertEqual(plan.conservation_delta_units, 0)
        self.assertEqual(plan.deployed_units + plan.target_idle_units, plan.total_portfolio_units)

        # Idle reserve bounds
        self.assertGreaterEqual(plan.idle_weight_bps, c.min_idle_reserve_bps)
        self.assertLessEqual(plan.idle_weight_bps, c.max_idle_reserve_bps)

        # Protocol concentration caps (aave-v3 has two markets: core + prime)
        for proto, weight in plan.protocol_weights_bps.items():
            self.assertLessEqual(weight, c.max_protocol_weight_bps, f"Protocol {proto} violated cap")

        # Market caps, pool share caps, and exclusion of paused / high-risk euler market
        by_id = {e.market_id: e for e in plan.entries}
        self.assertEqual(by_id["euler-frontier-usdc"].target_units, 0)
        self.assertFalse(by_id["euler-frontier-usdc"].eligible)
        self.assertEqual(by_id["euler-frontier-usdc"].exclusion_reason, "MARKET_PAUSED")

        for entry in plan.entries:
            self.assertLessEqual(entry.weight_bps, c.max_market_weight_bps)
            if entry.target_units > 0:
                self.assertLessEqual(entry.pool_share_bps, c.max_pool_share_bps)

        # Net yield must be strictly less than gross yield (fees + gas + idle capital drag)
        self.assertGreater(plan.total_gross_yield_units, plan.total_net_yield_units)
        self.assertGreater(plan.total_protocol_fee_units, 0)
        self.assertGreater(plan.total_gas_cost_units, 0)
        self.assertLess(plan.portfolio_net_apy_bps, plan.portfolio_gross_apy_bps)

    def test_rounding_and_portfolio_conservation_across_odd_and_prime_balances(self) -> None:
        odd_totals = [
            100_000_000_007,  # prime remainder
            333_333_333_333,  # repeating thirds
            999_999_999_999,  # 1 unit below 1M USDC
            77_777_777_771,   # prime
            1_234_567_891_234,
        ]
        constraints = dataclasses.replace(
            self.config.constraints,
            min_idle_reserve_bps=1337,
            max_idle_reserve_bps=5555,
            max_market_weight_bps=3333,
            max_protocol_weight_bps=4444,
            min_allocation_units=1_000_000,
        )
        for total in odd_totals:
            p = PortfolioBalance(
                portfolio_id=f"odd-{total}",
                base_asset=self.portfolio.base_asset,
                idle_units=total,
                positions=(),
                as_of_utc=self.portfolio.as_of_utc,
            )
            plan = compute_allocation(
                portfolio=p,
                markets=self.markets,
                constraints=constraints,
                horizon_days=30,
                compounding_periods_per_year=365,
            )
            summed_targets = sum(e.target_units for e in plan.entries)
            self.assertEqual(summed_targets, plan.deployed_units)
            self.assertEqual(summed_targets + plan.target_idle_units, total)
            self.assertEqual(plan.conservation_delta_units, 0)
            # Idle reserve must never fall below ceil(total * 1337 / 10000)
            min_idle = (total * 1337 + 9999) // 10_000
            self.assertGreaterEqual(plan.target_idle_units, min_idle)

    def test_infeasible_allocation_inverted_idle_bounds(self) -> None:
        bad_constraints = AllocationConstraints(
            min_idle_reserve_bps=6000,
            max_idle_reserve_bps=4000,
        )
        with self.assertRaises(InfeasibleAllocationError) as ctx:
            compute_allocation(
                portfolio=self.portfolio,
                markets=self.markets,
                constraints=bad_constraints,
            )
        self.assertEqual(ctx.exception.code, "ERR_INFEASIBLE_BOUNDS")

    def test_infeasible_allocation_caps_too_tight_for_deployment(self) -> None:
        # Requires deploying at least 80% (max_idle=20%), but caps each protocol at 10% across only 4 active protocols (max 40%)
        tight_constraints = AllocationConstraints(
            max_protocol_weight_bps=1000,
            max_market_weight_bps=1000,
            min_idle_reserve_bps=500,
            max_idle_reserve_bps=2000,
            max_pool_share_bps=1000,
            max_utilization_bps=9000,
            max_risk_tier=3,
        )
        with self.assertRaises(InfeasibleAllocationError) as ctx:
            compute_allocation(
                portfolio=self.portfolio,
                markets=self.markets,
                constraints=tight_constraints,
            )
        self.assertEqual(ctx.exception.code, "ERR_INFEASIBLE_CAPACITY")
        self.assertIn("min_deployable_units", ctx.exception.details)

    def test_infeasible_allocation_all_markets_paused(self) -> None:
        all_paused = [
            dataclasses.replace(m, withdrawal=dataclasses.replace(m.withdrawal, paused=True))
            for m in self.markets
        ]
        # Fresh idle portfolio required to deploy at least 50%
        idle_portfolio = dataclasses.replace(self.portfolio, idle_units=1_000_000_000_000, positions=())
        with self.assertRaises(InfeasibleAllocationError) as ctx:
            compute_allocation(
                portfolio=idle_portfolio,
                markets=all_paused,
                constraints=self.config.constraints,
            )
        self.assertEqual(ctx.exception.code, "ERR_INFEASIBLE_CAPACITY")

    def test_infeasible_allocation_pinned_position_exceeds_deployable_cap(self) -> None:
        # 95% of portfolio is stuck inside paused euler-frontier-usdc, while min_idle_reserve requires 10% idle
        trapped_portfolio = PortfolioBalance(
            portfolio_id="trapped",
            base_asset=self.portfolio.base_asset,
            idle_units=50_000_000_000,
            positions=(PortfolioPosition(market_id="euler-frontier-usdc", principal_units=950_000_000_000),),
            as_of_utc=self.portfolio.as_of_utc,
        )
        with self.assertRaises(InfeasibleAllocationError) as ctx:
            compute_allocation(
                portfolio=trapped_portfolio,
                markets=self.markets,
                constraints=self.config.constraints,
            )
        self.assertEqual(ctx.exception.code, "ERR_INFEASIBLE_PINNED_POSITIONS")


if __name__ == "__main__":
    unittest.main()
