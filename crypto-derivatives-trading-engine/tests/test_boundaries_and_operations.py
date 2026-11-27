"""Boundary, failure, reproducibility, and operational tests."""

from __future__ import annotations

import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from crypto_derivatives.adapters.venue import FixtureScenarioAdapter, MockVenueAdapter  # noqa: E402
from crypto_derivatives.cli import main as cli_main  # noqa: E402
from crypto_derivatives.domain.config import EngineConfig, load_config  # noqa: E402
from crypto_derivatives.domain.engine import PerpetualEngine  # noqa: E402
from crypto_derivatives.domain.errors import (  # noqa: E402
    ConfigurationError,
    InsufficientMarginError,
    SchemaValidationError,
    TimestampOrderError,
    UnsupportedFeatureError,
)
from crypto_derivatives.domain.models import (  # noqa: E402
    CollateralTransfer,
    ContractSpec,
    Side,
    TradeFill,
    TransferDirection,
)
from crypto_derivatives.domain.precision import TokenAmount  # noqa: E402
from crypto_derivatives.scenarios import generate_stochastic_jump_scenario  # noqa: E402
from crypto_derivatives.storage.sqlite_store import SQLiteAuditStore  # noqa: E402


class TestBoundariesAndOperations(unittest.TestCase):
    def test_boundary_partial_close_and_contract_multiplier_fixture(self) -> None:
        fixture_path = PROJECT_ROOT / "data" / "fixtures" / "boundary_partial_close_multiplier.json"
        adapter = FixtureScenarioAdapter(fixture_path)
        engine = PerpetualEngine(EngineConfig())
        for spec in adapter.load_contracts():
            engine.register_contract(spec)
        for evt in adapter.load_events():
            engine.process_event(evt)

        result = engine.build_result(input_hash=adapter.bundle.input_hash)
        exp = adapter.bundle.expected["acct_mm"]
        acct = result.accounts["acct_mm"]

        self.assertEqual(acct["positions"]["MINI-ETH-PERP"]["size"], exp["mini_eth_size"])
        self.assertEqual(acct["positions"]["MINI-ETH-PERP"]["entry_price"], exp["mini_eth_entry_price"])
        self.assertEqual(acct["positions"]["MINI-ETH-PERP"]["cumulative_realized_pnl"], exp["mini_eth_realized_pnl"])
        self.assertEqual(acct["positions"]["MINI-ETH-PERP"]["unrealized_pnl"], exp["mini_eth_unrealized_pnl"])
        self.assertEqual(acct["positions"]["MEGA-SOL-PERP"]["size"], exp["mega_sol_size"])
        self.assertEqual(acct["positions"]["MEGA-SOL-PERP"]["entry_price"], exp["mega_sol_entry_price"])
        self.assertEqual(acct["positions"]["MEGA-SOL-PERP"]["cumulative_realized_pnl"], exp["mega_sol_realized_pnl"])
        self.assertEqual(acct["positions"]["MEGA-SOL-PERP"]["unrealized_pnl"], exp["mega_sol_unrealized_pnl"])
        self.assertEqual(acct["wallet_balance"], exp["wallet_balance"])
        self.assertEqual(acct["equity"], exp["equity"])
        self.assertTrue(result.reconciliation["passed"])

    def test_insufficient_initial_margin_rejection_is_atomic(self) -> None:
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
            maker_fee_rate=Decimal("0.0002"),
            taker_fee_rate=Decimal("0.0005"),
            liquidation_fee_rate=Decimal("0.005"),
            funding_interval_ms=28_800_000,
        )
        engine = PerpetualEngine(EngineConfig())
        engine.register_contract(spec)
        ts = 1_704_067_200_000
        engine.apply_collateral_transfer(
            CollateralTransfer("d1", ts, "small", TransferDirection.DEPOSIT, TokenAmount("USDC", 1_000_000_000, 6))
        )
        hash_before = engine.state_hash()
        events_before = engine.counters.events_processed

        with self.assertRaises(InsufficientMarginError) as ctx:
            engine.apply_trade_fill(
                TradeFill("f-too-big", ts + 1, "small", "BTC-USD-PERP", Side.BUY, Decimal("1.000"), Decimal("50000.00"))
            )
        self.assertEqual(ctx.exception.code, "ERR_INSUFFICIENT_INITIAL_MARGIN")
        self.assertEqual(engine.state_hash(), hash_before)
        self.assertEqual(engine.counters.events_processed, events_before)
        self.assertEqual(engine.counters.validation_errors, 1)

    def test_invalid_fixtures_fail_explicitly(self) -> None:
        invalid_dir = PROJECT_ROOT / "data" / "fixtures" / "invalid"

        with self.assertRaises(UnsupportedFeatureError) as ctx1:
            FixtureScenarioAdapter(invalid_dir / "invalid_inverse_contract.json")
        self.assertEqual(ctx1.exception.code, "ERR_UNSUPPORTED_CONTRACT_TYPE")

        with self.assertRaises(SchemaValidationError) as ctx2:
            FixtureScenarioAdapter(invalid_dir / "invalid_float_price.json")
        self.assertEqual(ctx2.exception.code, "ERR_FLOAT_REJECTED")

        adapter_mono = FixtureScenarioAdapter(invalid_dir / "invalid_non_monotonic.json")
        engine_mono = PerpetualEngine(EngineConfig())
        for c in adapter_mono.load_contracts():
            engine_mono.register_contract(c)
        with self.assertRaises(TimestampOrderError) as ctx3:
            for e in adapter_mono.load_events():
                engine_mono.process_event(e)
        self.assertEqual(ctx3.exception.code, "ERR_NON_MONOTONIC_TIMESTAMP")

        adapter_fund = FixtureScenarioAdapter(invalid_dir / "invalid_unscheduled_funding.json")
        engine_fund = PerpetualEngine(EngineConfig())
        for c in adapter_fund.load_contracts():
            engine_fund.register_contract(c)
        with self.assertRaises(SchemaValidationError) as ctx4:
            for e in adapter_fund.load_events():
                engine_fund.process_event(e)
        self.assertEqual(ctx4.exception.code, "ERR_UNSCHEDULED_FUNDING_TIMESTAMP")

    def test_operational_missing_config_and_live_trading_guardrail(self) -> None:
        with self.assertRaises(ConfigurationError) as ctx:
            load_config(PROJECT_ROOT / "config" / "does_not_exist.json")
        self.assertEqual(ctx.exception.code, "ERR_CONFIG_NOT_FOUND")

        with self.assertRaises(ConfigurationError) as ctx_round:
            EngineConfig.from_dict(
                {
                    "schema_version": "1.0.0",
                    "precision": {"rounding_mode": "ROUND_MAGIC"},
                }
            )
        self.assertEqual(ctx_round.exception.code, "ERR_UNSUPPORTED_ROUNDING")

        adapter = MockVenueAdapter([], [])
        with self.assertRaises(UnsupportedFeatureError) as ctx_live:
            adapter.submit_live_order()
        self.assertEqual(ctx_live.exception.code, "ERR_LIVE_TRADING_DISABLED")

    def test_stochastic_seeded_reproducibility_and_replay(self) -> None:
        cfg = EngineConfig()

        def run_once() -> tuple:
            contracts, events = generate_stochastic_jump_scenario(seed=42, steps=48)
            eng = PerpetualEngine(cfg)
            for c in contracts:
                eng.register_contract(c)
            for e in events:
                eng.process_event(e)
            res = eng.build_result()
            with SQLiteAuditStore(":memory:") as store:
                store.save_run(eng, res, scenario_id="stochastic_42")
                replayed, matched = store.replay_run(res.run_id)
            return res, replayed, matched

        res1, rep1, ok1 = run_once()
        res2, rep2, ok2 = run_once()
        self.assertTrue(ok1)
        self.assertTrue(ok2)
        self.assertEqual(res1.state_hash, res2.state_hash)
        self.assertEqual(res1.ledger_hash, res2.ledger_hash)
        self.assertEqual(rep1.state_hash, rep2.state_hash)
        self.assertTrue(res1.reconciliation["passed"])

    def test_cli_run_replay_and_missing_config_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cli_audit.sqlite"
            out_path = Path(tmpdir) / "out.json"
            rc = cli_main(
                [
                    "run",
                    "--fixture",
                    str(PROJECT_ROOT / "data" / "fixtures" / "reference_hand_calc.json"),
                    "--config",
                    str(PROJECT_ROOT / "config" / "default.json"),
                    "--sqlite",
                    str(db_path),
                    "--output",
                    str(out_path),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_path.exists())

            with SQLiteAuditStore(db_path) as store:
                runs = store.list_runs()
                self.assertEqual(len(runs), 1)
                run_id = runs[0]["run_id"]

            rc_replay = cli_main(["replay", "--sqlite", str(db_path), "--run-id", run_id])
            self.assertEqual(rc_replay, 0)

            # Missing config must fail loudly (non-zero exit code, no silent success)
            rc_err = cli_main(
                [
                    "run",
                    "--fixture",
                    str(PROJECT_ROOT / "data" / "fixtures" / "reference_hand_calc.json"),
                    "--config",
                    str(Path(tmpdir) / "missing.json"),
                ]
            )
            self.assertEqual(rc_err, 1)


if __name__ == "__main__":
    unittest.main()
