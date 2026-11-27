"""M2 tests: hand-calculated reference oracle, CEX/DEX math invariants, one-leg reject, reorg, delayed confirmation."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from cex_dex_sim.adapters.file_adapter import run_fixture_file
from cex_dex_sim.domain.cex_math import simulate_cex_fill
from cex_dex_sim.domain.dex_math import simulate_dex_swap
from cex_dex_sim.domain.models import (
    CexOrderBookSnapshot,
    DexPoolState,
    FinalityState,
    GasSnapshot,
    LegStatus,
    OrderBookLevel,
    OrderTimeInForce,
    ReconciliationStatus,
    Side,
)
from cex_dex_sim.errors import UnsupportedInputError

DEFAULT_CONFIG = PROJECT_ROOT / "config" / "default.json"
FIXTURES_DIR = PROJECT_ROOT / "data" / "fixtures"


class TestCoreDomain(unittest.TestCase):
    def test_hand_calculated_reference_fixture_exact_match(self) -> None:
        result = run_fixture_file(FIXTURES_DIR / "valid" / "reference_atomic_arb.json", DEFAULT_CONFIG)
        oracle = json.loads((FIXTURES_DIR / "valid" / "expected_reference_atomic_arb.json").read_text(encoding="utf-8"))

        self.assertEqual(len(result.reconciliations), 1)
        rec = result.reconciliations[0]
        exp = oracle["expected_reconciliation"]

        self.assertEqual(rec.intent_id, exp["intent_id"])
        self.assertEqual(rec.status.value, exp["status"])
        self.assertEqual(rec.net_base_residual_atomic, exp["net_base_residual_atomic"])
        self.assertEqual(rec.net_quote_pnl_atomic, exp["net_quote_pnl_atomic"])
        self.assertEqual(rec.net_execution_shortfall_quote_atomic, exp["net_execution_shortfall_quote_atomic"])
        self.assertEqual(rec.total_fee_quote_atomic, exp["total_fee_quote_atomic"])
        self.assertEqual(rec.total_gas_quote_atomic, exp["total_gas_quote_atomic"])
        self.assertEqual(rec.settlement_delay_ms, exp["settlement_delay_ms"])
        self.assertEqual(rec.reference_mid_price_e8, exp["reference_mid_price_e8"])

        # Exact CEX leg oracle match
        for key, val in exp["cex_leg"].items():
            actual = getattr(rec.cex_leg, key)
            actual = actual.value if hasattr(actual, "value") else actual
            self.assertEqual(actual, val, f"CEX leg field mismatch: {key}")

        # Exact DEX leg oracle match
        for key, val in exp["dex_leg"].items():
            actual = getattr(rec.dex_leg, key)
            actual = actual.value if hasattr(actual, "value") else actual
            self.assertEqual(actual, val, f"DEX leg field mismatch: {key}")

        # Exact final available balances match
        for venue, assets in oracle["expected_final_available_balances"].items():
            for asset, expected_avail in assets.items():
                self.assertEqual(result.inventory_final[venue][asset]["available"], expected_avail)
                self.assertEqual(result.inventory_final[venue][asset]["reserved"], 0)
                self.assertEqual(result.inventory_final[venue][asset]["pending_in"], 0)
                self.assertEqual(result.inventory_final[venue][asset]["pending_out"], 0)

    def test_cex_never_fills_beyond_available_liquidity(self) -> None:
        book = CexOrderBookSnapshot(
            event_id="b1",
            venue="cex_binance_mock",
            base_symbol="ETH",
            quote_symbol="USDC",
            base_decimals=18,
            quote_decimals=6,
            venue_timestamp_ms=1000,
            canonical_timestamp_ms=1000,
            bids=(OrderBookLevel(1999_00000000, 10**18),),
            asks=(
                OrderBookLevel(2000_00000000, 10**18),
                OrderBookLevel(2002_00000000, 5 * 10**17),
            ),
        )
        # FOK requesting 2 ETH when only 1.5 ETH exists -> must reject with 0 fill
        fok = simulate_cex_fill(book, Side.BUY, 2 * 10**18, taker_fee_bps=10, time_in_force=OrderTimeInForce.FOK)
        self.assertEqual(fok.status, LegStatus.REJECTED)
        self.assertEqual(fok.filled_base_atomic, 0)
        self.assertEqual(fok.reject_reason, "FOK_INSUFFICIENT_LIQUIDITY")

        # IOC requesting 2 ETH when only 1.5 ETH exists -> caps strictly at 1.5 ETH
        ioc = simulate_cex_fill(book, Side.BUY, 2 * 10**18, taker_fee_bps=10, time_in_force=OrderTimeInForce.IOC)
        self.assertEqual(ioc.status, LegStatus.PARTIAL_FILL)
        self.assertEqual(ioc.filled_base_atomic, 15 * 10**17)
        self.assertEqual(ioc.unfilled_base_atomic, 5 * 10**17)
        self.assertEqual(ioc.levels_consumed, 2)

    def test_dex_never_fills_beyond_pool_reserves_and_enforces_slippage(self) -> None:
        pool = DexPoolState(
            event_id="p1",
            venue="dex_uniswap_v2_mock",
            pool_id="pool_thin",
            chain_id=1,
            block_number=100,
            base_symbol="ETH",
            quote_symbol="USDC",
            base_decimals=18,
            quote_decimals=6,
            reserve_base_atomic=2 * 10**18,
            reserve_quote_atomic=4_000_000_000,
            lp_fee_bps=30,
            venue_timestamp_ms=1000,
            canonical_timestamp_ms=1000,
        )
        gas = GasSnapshot(
            event_id="g1",
            chain_id=1,
            native_symbol="ETH",
            native_decimals=18,
            quote_symbol="USDC",
            quote_decimals=6,
            gas_price_wei=20_000_000_000,
            native_price_quote_e8=2000_00000000,
            venue_timestamp_ms=1000,
            canonical_timestamp_ms=1000,
        )
        # Buying >= reserve_base_atomic must be rejected
        too_large = simulate_dex_swap(pool, gas, Side.BUY, 2 * 10**18, gas_units=150_000)
        self.assertEqual(too_large.status, LegStatus.REJECTED)
        self.assertEqual(too_large.reject_reason, "INSUFFICIENT_POOL_LIQUIDITY")
        self.assertEqual(too_large.executed_base_atomic, 0)

        # Tight slippage cap on large trade rejects cleanly while accounting for gas
        slipped = simulate_dex_swap(pool, gas, Side.SELL, 1 * 10**18, gas_units=150_000, max_slippage_bps=50)
        self.assertEqual(slipped.status, LegStatus.REJECTED)
        self.assertEqual(slipped.reject_reason, "SLIPPAGE_LIMIT_EXCEEDED")
        self.assertGreater(slipped.gas_cost_quote_atomic, 0)

    def test_one_leg_reject_creates_explicit_unresolved_exposure(self) -> None:
        result = run_fixture_file(FIXTURES_DIR / "valid" / "one_leg_reject.json", DEFAULT_CONFIG)
        self.assertEqual(len(result.reconciliations), 1)
        rec = result.reconciliations[0]
        self.assertEqual(rec.cex_leg.status, LegStatus.REJECTED)
        self.assertEqual(rec.cex_leg.reject_reason, "FOK_INSUFFICIENT_LIQUIDITY")
        self.assertEqual(rec.dex_leg.status, LegStatus.FILLED)
        self.assertEqual(rec.dex_leg.finality_state, FinalityState.FINALIZED)
        self.assertEqual(rec.status, ReconciliationStatus.UNRESOLVED_ONE_LEG)
        self.assertEqual(rec.net_base_residual_atomic, -10**18)
        self.assertTrue(len(rec.unresolved_reasons) >= 1)
        self.assertTrue(result.summary["all_legs_reconciled_or_explicitly_unresolved"])

    def test_chain_reorg_and_delayed_confirmation_states(self) -> None:
        result = run_fixture_file(
            FIXTURES_DIR / "valid" / "delayed_confirmation_and_reorg.json",
            DEFAULT_CONFIG,
        )
        by_id = {r.intent_id: r for r in result.reconciliations}

        # Intent 1: Reorged without recovery -> explicitly UNRESOLVED_REORGED
        reorg_rec = by_id["intent-reorg-unresolved"]
        self.assertEqual(reorg_rec.status, ReconciliationStatus.UNRESOLVED_REORGED)
        self.assertEqual(reorg_rec.dex_leg.finality_state, FinalityState.REORGED)
        self.assertEqual(reorg_rec.dex_leg.reorg_count, 1)
        self.assertEqual(reorg_rec.net_base_residual_atomic, 10**18)  # CEX bought 1 ETH, DEX reorged
        self.assertGreaterEqual(result.counters["chain_reorgs"], 1)

        # Intent 2: Delayed confirmation exceeds settlement_timeout_ms -> UNRESOLVED_PENDING_FINALITY
        delayed_rec = by_id["intent-delayed-timeout"]
        self.assertEqual(delayed_rec.status, ReconciliationStatus.UNRESOLVED_PENDING_FINALITY)
        self.assertEqual(delayed_rec.dex_leg.reject_reason, "SETTLEMENT_TIMEOUT")
        self.assertGreaterEqual(result.counters["settlement_timeouts"], 1)
        self.assertGreater(result.summary["unresolved_pending_settlements"], 0)
        self.assertTrue(result.summary["all_legs_reconciled_or_explicitly_unresolved"])

    def test_unsupported_venue_raises_explicit_error(self) -> None:
        with self.assertRaises(UnsupportedInputError) as ctx:
            run_fixture_file(FIXTURES_DIR / "invalid" / "unsupported_venue.json", DEFAULT_CONFIG)
        self.assertEqual(ctx.exception.code, "UNSUPPORTED_INPUT")


if __name__ == "__main__":
    unittest.main()
