"""M4 operational & reproducibility tests: determinism, fixed-seed stochastic runs, missing config, and CLI."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from cex_dex_sim.adapters.file_adapter import load_config, load_scenario_fixture, run_fixture_file
from cex_dex_sim.adapters.mock_stochastic import run_stochastic_sensitivity
from cex_dex_sim.cli import main as cli_main
from cex_dex_sim.errors import ConfigError

DEFAULT_CONFIG = PROJECT_ROOT / "config" / "default.json"
STOCHASTIC_CONFIG = PROJECT_ROOT / "config" / "stochastic.json"
REF_FIXTURE = PROJECT_ROOT / "data" / "fixtures" / "valid" / "reference_atomic_arb.json"


class TestReproducibilityAndOps(unittest.TestCase):
    def test_deterministic_rerun_produces_identical_logical_hash(self) -> None:
        r1 = run_fixture_file(REF_FIXTURE, DEFAULT_CONFIG).to_dict()
        r2 = run_fixture_file(REF_FIXTURE, DEFAULT_CONFIG).to_dict()
        self.assertEqual(r1["run_id"], r2["run_id"])
        self.assertEqual(r1["logical_output_sha256"], r2["logical_output_sha256"])
        self.assertEqual(r1["reconciliations"], r2["reconciliations"])

    def test_stochastic_sensitivity_reproducible_with_fixed_seed(self) -> None:
        cfg, sha = load_config(STOCHASTIC_CONFIG)
        scenario = load_scenario_fixture(REF_FIXTURE)
        run_a = run_stochastic_sensitivity(scenario, cfg, config_sha256=sha)
        run_b = run_stochastic_sensitivity(scenario, cfg, config_sha256=sha)
        self.assertEqual(run_a, run_b)
        self.assertEqual(run_a["num_trials"], 20)
        self.assertEqual(run_a["seed"], 20260401)

    def test_missing_config_fails_with_clear_error(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            load_config(PROJECT_ROOT / "config" / "does_not_exist.json")
        self.assertEqual(ctx.exception.code, "CONFIG_ERROR")

    def test_cli_run_validate_compare_and_error_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "out.json"
            stdout_buf = io.StringIO()
            with redirect_stdout(stdout_buf):
                rc = cli_main(
                    [
                        "run",
                        "--fixture",
                        str(REF_FIXTURE),
                        "--config",
                        str(DEFAULT_CONFIG),
                        "--output",
                        str(out_path),
                        "--quiet",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(out_path.exists())
            parsed = json.loads(stdout_buf.getvalue())
            self.assertEqual(parsed["reconciled_intents"], 1)

            # Invalid decimal mismatch fixture via CLI must return non-zero and structured error JSON
            stderr_buf = io.StringIO()
            with redirect_stderr(stderr_buf):
                rc_err = cli_main(
                    [
                        "run",
                        "--fixture",
                        str(PROJECT_ROOT / "data" / "fixtures" / "invalid" / "decimal_mismatch.json"),
                        "--config",
                        str(DEFAULT_CONFIG),
                    ]
                )
            self.assertEqual(rc_err, 2)
            err_json = json.loads(stderr_buf.getvalue())
            self.assertEqual(err_json["error"]["error_code"], "DECIMAL_MISMATCH")


if __name__ == "__main__":
    unittest.main()
