"""Unit tests for linear perpetual position accounting, funding symmetry, and oracle verification."""

from __future__ import annotations

import sys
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
    FundingRateEvent,
    PriceTick,
    Side,
    TradeFill,
    TransferDirection,
)
from crypto_derivatives.domain.precision import TokenAmount  # noqa: E402
from crypto_derivatives.oracle import (  # noqa: E402
    compare_with_tolerance,
    oracle_evaluate_margin,
    oracle_funding_cashflow,
    oracle_partial_close_realized_pnl,
)


def _btc_spec(multiplier: str = "1") -> ContractSpec:
    return ContractSpec(
        symbol="BTC-USD-PERP",
        base_asset="BTC",
        quote_asset="USD",
        settlement_asset="USDC",
        settlement_decimals=6,
        contract_multiplier=Decimal(multiplier),
        tick_size=Decimal("0.01"),
        lot_size=Decimal("0.001"),
        initial_margin_rate=Decimal("0.10"),
        maintenance_margin_rate=Decimal("0.05"),
        maker_fee_rate=Decimal("0.0002"),
        taker_fee_rate=Decimal("0.0005"),
        liquidation_fee_rate=Decimal("0.005"),
        funding_interval_ms=28_800_000,
    )


class TestDomainAccountingAndFundingSymmetry(unittest.TestCase):
    def test_token_amount_exact_integer_roundtrip(self) -> None:
        tok = TokenAmount(asset="USDC", raw_units=12_345_678_901, decimals=6)
        self.assertEqual(tok.to_decimal(), Decimal("12345.678901"))
        rt = TokenAmount.from_decimal("USDC", tok.to_decimal(), 6)
        self.assertEqual(rt, tok)

    def test_reference_hand_calculated_fixture_matches_oracle(self) -> None:
        fixture_path = PROJECT_ROOT / "data" / "fixtures" / "reference_hand_calc.json"
        adapter = FixtureScenarioAdapter(fixture_path)
        engine = PerpetualEngine(EngineConfig())
        for spec in adapter.load_contracts():
            engine.register_contract(spec)
        for evt in adapter.load_events():
            engine.process_event(evt)

        result = engine.build_result(input_hash=adapter.bundle.input_hash)
        expected = adapter.bundle.expected

        self.assertEqual(result.accounts["acct_alice"]["wallet_balance"], expected["acct_alice"]["wallet_balance"])
        self.assertEqual(result.accounts["acct_alice"]["unrealized_pnl"], expected["acct_alice"]["unrealized_pnl"])
        self.assertEqual(result.accounts["acct_alice"]["equity"], expected["acct_alice"]["equity"])
        self.assertEqual(result.accounts["acct_bob"]["wallet_balance"], expected["acct_bob"]["wallet_balance"])
        self.assertEqual(result.accounts["acct_bob"]["unrealized_pnl"], expected["acct_bob"]["unrealized_pnl"])
        self.assertEqual(result.accounts["acct_bob"]["equity"], expected["acct_bob"]["equity"])
        self.assertEqual(result.reconciliation["net_funding_across_accounts"], expected["net_funding"])
        self.assertTrue(result.reconciliation["passed"])

        # Independent oracle cross-check
        alice_oracle = oracle_evaluate_margin(
            wallet_balance=Decimal("9969.80000000"),
            size=Decimal("1"),
            multiplier=Decimal("1"),
            entry_price=Decimal("50000.00"),
            mark_price=Decimal("52000.00"),
            imr=Decimal("0.10"),
            mmr=Decimal("0.05"),
        )
        ok, diffs = compare_with_tolerance(
            {
                "equity": Decimal(result.accounts["acct_alice"]["equity"]),
                "upnl": Decimal(result.accounts["acct_alice"]["unrealized_pnl"]),
                "mm": Decimal(result.accounts["acct_alice"]["maintenance_margin_required"]),
            },
            {
                "equity": alice_oracle.equity,
                "upnl": alice_oracle.unrealized_pnl,
                "mm": alice_oracle.maintenance_margin,
            },
        )
        self.assertTrue(ok, f"Oracle discrepancy: {diffs}")

    def test_long_short_funding_symmetry_positive_and_negative_rates(self) -> None:
        """Required domain test: exact long/short funding symmetry across positive, negative, and fractional rates."""
        engine = PerpetualEngine(EngineConfig())
        engine.register_contract(_btc_spec(multiplier="0.25"))

        base_ts = 1_704_067_200_000  # Exact 8h boundary
        for acct in ("long_acct", "short_acct"):
            engine.apply_collateral_transfer(
                CollateralTransfer(
                    event_id=f"dep-{acct}",
                    timestamp_ms=base_ts,
                    account_id=acct,
                    direction=TransferDirection.DEPOSIT,
                    token_amount=TokenAmount("USDC", 50_000_000_000, 6),
                    finality=FinalityState.FINALIZED,
                )
            )
        engine.apply_price_tick(
            PriceTick("t0", base_ts + 1, "BTC-USD-PERP", Decimal("61234.57"), Decimal("61200.00"))
        )
        engine.apply_trade_fill(
            TradeFill("f-long", base_ts + 2, "long_acct", "BTC-USD-PERP", Side.BUY, Decimal("3.333"), Decimal("61234.57"))
        )
        engine.apply_trade_fill(
            TradeFill("f-short", base_ts + 2, "short_acct", "BTC-USD-PERP", Side.SELL, Decimal("3.333"), Decimal("61234.57"))
        )

        # Apply 4 scheduled funding intervals with positive, negative, tiny, and zero rates
        schedule = [
            (1, Decimal("0.00037125"), Decimal("62345.67")),
            (2, Decimal("-0.00028913"), Decimal("59876.54")),
            (3, Decimal("0.00000011"), Decimal("60000.01")),
            (4, Decimal("0.00000000"), Decimal("60123.45")),
        ]
        expected_long_cum = Decimal("0")
        expected_short_cum = Decimal("0")

        for idx, rate, mark in schedule:
            ts = base_ts + idx * 28_800_000
            engine.apply_funding_rate(
                FundingRateEvent(
                    event_id=f"fund-{idx}",
                    timestamp_ms=ts,
                    symbol="BTC-USD-PERP",
                    funding_rate=rate,
                    mark_price=mark,
                    index_price=mark,
                )
            )
            cf_long = oracle_funding_cashflow(Decimal("3.333"), Decimal("0.25"), mark, rate)
            cf_short = oracle_funding_cashflow(Decimal("-3.333"), Decimal("0.25"), mark, rate)
            self.assertEqual(cf_long + cf_short, Decimal("0"))
            expected_long_cum += cf_long
            expected_short_cum += cf_short

        long_acct = engine.accounts["long_acct"]
        short_acct = engine.accounts["short_acct"]

        self.assertEqual(long_acct.cumulative_funding, expected_long_cum)
        self.assertEqual(short_acct.cumulative_funding, expected_short_cum)
        self.assertEqual(long_acct.cumulative_funding + short_acct.cumulative_funding, Decimal("0"))

        recon = engine.reconcile()
        self.assertTrue(recon.passed)
        self.assertEqual(recon.net_funding_across_accounts, Decimal("0"))

    def test_funding_index_price_basis_policy(self) -> None:
        cfg = EngineConfig(policy=PolicyConfig(funding_price_basis="index"))
        engine = PerpetualEngine(cfg)
        engine.register_contract(_btc_spec())
        base_ts = 1_704_067_200_000
        engine.apply_collateral_transfer(
            CollateralTransfer("d1", base_ts, "a1", TransferDirection.DEPOSIT, TokenAmount("USDC", 20_000_000_000, 6))
        )
        engine.apply_trade_fill(
            TradeFill("f1", base_ts + 1, "a1", "BTC-USD-PERP", Side.BUY, Decimal("1.000"), Decimal("50000.00"))
        )
        engine.apply_funding_rate(
            FundingRateEvent(
                event_id="fund-idx",
                timestamp_ms=base_ts + 28_800_000,
                symbol="BTC-USD-PERP",
                funding_rate=Decimal("0.001"),
                mark_price=Decimal("52000.00"),
                index_price=Decimal("50000.00"),
            )
        )
        # Uses index_price=50000 -> -50.00 instead of -52.00
        self.assertEqual(engine.accounts["a1"].cumulative_funding, Decimal("-50.00000000"))

    def test_position_flip_realizes_pnl_and_resets_entry(self) -> None:
        engine = PerpetualEngine(EngineConfig())
        engine.register_contract(_btc_spec(multiplier="2"))
        ts = 1_704_067_200_000
        engine.apply_collateral_transfer(
            CollateralTransfer("d1", ts, "trader", TransferDirection.DEPOSIT, TokenAmount("USDC", 50_000_000_000, 6))
        )
        # Buy 1 contract (2 BTC) @ 50000
        engine.apply_trade_fill(
            TradeFill("f1", ts + 1, "trader", "BTC-USD-PERP", Side.BUY, Decimal("1.000"), Decimal("50000.00"), is_maker=True)
        )
        # Sell 2.5 contracts @ 51000 -> closes +1 (rPnL = 1 * 2 * 1000 = +2000), opens -1.5 @ 51000
        engine.apply_trade_fill(
            TradeFill("f2", ts + 2, "trader", "BTC-USD-PERP", Side.SELL, Decimal("2.500"), Decimal("51000.00"), is_maker=True)
        )
        pos = engine.accounts["trader"].positions["BTC-USD-PERP"]
        self.assertEqual(pos.size, Decimal("-1.500"))
        self.assertEqual(pos.entry_price, Decimal("51000.00000000"))
        expected_rpnl = oracle_partial_close_realized_pnl(
            Decimal("1.000"), Decimal("1.000"), Decimal("2"), Decimal("50000.00"), Decimal("51000.00")
        )
        self.assertEqual(pos.cumulative_realized_pnl, expected_rpnl)
        self.assertEqual(engine.accounts["trader"].status, AccountStatus.HEALTHY)
        self.assertTrue(engine.reconcile().passed)


if __name__ == "__main__":
    unittest.main()
