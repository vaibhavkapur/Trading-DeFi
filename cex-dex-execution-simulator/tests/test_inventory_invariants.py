"""M4 boundary tests: strict non-negative available inventory invariants under all failure paths."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from cex_dex_sim.adapters.file_adapter import run_fixture_file
from cex_dex_sim.domain.inventory import InventoryLedger
from cex_dex_sim.domain.models import ReconciliationStatus
from cex_dex_sim.errors import InsufficientInventoryError

DEFAULT_CONFIG = PROJECT_ROOT / "config" / "default.json"
FIXTURES_DIR = PROJECT_ROOT / "data" / "fixtures"


class TestInventoryInvariants(unittest.TestCase):
    def test_negative_initial_inventory_rejected_immediately(self) -> None:
        with self.assertRaises(InsufficientInventoryError) as ctx:
            run_fixture_file(FIXTURES_DIR / "invalid" / "negative_inventory.json", DEFAULT_CONFIG)
        self.assertEqual(ctx.exception.code, "INSUFFICIENT_INVENTORY")

    def test_ledger_blocks_over_reserve_and_over_debit(self) -> None:
        ledger = InventoryLedger({"cex_a": {"USDC": 1_000_000}})
        ledger.reserve("cex_a", "USDC", 600_000)
        self.assertEqual(ledger.available("cex_a", "USDC"), 400_000)

        with self.assertRaises(InsufficientInventoryError):
            ledger.reserve("cex_a", "USDC", 400_001)
        # Available balance must remain untouched after rejected transition
        self.assertEqual(ledger.available("cex_a", "USDC"), 400_000)

        with self.assertRaises(InsufficientInventoryError):
            ledger.debit_available("cex_a", "USDC", 500_000)
        self.assertEqual(ledger.available("cex_a", "USDC"), 400_000)

        ledger.assert_invariants()

    def test_sequential_intents_exhausting_available_inventory_never_go_negative(self) -> None:
        result = run_fixture_file(
            FIXTURES_DIR / "boundary" / "zero_available_inventory.json",
            DEFAULT_CONFIG,
        )
        by_id = {r.intent_id: r for r in result.reconciliations}

        self.assertEqual(by_id["intent-first-ok"].status, ReconciliationStatus.RECONCILED)
        self.assertEqual(by_id["intent-second-insufficient"].status, ReconciliationStatus.REJECTED_BOTH_LEGS)
        self.assertEqual(by_id["intent-second-insufficient"].cex_leg.reject_reason, "INSUFFICIENT_INVENTORY")
        self.assertEqual(by_id["intent-second-insufficient"].dex_leg.reject_reason, "INSUFFICIENT_INVENTORY")
        self.assertEqual(result.counters["inventory_rejections"], 1)

        # Verify every single venue/asset bucket is strictly non-negative
        for venue, assets in result.inventory_final.items():
            for asset, bucket in assets.items():
                self.assertGreaterEqual(bucket["available"], 0, f"Negative available for {venue}/{asset}")
                self.assertGreaterEqual(bucket["reserved"], 0, f"Negative reserved for {venue}/{asset}")
                self.assertGreaterEqual(bucket["pending_in"], 0, f"Negative pending_in for {venue}/{asset}")
                self.assertGreaterEqual(bucket["pending_out"], 0, f"Negative pending_out for {venue}/{asset}")

    def test_liquidity_exhaustion_boundary_never_overfills_or_negates_inventory(self) -> None:
        result = run_fixture_file(
            FIXTURES_DIR / "boundary" / "exact_liquidity_exhaustion.json",
            DEFAULT_CONFIG,
        )
        rec = result.reconciliations[0]
        # Only 1.5 ETH existed on CEX asks; IOC must cap strictly at 1.5 ETH
        self.assertEqual(rec.cex_leg.filled_base_atomic, 1_500_000_000_000_000_000)
        for venue, assets in result.inventory_final.items():
            for asset, bucket in assets.items():
                self.assertGreaterEqual(bucket["available"], 0, f"Negative available for {venue}/{asset}")


if __name__ == "__main__":
    unittest.main()
