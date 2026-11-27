"""Integration scenario tests: temporary spike vs sustained deviation, alert evidence, SQLite replay (M3)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from stablecoin_depeg_risk.adapters.fixtures import load_json_fixture
from stablecoin_depeg_risk.adapters.storage import RiskStorage
from stablecoin_depeg_risk.config import load_alert_rules, load_engine_config
from stablecoin_depeg_risk.service import RiskEngineService

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestIntegrationScenarios(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_engine_config(PROJECT_ROOT / "config" / "default_config.json")
        self.rules = load_alert_rules(PROJECT_ROOT / "config" / "alert_rules.json")
        self.spike_fixture = load_json_fixture(
            PROJECT_ROOT / "data" / "fixtures" / "spike_vs_sustained.json"
        )

    def test_temporary_price_spike_suppressed_while_sustained_deviation_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            storage = RiskStorage(Path(tmpdir) / "test.sqlite")
            service = RiskEngineService(self.config, self.rules, storage=storage)

            run_id, snapshots, alerts, suppressed = service.evaluate_timeline(
                self.spike_fixture, stablecoin="USDC", persist=True
            )

            self.assertEqual(len(snapshots), 6)
            alerts_by_window = {}
            for alert in alerts:
                alerts_by_window.setdefault(alert.window_id, []).append(alert)

            # w01_normal: no alerts
            self.assertNotIn("w01_normal", alerts_by_window)
            # w02_temporary_spike: ~80 bps 1-window spike MUST be suppressed (no false alert!)
            self.assertNotIn("w02_temporary_spike", alerts_by_window)
            self.assertTrue(
                any(s.window_id == "w02_temporary_spike" for s in suppressed),
                "Expected temporary spike suppression audit record.",
            )
            # w03_recovery: back to peg, resets streak
            self.assertNotIn("w03_recovery", alerts_by_window)
            # w04_sustained_onset: 1st tick of sustained deviation (building streak)
            self.assertNotIn("w04_sustained_onset", alerts_by_window)

            # w05_sustained_confirmed & w06_sustained_deepening: sustained alerts fire
            self.assertIn("w05_sustained_confirmed", alerts_by_window)
            self.assertIn("w06_sustained_deepening", alerts_by_window)

            w5_rules = {a.rule_id for a in alerts_by_window["w05_sustained_confirmed"]}
            self.assertIn("PEG_DEVIATION_WARNING", w5_rules)
            self.assertIn("POOL_IMBALANCE_STRESS", w5_rules)
            self.assertIn("DEPTH_DRAWDOWN_SEVERE", w5_rules)

            w6_rules = {a.rule_id for a in alerts_by_window["w06_sustained_deepening"]}
            self.assertIn("PEG_DEVIATION_CRITICAL", w6_rules)

            # Every emitted alert MUST include source_timestamp and rich evidence
            for alert in alerts:
                self.assertTrue(alert.alert_id.startswith("alt_"))
                self.assertTrue(alert.source_timestamp.endswith("Z"))
                self.assertIn("snapshot_id", alert.evidence)
                self.assertIn("fresh_observations", alert.evidence)
                self.assertGreaterEqual(len(alert.evidence["fresh_observations"]), 2)
                self.assertIsNotNone(alert.evidence["attestation_ref"])

            # Verify SQLite replay reproduces exact same run_id, snapshots, and alerts
            replay = service.replay_run(run_id)
            self.assertTrue(replay["exact_match"])
            self.assertEqual(replay["snapshots_checked"], 6)
            self.assertEqual(replay["alerts_checked"], len(alerts))

    def test_rerun_determinism_produces_identical_ids(self) -> None:
        svc1 = RiskEngineService(self.config, self.rules, storage=None)
        svc2 = RiskEngineService(self.config, self.rules, storage=None)

        run1, snaps1, alerts1, _ = svc1.evaluate_timeline(self.spike_fixture, persist=False)
        run2, snaps2, alerts2, _ = svc2.evaluate_timeline(self.spike_fixture, persist=False)

        self.assertEqual(run1, run2)
        self.assertEqual([s.to_dict() for s in snaps1], [s.to_dict() for s in snaps2])
        self.assertEqual([a.to_dict() for a in alerts1], [a.to_dict() for a in alerts2])


if __name__ == "__main__":
    unittest.main()
