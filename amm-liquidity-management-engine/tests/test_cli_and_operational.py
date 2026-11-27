"""Operational review tests: CLI commands, missing configs, invalid inputs, and replay verification."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestCLIAndOperational(unittest.TestCase):
    def _run_cli(self, args: list) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT / "src")
        return subprocess.run(
            [sys.executable, "-m", "amm_engine.cli", *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(PROJECT_ROOT),
        )

    def test_validate_valid_and_missing_fixture(self) -> None:
        ok = self._run_cli(["validate", "--fixture", "data/fixtures/reference_hand_calculated.json"])
        self.assertEqual(ok.returncode, 0, ok.stderr)
        payload = json.loads(ok.stdout)
        self.assertEqual(payload["status"], "valid")

        missing = self._run_cli(["validate", "--fixture", "data/fixtures/does_not_exist.json"])
        self.assertEqual(missing.returncode, 2)
        err = json.loads(missing.stderr)
        self.assertEqual(err["error_code"], "MISSING_FIXTURE_FILE")

    def test_compare_missing_config_fails_loudly(self) -> None:
        res = self._run_cli(["compare", "--config", "config/missing_config.json"])
        self.assertEqual(res.returncode, 2)
        err = json.loads(res.stderr)
        self.assertEqual(err["error_code"], "MISSING_CONFIG_FILE")

    def test_compare_and_verify_replay_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "comparison.json"
            cmp_res = self._run_cli(
                ["compare", "--config", "config/default_simulation.json", "--output", str(out_path)]
            )
            self.assertEqual(cmp_res.returncode, 0, cmp_res.stderr)
            self.assertIn("passive_narrow_1200", cmp_res.stdout)
            self.assertTrue(out_path.exists())
            report = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(len(report["results"]), 4)

        rep_res = self._run_cli(["verify-replay", "--config", "config/default_simulation.json"])
        self.assertEqual(rep_res.returncode, 0, rep_res.stderr)
        rep_json = json.loads(rep_res.stdout)
        self.assertEqual(rep_json["status"], "deterministic_match")


if __name__ == "__main__":
    unittest.main()
