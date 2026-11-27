"""Integration tests for stress withdrawals, approval-bound proposals, reproducibility, and CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from yield_pm.adapters import (  # noqa: E402
    SyntheticFixtureAdapter,
    load_run_config,
    load_scenarios_fixture,
)
from yield_pm.engine import YieldPortfolioEngine  # noqa: E402


class TestStressProposalsAndCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_run_config(ROOT / "config" / "default.json")
        self.adapter = SyntheticFixtureAdapter(ROOT / "data" / "fixtures" / "synthetic_lending_markets.json")
        self.portfolio = self.adapter.load_portfolio()
        self.markets = self.adapter.load_snapshots()
        self.scenarios = load_scenarios_fixture(ROOT / "data" / "fixtures" / "stress_scenarios.json")

    def test_stress_withdrawals_expose_unredeemable_balances_and_reason_codes(self) -> None:
        engine = YieldPortfolioEngine(self.config)
        res = engine.run(
            portfolio=self.portfolio,
            markets=self.markets,
            scenarios=self.scenarios,
            stress_target_portfolio=True,
        )
        by_id = {sr.scenario_id: sr for sr in res.stress_reports}

        # Paused withdrawal + liquidity run must show unredeemable balances on paused Morpho vault
        paused_run = by_id["paused-withdrawal-liquidity-run"]
        self.assertGreater(paused_run.total_unredeemable_units, 0)
        self.assertIn("morpho-steakhouse-usdc", paused_run.diagnostics["paused_markets_hit"])
        morpho_entry = {e.market_id: e for e in paused_run.market_results}["morpho-steakhouse-usdc"]
        self.assertEqual(morpho_entry.unredeemable_units, morpho_entry.post_loss_position_units)
        self.assertIn("PAUSED", morpho_entry.reason_codes)

        # Missing oracle scenario must freeze Compound v3 if allocated, or show liquidity crunch on Aave
        oracle_freeze = by_id["missing-oracle-freeze"]
        self.assertGreater(oracle_freeze.total_unredeemable_units, 0)

        # Severe tail event must reflect principal loss, pause, and redemption shortfall
        severe = by_id["severe-protocol-tail-event"]
        self.assertGreater(severe.total_unredeemable_units, 0)
        self.assertGreater(severe.total_principal_loss_units, 0)
        self.assertGreater(severe.redemption_shortfall_units, 0)
        self.assertLess(severe.liquidity_coverage_bps, 10_000)

    def test_paper_proposal_is_approval_bound_and_ordered_withdraw_before_deposit(self) -> None:
        engine = YieldPortfolioEngine(self.config)
        res = engine.run(
            portfolio=self.portfolio,
            markets=self.markets,
            scenarios=self.scenarios,
        )
        prop = res.proposal
        self.assertEqual(prop.status, "PENDING_APPROVAL")
        self.assertEqual(prop.execution_mode, "PAPER_ONLY")
        self.assertTrue(prop.live_execution_disabled)
        self.assertTrue(prop.approval_required)
        self.assertEqual(prop.approver_signoffs_required, self.config.approver_signoffs_required)
        self.assertTrue(prop.proposal_id.startswith("prop-"))
        self.assertTrue(all(chk["passed"] for chk in prop.policy_checks))
        self.assertGreater(len(prop.warnings), 0)

        # Verify WITHDRAW actions precede DEPOSIT actions, which precede HOLD actions
        rank_map = {"WITHDRAW": 0, "DEPOSIT": 1, "HOLD": 2}
        ranks = [rank_map[a.action_type] for a in prop.actions]
        self.assertEqual(ranks, sorted(ranks))

    def test_reproducibility_identical_logical_output_across_reruns(self) -> None:
        engine = YieldPortfolioEngine(self.config)
        run1 = engine.run(portfolio=self.portfolio, markets=self.markets, scenarios=self.scenarios)
        run2 = engine.run(portfolio=self.portfolio, markets=self.markets, scenarios=self.scenarios)

        self.assertEqual(run1.run_id, run2.run_id)
        self.assertEqual(run1.proposal.proposal_id, run2.proposal.proposal_id)
        self.assertEqual(run1.proposal.input_digest, run2.proposal.input_digest)
        self.assertEqual(run1.proposal.config_digest, run2.proposal.config_digest)
        self.assertEqual(
            json.dumps(run1.to_dict(), sort_keys=True),
            json.dumps(run2.to_dict(), sort_keys=True),
        )

    def test_cli_demo_validate_and_error_exit_codes(self) -> None:
        env_cmd = [sys.executable, "-m", "yield_pm"]
        env = {"PYTHONPATH": str(SRC)}

        with tempfile.TemporaryDirectory() as tmp:
            proc_demo = subprocess.run(
                [*env_cmd, "demo", "--reports-dir", tmp],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc_demo.returncode, 0, proc_demo.stderr)
            demo_out = json.loads(proc_demo.stdout)
            self.assertTrue(demo_out["reference_baseline_passed"])
            self.assertEqual(demo_out["conservation_delta_units"], 0)
            self.assertEqual(demo_out["execution_mode"], "PAPER_ONLY")
            self.assertTrue((Path(tmp) / "paper_proposal_latest.json").exists())

        # Missing config must fail loudly with non-zero exit code 2 (no silent success)
        proc_bad = subprocess.run(
            [
                *env_cmd,
                "validate",
                "--fixture",
                str(ROOT / "data" / "fixtures" / "reference_hand_calc.json"),
                "--config",
                str(ROOT / "config" / "missing.json"),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc_bad.returncode, 2)
        err_payload = json.loads(proc_bad.stderr)
        self.assertEqual(err_payload["status"], "ERROR")
        self.assertEqual(err_payload["error"]["code"], "ERR_MISSING_CONFIG")


if __name__ == "__main__":
    unittest.main()
