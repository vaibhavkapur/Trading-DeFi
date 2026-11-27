"""Deterministic unit tests for net yield, compounding, rate shock, paused withdrawal, and missing oracle."""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from yield_pm.adapters import SyntheticFixtureAdapter  # noqa: E402
from yield_pm.allocator import compute_allocation  # noqa: E402
from yield_pm.engine import compare_against_reference_oracle  # noqa: E402
from yield_pm.errors import OracleUnavailableError, WithdrawalRestrictedError  # noqa: E402
from yield_pm.yield_model import (  # noqa: E402
    compute_max_withdrawable_units,
    compute_shocked_apr_bps,
    evaluate_market_yield,
)


class TestYieldDomain(unittest.TestCase):
    def setUp(self) -> None:
        self.ref_adapter = SyntheticFixtureAdapter(ROOT / "data" / "fixtures" / "reference_hand_calc.json")
        self.ref_meta = self.ref_adapter.load_metadata()
        self.ref_portfolio = self.ref_adapter.load_portfolio()
        self.ref_markets = self.ref_adapter.load_snapshots()
        self.ref_constraints = self.ref_adapter.load_embedded_constraints()
        assert self.ref_constraints is not None

    def test_hand_calculated_reference_oracle_exact_match(self) -> None:
        plan = compute_allocation(
            portfolio=self.ref_portfolio,
            markets=self.ref_markets,
            constraints=self.ref_constraints,
            horizon_days=int(self.ref_meta["horizon_days"]),
            compounding_periods_per_year=int(self.ref_meta["compounding_periods_per_year"]),
            strict_oracle=True,
        )
        comparison = compare_against_reference_oracle(
            plan,
            self.ref_meta["expected_oracle"],
            unit_tolerance=0,
            bps_tolerance=0,
        )
        self.assertTrue(comparison["passed"], f"Discrepancies: {comparison['discrepancies']}")
        self.assertEqual(plan.conservation_delta_units, 0)
        self.assertEqual(plan.target_idle_units, 20_000_000_000)
        self.assertEqual(plan.total_net_yield_units, 3_825_000_000)
        self.assertEqual(plan.portfolio_net_apy_bps, 382)

    def test_compounding_increases_yield_and_optimizes_manual_compound_gas(self) -> None:
        market = self.ref_markets[0]
        # Auto-compounding (compound_gas = 0): daily compounding > simple annual
        simple = evaluate_market_yield(
            market,
            principal_units=100_000_000_000,
            horizon_days=365,
            compounding_periods_per_year=1,
        )
        daily = evaluate_market_yield(
            market,
            principal_units=100_000_000_000,
            horizon_days=365,
            compounding_periods_per_year=365,
        )
        self.assertGreater(daily.gross_yield_units, simple.gross_yield_units)
        self.assertGreater(daily.net_yield_units, simple.net_yield_units)

        # High manual compound gas on a small position: optimizer skips unprofitable daily compounding
        expensive_compound_market = dataclasses.replace(market, compound_gas_units_quote=15_000_000)
        opt_yield = evaluate_market_yield(
            expensive_compound_market,
            principal_units=10_000_000_000,  # 10k USDC
            horizon_days=30,
            compounding_periods_per_year=365,
            optimize_compounding=True,
        )
        forced_yield = evaluate_market_yield(
            expensive_compound_market,
            principal_units=10_000_000_000,
            horizon_days=30,
            compounding_periods_per_year=365,
            optimize_compounding=False,
        )
        self.assertGreater(opt_yield.net_yield_units, forced_yield.net_yield_units)
        self.assertEqual(opt_yield.compound_gas_units, 0)

    def test_rate_shock_downside_and_kink_spike(self) -> None:
        market = self.ref_markets[0]  # 600 bps, util 7000, kink 8000, slope2 6000
        # Severe negative rate shock floors at 0 bps
        shocked_down, util_down = compute_shocked_apr_bps(market, rate_shock_bps=-900, utilization_shock_bps=0)
        self.assertEqual(shocked_down, 0)
        self.assertEqual(util_down, 7000)

        # Utilization shock crossing the 80% kink sharply increases supply APR
        shocked_kink, util_kink = compute_shocked_apr_bps(market, rate_shock_bps=0, utilization_shock_bps=2000)
        self.assertEqual(util_kink, 9000)
        self.assertGreater(shocked_kink, market.supply_apr_bps + 1000)

        # Verify yield breakdown reflects downside rate shock accurately
        yb_base = evaluate_market_yield(market, principal_units=50_000_000_000, horizon_days=30)
        yb_shocked = evaluate_market_yield(
            market, principal_units=50_000_000_000, horizon_days=30, rate_shock_bps=-300
        )
        self.assertLess(yb_shocked.net_yield_units, yb_base.net_yield_units)
        self.assertEqual(yb_shocked.effective_supply_apr_bps, 300)

    def test_paused_withdrawal_blocks_redemption_and_raises_when_strict(self) -> None:
        market = self.ref_markets[0]
        paused_market = dataclasses.replace(
            market,
            withdrawal=dataclasses.replace(market.withdrawal, paused=True),
        )
        max_w, reasons = compute_max_withdrawable_units(
            paused_market,
            position_units=50_000_000_000,
            as_of_utc=self.ref_portfolio.as_of_utc,
            raise_on_restriction=False,
        )
        self.assertEqual(max_w, 0)
        self.assertIn("PAUSED", reasons)

        with self.assertRaises(WithdrawalRestrictedError) as ctx:
            compute_max_withdrawable_units(
                paused_market,
                position_units=50_000_000_000,
                as_of_utc=self.ref_portfolio.as_of_utc,
                raise_on_restriction=True,
            )
        self.assertEqual(ctx.exception.code, "ERR_WITHDRAWAL_PAUSED")

    def test_missing_oracle_blocks_withdrawal_and_raises_when_strict(self) -> None:
        market = self.ref_markets[0]
        missing_oracle_market = dataclasses.replace(market, oracle=None)

        max_w, reasons = compute_max_withdrawable_units(
            missing_oracle_market,
            position_units=50_000_000_000,
            as_of_utc=self.ref_portfolio.as_of_utc,
            raise_on_restriction=False,
        )
        self.assertEqual(max_w, 0)
        self.assertIn("ORACLE_MISSING", reasons)

        with self.assertRaises(OracleUnavailableError) as ctx:
            compute_max_withdrawable_units(
                missing_oracle_market,
                position_units=50_000_000_000,
                as_of_utc=self.ref_portfolio.as_of_utc,
                raise_on_restriction=True,
            )
        self.assertEqual(ctx.exception.code, "ERR_ORACLE_MISSING")

    def test_epoch_tx_cooldown_and_liquidity_caps(self) -> None:
        market = self.ref_markets[0]
        capped_market = dataclasses.replace(
            market,
            withdrawal=dataclasses.replace(
                market.withdrawal,
                available_liquidity_units=40_000_000_000,
                max_withdrawal_per_epoch_units=25_000_000_000,
                max_withdrawal_per_tx_units=10_000_000_000,
            ),
        )
        max_w, reasons = compute_max_withdrawable_units(
            capped_market,
            position_units=50_000_000_000,
            as_of_utc=self.ref_portfolio.as_of_utc,
        )
        self.assertEqual(max_w, 10_000_000_000)
        self.assertEqual(set(reasons), {"LIQUIDITY_EXHAUSTED", "EPOCH_CAP", "TX_CAP"})

        cooldown_market = dataclasses.replace(
            market,
            withdrawal=dataclasses.replace(market.withdrawal, cooldown_sec=3600),
        )
        max_cd, reasons_cd = compute_max_withdrawable_units(
            cooldown_market,
            position_units=50_000_000_000,
            as_of_utc=self.ref_portfolio.as_of_utc,
        )
        self.assertEqual(max_cd, 0)
        self.assertIn("COOLDOWN", reasons_cd)


if __name__ == "__main__":
    unittest.main()
