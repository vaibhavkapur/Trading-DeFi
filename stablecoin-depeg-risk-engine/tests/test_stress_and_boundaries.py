"""Synthetic redemption stress, contagion spillover, boundary failure, and seed reproducibility tests (M3/M4)."""

from __future__ import annotations

import unittest
from pathlib import Path

from stablecoin_depeg_risk.adapters.fixtures import load_json_fixture, parse_stress_fixture
from stablecoin_depeg_risk.domain.stress import run_redemption_stress
from stablecoin_depeg_risk.models import (
    ContractValidationError,
    RedemptionProfile,
    RedemptionStressRequest,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestStressAndBoundaries(unittest.TestCase):
    def setUp(self) -> None:
        fixture = load_json_fixture(
            PROJECT_ROOT / "data" / "fixtures" / "synthetic_redemption_stress.json"
        )
        self.profiles, self.contagion, self.requests = parse_stress_fixture(fixture)

    def test_monotonic_redemption_stress_and_contagion(self) -> None:
        results = {
            req.scenario_id: run_redemption_stress(
                req, self.profiles[req.stablecoin], self.contagion
            )
            for req in self.requests
        }
        mod = results["moderate_redemption_15pct"]
        sev = results["severe_redemption_35pct_rail_freeze"]
        ext = results["extreme_boundary_95pct_run"]

        self.assertGreater(sev.deterministic_depeg_bps, mod.deterministic_depeg_bps)
        self.assertGreater(ext.deterministic_depeg_bps, sev.deterministic_depeg_bps)
        self.assertGreaterEqual(ext.deterministic_stressed_price_usd, 0.01)
        self.assertLessEqual(ext.deterministic_depeg_bps, 9900.0)

        # Extreme 95% run with 100% rail freeze must trigger explicit boundary flags
        self.assertIn("RAIL_COMPLETELY_FROZEN", ext.boundary_flags)
        self.assertIn("LIQUID_RESERVES_EXHAUSTED", ext.boundary_flags)
        self.assertIsNotNone(ext.reserve_exhaustion_day)

        # Contagion: DAI (0.42 weight) hit harder than USDT (0.12 weight)
        by_target = {c.target_stablecoin: c for c in sev.contagion_impacts}
        self.assertGreater(by_target["DAI"].projected_depeg_bps, by_target["USDT"].projected_depeg_bps)

    def test_fixed_seed_monte_carlo_reproducibility(self) -> None:
        req = self.requests[1]
        r1 = run_redemption_stress(req, self.profiles[req.stablecoin], self.contagion)
        r2 = run_redemption_stress(req, self.profiles[req.stablecoin], self.contagion)
        self.assertEqual(r1.to_dict(), r2.to_dict())
        self.assertGreaterEqual(r1.mc_p99_depeg_bps, r1.mc_p95_depeg_bps)
        self.assertGreaterEqual(r1.mc_max_depeg_bps, r1.mc_p99_depeg_bps)

    def test_zero_liquid_reserves_boundary_handled_cleanly(self) -> None:
        zero_liq_profile = RedemptionProfile(
            stablecoin="USDC",
            circulating_supply_usd=10_000_000_000.0,
            liquid_reserves_usd=0.0,
            illiquid_reserves_usd=8_000_000_000.0,
            daily_redemption_capacity_usd=0.0,
            secondary_market_depth_usd=100_000_000.0,
            settlement_latency_hours=72.0,
            redemption_fee_bps=25.0,
            fire_sale_haircut_bps=1500.0,
            panic_multiplier=1.5,
        )
        req = RedemptionStressRequest(
            scenario_id="zero_liq_boundary",
            name="Zero Liquid Reserves Boundary",
            stablecoin="USDC",
            redemption_wave_pct=1.0,
            horizon_days=1,
            banking_rail_impairment_pct=1.0,
            secondary_liquidity_shrink_pct=0.99,
            seed=42,
            monte_carlo_trials=50,
        )
        res = run_redemption_stress(req, zero_liq_profile, self.contagion)
        self.assertIn("ZERO_LIQUID_RESERVES", res.boundary_flags)
        self.assertIn("INSOLVENCY_BOUNDARY_BREACHED", res.boundary_flags)
        self.assertEqual(res.reserve_exhaustion_day, 1)
        self.assertLessEqual(res.deterministic_depeg_bps, 9900.0)

    def test_invalid_stress_parameters_raise_contract_errors(self) -> None:
        base = {
            "scenario_id": "bad_stress",
            "name": "Bad Stress",
            "stablecoin": "USDC",
            "redemption_wave_pct": 1.25,  # > 1.0 invalid
            "horizon_days": 5,
            "banking_rail_impairment_pct": 0.2,
            "secondary_liquidity_shrink_pct": 0.2,
            "seed": 1,
        }
        with self.assertRaises(ContractValidationError) as ctx:
            RedemptionStressRequest.from_dict(base)
        self.assertEqual(ctx.exception.error_code, "ERR_OUT_OF_RANGE")

        bad_shrink = dict(base, redemption_wave_pct=0.2, secondary_liquidity_shrink_pct=1.0)
        with self.assertRaises(ContractValidationError) as ctx2:
            RedemptionStressRequest.from_dict(bad_shrink)
        self.assertEqual(ctx2.exception.error_code, "ERR_OUT_OF_RANGE")

        # Mismatched stablecoin between request and profile
        valid_req = RedemptionStressRequest.from_dict(dict(base, redemption_wave_pct=0.2, stablecoin="DAI"))
        with self.assertRaises(ContractValidationError) as ctx3:
            run_redemption_stress(valid_req, self.profiles["USDC"], self.contagion)
        self.assertEqual(ctx3.exception.error_code, "ERR_INCONSISTENT_STATE")


if __name__ == "__main__":
    unittest.main()
