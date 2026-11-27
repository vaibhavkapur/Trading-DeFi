"""M3 integration tests: stale quotes, decimal mismatch, reorg recovery, logs/counters, and comparison analytics."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from cex_dex_sim.adapters.file_adapter import run_fixture_file
from cex_dex_sim.domain.models import FinalityState, LegStatus, ReconciliationStatus
from cex_dex_sim.engine.analytics import compare_simulation_runs
from cex_dex_sim.errors import DecimalMismatchError

DEFAULT_CONFIG = PROJECT_ROOT / "config" / "default.json"
FIXTURES_DIR = PROJECT_ROOT / "data" / "fixtures"


class TestIntegrationScenarios(unittest.TestCase):
    def test_stale_quotes_rejected_then_fresh_quotes_reconcile(self) -> None:
        result = run_fixture_file(FIXTURES_DIR / "valid" / "stale_quotes.json", DEFAULT_CONFIG)
        by_id = {r.intent_id: r for r in result.reconciliations}

        stale = by_id["intent-stale-rejected"]
        self.assertEqual(stale.status, ReconciliationStatus.REJECTED_BOTH_LEGS)
        self.assertEqual(stale.cex_leg.status, LegStatus.REJECTED)
        self.assertIn("STALE_QUOTE", stale.cex_leg.reject_reason or "")
        self.assertEqual(stale.dex_leg.status, LegStatus.REJECTED)
        self.assertEqual(result.counters["stale_quote_rejections"], 1)

        fresh = by_id["intent-fresh-reconciled"]
        self.assertEqual(fresh.status, ReconciliationStatus.RECONCILED)
        self.assertEqual(fresh.dex_leg.finality_state, FinalityState.FINALIZED)

        # Structured logs must capture the stale rejection explicitly
        stale_logs = [e for e in result.structured_logs if e["event"] == "intent_rejected_stale_quote"]
        self.assertEqual(len(stale_logs), 1)

    def test_decimal_mismatch_fixture_fails_loudly(self) -> None:
        with self.assertRaises(DecimalMismatchError) as ctx:
            run_fixture_file(FIXTURES_DIR / "invalid" / "decimal_mismatch.json", DEFAULT_CONFIG)
        self.assertEqual(ctx.exception.code, "DECIMAL_MISMATCH")
        self.assertEqual(ctx.exception.details["symbol"], "USDC")

    def test_reorg_recovery_increases_settlement_delay_and_gas_cost(self) -> None:
        baseline = run_fixture_file(FIXTURES_DIR / "valid" / "reference_atomic_arb.json", DEFAULT_CONFIG)
        reorg_rec = run_fixture_file(FIXTURES_DIR / "valid" / "reorg_with_recovery.json", DEFAULT_CONFIG)

        self.assertEqual(reorg_rec.counters["chain_reorgs"], 1)
        self.assertEqual(reorg_rec.reconciliations[0].status, ReconciliationStatus.RECONCILED)
        self.assertGreater(
            reorg_rec.summary["avg_settlement_delay_ms"],
            baseline.summary["avg_settlement_delay_ms"],
        )
        # Recovery occurred after gas spike from 20 gwei -> 60 gwei (3x gas cost: 18 USDC vs 6 USDC)
        self.assertEqual(reorg_rec.summary["total_gas_quote_atomic"], 18_000_000)
        self.assertLess(
            reorg_rec.summary["total_net_quote_pnl_atomic"],
            baseline.summary["total_net_quote_pnl_atomic"],
        )

        # Compare metrics across scenarios
        comp = compare_simulation_runs([baseline, reorg_rec])
        self.assertEqual(comp["scenario_count"], 2)
        self.assertEqual(comp["comparisons"][0]["scenario_id"], "reference_atomic_arb")
        self.assertEqual(comp["comparisons"][1]["scenario_id"], "reorg_with_recovery")


if __name__ == "__main__":
    unittest.main()
