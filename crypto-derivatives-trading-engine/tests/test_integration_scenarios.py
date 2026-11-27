"""Integration tests: price gaps, margin shortfall, duplicate funding, finality, and SQLite replay."""

from __future__ import annotations

import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from crypto_derivatives.adapters.venue import FixtureScenarioAdapter  # noqa: E402
from crypto_derivatives.domain.config import EngineConfig, PolicyConfig  # noqa: E402
from crypto_derivatives.domain.engine import PerpetualEngine  # noqa: E402
from crypto_derivatives.domain.models import (  # noqa: E402
    AccountStatus,
    CollateralTransfer,
    ContractSpec,
    FinalityState,
    PriceTick,
    Side,
    TradeFill,
    TransferDirection,
)
from crypto_derivatives.domain.precision import TokenAmount  # noqa: E402
from crypto_derivatives.oracle import oracle_liquidation_price_single_position  # noqa: E402
from crypto_derivatives.storage.sqlite_store import SQLiteAuditStore  # noqa: E402


class TestIntegrationScenarios(unittest.TestCase):
    def test_price_gap_margin_shortfall_and_duplicate_funding_fixture(self) -> None:
        fixture_path = PROJECT_ROOT / "data" / "fixtures" / "integration_gap_shortfall_dup_funding.json"
        adapter = FixtureScenarioAdapter(fixture_path)
        engine = PerpetualEngine(EngineConfig())
        for spec in adapter.load_contracts():
            engine.register_contract(spec)
        for evt in adapter.load_events():
            engine.process_event(evt)

        result = engine.build_result(input_hash=adapter.bundle.input_hash)
        exp = adapter.bundle.expected

        self.assertEqual(result.counters["duplicate_funding_ignored"], exp["duplicate_funding_ignored"])
        self.assertEqual(result.counters["collateral_pending_finality"], exp["collateral_pending_finality"])
        self.assertEqual(len(result.liquidations), exp["liquidations_count"])
        self.assertEqual(result.accounts["acct_long"]["status"], exp["acct_long"]["status"])
        self.assertEqual(result.accounts["acct_long"]["wallet_balance"], exp["acct_long"]["wallet_balance"])
        self.assertEqual(result.accounts["acct_short"]["wallet_balance"], exp["acct_short"]["wallet_balance"])
        self.assertEqual(result.accounts["acct_short"]["equity"], exp["acct_short"]["equity"])
        self.assertEqual(result.insurance_fund_shortfall, exp["insurance_fund_shortfall"])
        self.assertTrue(result.reconciliation["passed"])

        # Verify SQLite persistence and exact deterministic replay on disk
        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = Path(tmpdir) / "audit.sqlite"
            with SQLiteAuditStore(db_file) as store:
                run_id = store.save_run(engine, result, scenario_id=adapter.bundle.scenario_id)
                replayed, exact_match = store.replay_run(run_id)
                self.assertTrue(exact_match)
                self.assertEqual(replayed.state_hash, result.state_hash)
                self.assertEqual(replayed.ledger_hash, result.ledger_hash)
                ledger_rows = store.load_ledger(run_id)
                self.assertEqual(len(ledger_rows), result.ledger_entry_count)

    def test_liquidation_trigger_matches_closed_form_oracle_boundary(self) -> None:
        """Verify liquidation triggers right at the closed-form maintenance margin price and not above it."""
        spec = ContractSpec(
            symbol="BTC-USD-PERP",
            base_asset="BTC",
            quote_asset="USD",
            settlement_asset="USDC",
            settlement_decimals=6,
            contract_multiplier=Decimal("1"),
            tick_size=Decimal("0.01"),
            lot_size=Decimal("0.001"),
            initial_margin_rate=Decimal("0.10"),
            maintenance_margin_rate=Decimal("0.05"),
            maker_fee_rate=Decimal("0"),
            taker_fee_rate=Decimal("0"),
            liquidation_fee_rate=Decimal("0.005"),
            funding_interval_ms=28_800_000,
        )
        engine = PerpetualEngine(EngineConfig())
        engine.register_contract(spec)
        ts = 1_704_067_200_000
        engine.apply_collateral_transfer(
            CollateralTransfer("d1", ts, "long1", TransferDirection.DEPOSIT, TokenAmount("USDC", 5_000_000_000, 6))
        )
        engine.apply_trade_fill(
            TradeFill("f1", ts + 1, "long1", "BTC-USD-PERP", Side.BUY, Decimal("1.000"), Decimal("50000.00"))
        )

        # Closed-form P_liq = (50000 - 5000) / 0.95 = 47368.42105263
        p_liq = oracle_liquidation_price_single_position(
            wallet_balance=Decimal("5000"),
            size=Decimal("1"),
            multiplier=Decimal("1"),
            entry_price=Decimal("50000"),
            mmr=Decimal("0.05"),
        )
        # Just above P_liq -> MARGIN_WARNING, not liquidated
        engine.apply_price_tick(
            PriceTick("t-above", ts + 2, "BTC-USD-PERP", p_liq + Decimal("1.00"), p_liq + Decimal("1.00"))
        )
        self.assertEqual(engine.accounts["long1"].status, AccountStatus.MARGIN_WARNING)
        self.assertEqual(len(engine.liquidations), 0)

        # At or slightly below P_liq -> LIQUIDATED cleanly (positive residual equity after liq fee)
        engine.apply_price_tick(
            PriceTick("t-hit", ts + 3, "BTC-USD-PERP", p_liq - Decimal("0.01"), p_liq - Decimal("0.01"))
        )
        self.assertEqual(engine.accounts["long1"].status, AccountStatus.LIQUIDATED)
        self.assertEqual(len(engine.liquidations), 1)
        self.assertEqual(engine.insurance_fund_shortfall, Decimal("0.00000000"))
        self.assertTrue(engine.reconcile().passed)

    def test_reorged_collateral_and_non_absorbed_bad_debt_policy(self) -> None:
        cfg = EngineConfig(policy=PolicyConfig(absorb_bad_debt_via_insurance=False))
        engine = PerpetualEngine(cfg)
        spec = ContractSpec(
            symbol="ETH-USD-PERP",
            base_asset="ETH",
            quote_asset="USD",
            settlement_asset="USDC",
            settlement_decimals=6,
            contract_multiplier=Decimal("1"),
            tick_size=Decimal("0.01"),
            lot_size=Decimal("0.1"),
            initial_margin_rate=Decimal("0.10"),
            maintenance_margin_rate=Decimal("0.05"),
            maker_fee_rate=Decimal("0"),
            taker_fee_rate=Decimal("0"),
            liquidation_fee_rate=Decimal("0.01"),
            funding_interval_ms=28_800_000,
        )
        engine.register_contract(spec)
        ts = 1_704_067_200_000

        # Deposit pending -> reorged (must never credit)
        engine.apply_collateral_transfer(
            CollateralTransfer("d-pend", ts, "u1", TransferDirection.DEPOSIT, TokenAmount("USDC", 500_000_000, 6), finality=FinalityState.PENDING, tx_hash="0xreorg")
        )
        engine.apply_collateral_transfer(
            CollateralTransfer("d-reorg", ts + 1, "u1", TransferDirection.DEPOSIT, TokenAmount("USDC", 500_000_000, 6), finality=FinalityState.REORGED, tx_hash="0xreorg")
        )
        self.assertEqual(engine.counters.collateral_reorged, 1)
        self.assertEqual(len(engine.pending_collateral), 0)

        # Finalized deposit 400 USDC, open 1 ETH @ 3000 (IM=300), gap down to 2000 -> -1000 loss
        engine.apply_collateral_transfer(
            CollateralTransfer("d-fin", ts + 2, "u1", TransferDirection.DEPOSIT, TokenAmount("USDC", 400_000_000, 6), finality=FinalityState.FINALIZED)
        )
        engine.apply_trade_fill(
            TradeFill("f1", ts + 3, "u1", "ETH-USD-PERP", Side.BUY, Decimal("1.0"), Decimal("3000.00"))
        )
        engine.apply_price_tick(PriceTick("t-gap", ts + 4, "ETH-USD-PERP", Decimal("2000.00"), Decimal("2000.00")))

        self.assertEqual(engine.accounts["u1"].status, AccountStatus.INSOLVENT_SHORTFALL)
        # Without insurance absorption, negative balance remains visible: 400 - 1000 - 20 = -620
        self.assertEqual(engine.accounts["u1"].wallet_balance, Decimal("-620.00000000"))
        self.assertTrue(engine.reconcile().passed)


if __name__ == "__main__":
    unittest.main()
