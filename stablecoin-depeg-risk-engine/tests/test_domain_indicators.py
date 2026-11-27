"""Core domain indicator tests: stale source, manipulated source, missing venue, unfinalized chain (M2)."""

from __future__ import annotations

import unittest
from pathlib import Path

from stablecoin_depeg_risk.adapters.fixtures import load_json_fixture, parse_observation_bundle
from stablecoin_depeg_risk.config import load_alert_rules, load_engine_config
from stablecoin_depeg_risk.domain.alerts import AlertEvaluator
from stablecoin_depeg_risk.domain.indicators import compute_risk_indicators
from stablecoin_depeg_risk.domain.normalization import (
    normalize_attestations,
    normalize_pool_observations,
    normalize_price_observations,
)
from stablecoin_depeg_risk.models import RiskRegime, parse_utc_timestamp
from stablecoin_depeg_risk.observability import DiagnosticCounters

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestDomainIndicatorsEdgeCases(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_engine_config(PROJECT_ROOT / "config" / "default_config.json")
        self.rules = load_alert_rules(PROJECT_ROOT / "config" / "alert_rules.json")
        self.edge_fixture = load_json_fixture(PROJECT_ROOT / "data" / "fixtures" / "edge_cases.json")

    def _run_scenario(self, name: str):
        scenario = self.edge_fixture["scenarios"][name]
        counters = DiagnosticCounters()
        eval_ts = parse_utc_timestamp(scenario["evaluation_timestamp"], "evaluation_timestamp")
        prices, pools, atts = parse_observation_bundle(scenario)
        n_prices = normalize_price_observations(prices, eval_ts, self.config, counters)
        n_pools = normalize_pool_observations(pools, eval_ts, self.config, counters)
        n_atts = normalize_attestations(atts, eval_ts, self.config, counters)
        snap = compute_risk_indicators(
            stablecoin="USDC",
            window_id=name,
            evaluation_timestamp=eval_ts,
            normalized_prices=n_prices,
            normalized_pools=n_pools,
            normalized_attestations=n_atts,
            config=self.config,
            counters=counters,
        )
        return snap, counters

    def test_stale_source_never_treated_as_fresh(self) -> None:
        snap, counters = self._run_scenario("stale_source")
        self.assertEqual(counters.stale_prices_rejected, 1)
        self.assertEqual(snap.stale_venues, ["uniswap_v3_usdc_usdt"])
        self.assertEqual(snap.fresh_venue_count, 3)
        # Stale $0.91 print must NOT pull down consensus price (~$0.9993)
        self.assertIsNotNone(snap.consensus_price_usd)
        self.assertGreater(snap.consensus_price_usd, 0.9990)
        self.assertLess(snap.abs_peg_deviation_bps, 10.0)
        self.assertEqual(len(snap.evidence_refs["stale_observations"]), 1)

    def test_all_stale_sources_fail_quorum_never_fallback_to_stale(self) -> None:
        snap, counters = self._run_scenario("all_stale_quorum_failure")
        self.assertEqual(counters.stale_prices_rejected, 2)
        self.assertEqual(counters.quorum_failures, 1)
        self.assertFalse(snap.quorum_met)
        self.assertEqual(snap.fresh_venue_count, 0)
        self.assertIsNone(snap.consensus_price_usd)
        self.assertIsNone(snap.abs_peg_deviation_bps)
        self.assertEqual(snap.risk_regime, RiskRegime.DEGRADED_DATA)

        alerts, _ = AlertEvaluator(self.rules).evaluate(snap, counters)
        rule_ids = [a.rule_id for a in alerts]
        self.assertIn("INSUFFICIENT_FRESH_QUORUM", rule_ids)
        quorum_alert = [a for a in alerts if a.rule_id == "INSUFFICIENT_FRESH_QUORUM"][0]
        # Alert must still carry source timestamp from stale observations & evidence
        self.assertEqual(quorum_alert.source_timestamp, "2026-11-27T12:10:00Z")
        self.assertEqual(len(quorum_alert.evidence["stale_observations"]), 2)

    def test_manipulated_outlier_source_quarantined(self) -> None:
        snap, counters = self._run_scenario("manipulated_outlier_source")
        self.assertEqual(counters.manipulated_outliers_quarantined, 1)
        self.assertEqual(snap.quarantined_venues, ["uniswap_v3_usdc_usdt"])
        self.assertEqual(snap.fresh_venue_count, 3)
        # Spoofed $0.85 print excluded; consensus reflects honest venues (~$0.9995)
        self.assertGreater(snap.consensus_price_usd, 0.9994)
        self.assertLess(snap.abs_peg_deviation_bps, 10.0)
        self.assertLess(snap.venue_spread_bps, 5.0)

    def test_missing_venue_tracked_in_coverage_and_diagnostics(self) -> None:
        snap, counters = self._run_scenario("missing_venue")
        self.assertTrue(snap.quorum_met)
        self.assertEqual(snap.fresh_venue_count, 2)
        self.assertEqual(snap.missing_venues, ["chainlink_oracle", "uniswap_v3_usdc_usdt"])
        self.assertAlmostEqual(snap.venue_coverage_ratio, 0.5, places=6)
        self.assertEqual(counters.missing_venues_detected, 2)
        # Dispersion score reflects 30% weight * 50% coverage penalty = 15.0 + spread component
        self.assertGreaterEqual(snap.dispersion_score, 15.0)

    def test_unfinalized_onchain_observation_rejected_by_policy(self) -> None:
        snap, counters = self._run_scenario("unfinalized_onchain")
        self.assertEqual(counters.unfinalized_rejected, 1)
        self.assertEqual(snap.unfinalized_venues, ["uniswap_v3_usdc_usdt"])
        self.assertEqual(snap.fresh_venue_count, 2)
        self.assertGreater(snap.consensus_price_usd, 0.9990)


if __name__ == "__main__":
    unittest.main()
