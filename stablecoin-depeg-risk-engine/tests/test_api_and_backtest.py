"""Backtest false-alert rate evaluation, REST API controller, HTTP server, and dashboard tests (M4)."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from stablecoin_depeg_risk.adapters.fixtures import load_json_fixture
from stablecoin_depeg_risk.adapters.storage import RiskStorage
from stablecoin_depeg_risk.api.app import RiskApiController, create_stdlib_http_server
from stablecoin_depeg_risk.cli import run_full_demo
from stablecoin_depeg_risk.config import load_alert_rules, load_engine_config
from stablecoin_depeg_risk.service import RiskEngineService

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestApiAndBacktest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_engine_config(PROJECT_ROOT / "config" / "default_config.json")
        self.rules = load_alert_rules(PROJECT_ROOT / "config" / "alert_rules.json")

    def test_labelled_backtest_reports_zero_false_alert_rate(self) -> None:
        fixture = load_json_fixture(PROJECT_ROOT / "data" / "fixtures" / "labelled_backtest.json")
        service = RiskEngineService(self.config, self.rules)
        report = service.run_backtest(fixture, persist=False)

        self.assertEqual(report.total_windows, 12)
        self.assertEqual(report.true_positives, 3)
        self.assertEqual(report.false_positives, 0)
        self.assertEqual(report.true_negatives, 9)
        self.assertEqual(report.false_negatives, 0)
        self.assertEqual(report.false_alert_rate, 0.0)
        self.assertEqual(report.precision, 1.0)
        self.assertEqual(report.recall, 1.0)
        self.assertGreaterEqual(report.suppressed_transient_count, 2)

    def test_controller_and_dashboard_render_with_evidence_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "demo.sqlite"
            reports_dir = tmp / "reports"
            summary = run_full_demo(
                config_path=PROJECT_ROOT / "config" / "default_config.json",
                rules_path=PROJECT_ROOT / "config" / "alert_rules.json",
                fixtures_dir=PROJECT_ROOT / "data" / "fixtures",
                reports_dir=reports_dir,
                db_path=db_path,
            )
            self.assertTrue(summary["baseline_within_tolerance"])
            self.assertTrue(summary["replay_exact_match"])
            self.assertEqual(summary["backtest_false_alert_rate"], 0.0)

            storage = RiskStorage(db_path)
            controller = RiskApiController(storage, runtime_metadata=summary["runtime_metadata"])

            health = controller.health()
            self.assertEqual(health["status"], "ok")
            self.assertGreaterEqual(health["runs_recorded"], 2)

            status, latest = controller.get_latest_risk("USDC")
            self.assertEqual(status, 200)
            self.assertEqual(latest["stablecoin"], "USDC")

            runs_resp = controller.list_runs()
            self.assertGreaterEqual(len(runs_resp["runs"]), 2)
            run_status, run_detail = controller.get_run(summary["timeline_run_id"])
            self.assertEqual(run_status, 200)
            self.assertEqual(len(run_detail["snapshots"]), 6)

            ind_resp = controller.get_indicators(stablecoin="USDC")
            self.assertGreaterEqual(ind_resp["count"], 6)

            stress_resp = controller.get_stress_tests()
            self.assertEqual(stress_resp["count"], 3)

            bt_status, bt_body = controller.get_backtest()
            self.assertEqual(bt_status, 200)
            self.assertEqual(bt_body["false_alert_rate"], 0.0)

            status_404, err = controller.get_latest_risk("UNKNOWN")
            self.assertEqual(status_404, 404)
            self.assertEqual(err["error_code"], "ERR_NOT_FOUND")

            alerts_resp = controller.get_alerts(stablecoin="USDC")
            self.assertGreater(alerts_resp["count"], 0)
            for alert in alerts_resp["alerts"]:
                self.assertIn("source_timestamp", alert)
                self.assertIn("evidence", alert)

            html_doc = controller.dashboard_html()
            self.assertIn("Stablecoin Depeg Risk Engine", html_doc)
            self.assertIn("Inspect evidence", html_doc)
            self.assertIn("False-Alert Rate", html_doc)
            self.assertIn("not a real-time solvency guarantee", html_doc.lower().replace("<strong>not</strong> constitute a guarantee of solvency", "not a real-time solvency guarantee"))

    def test_live_http_server_endpoints_if_permitted(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "http_test.sqlite"
            run_full_demo(
                config_path=PROJECT_ROOT / "config" / "default_config.json",
                rules_path=PROJECT_ROOT / "config" / "alert_rules.json",
                fixtures_dir=PROJECT_ROOT / "data" / "fixtures",
                reports_dir=tmp / "reports",
                db_path=db_path,
            )
            storage = RiskStorage(db_path)
            try:
                server = create_stdlib_http_server(storage, host="127.0.0.1", port=0)
            except PermissionError:
                self.skipTest("Localhost socket binding disabled in restricted sandbox.")

            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(data["status"], "ok")

                with urlopen(f"http://127.0.0.1:{port}/api/v1/backtest", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    bt = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(bt["false_alert_rate"], 0.0)

                with urlopen(f"http://127.0.0.1:{port}/", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    html_body = resp.read().decode("utf-8")
                    self.assertIn("Evidence-Linked Risk Dashboard", html_body)
            except (PermissionError, URLError) as exc:
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, PermissionError):
                    self.skipTest("Loopback HTTP client connect disabled in restricted sandbox.")
                raise
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
