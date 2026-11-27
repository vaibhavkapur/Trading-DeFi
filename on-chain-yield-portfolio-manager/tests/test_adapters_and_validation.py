"""Unit tests for venue adapters, contract validation, and operational error handling."""

from __future__ import annotations

import dataclasses
import json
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
    TabularExportAdapter,
    estimate_gas_quote_units,
    load_raw_venue_bundle,
    load_run_config,
)
from yield_pm.errors import (  # noqa: E402
    ConfigurationError,
    OracleUnavailableError,
    UnsupportedInputError,
    ValidationError,
)
from yield_pm.models import AssetSpec, FinalityState  # noqa: E402
from yield_pm.validation import validate_market, validate_portfolio, validate_schema_version  # noqa: E402


class TestAdaptersAndValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.fixtures_dir = ROOT / "data" / "fixtures"
        self.config_dir = ROOT / "config"

    def test_raw_venue_adapters_normalize_ray_wad_and_gas(self) -> None:
        markets = load_raw_venue_bundle(self.fixtures_dir / "raw_venue_payloads.json")
        self.assertEqual(len(markets), 3)
        by_id = {m.market_id: m for m in markets}

        # Aave v3 ray 5.40% -> 540 bps; reward 0.25% -> 25 bps; utilization 78% -> 7800 bps
        aave = by_id["aave-v3-raw-usdc"]
        self.assertEqual(aave.supply_apr_bps, 540)
        self.assertEqual(aave.reward_apr_bps, 25)
        self.assertEqual(aave.utilization_bps, 7800)
        self.assertEqual(aave.chain.finality, FinalityState.FINALIZED)
        self.assertGreater(aave.entry_gas_units_quote, 0)

        # Compound v3 per-second WAD rate ~4.85% -> 485 bps
        comp = by_id["comp-v3-raw-usdc"]
        self.assertEqual(comp.supply_apr_bps, 485)
        self.assertEqual(comp.utilization_bps, 7400)

        # ERC-4626 vault normalization
        vault = by_id["vault-raw-usdc"]
        self.assertEqual(vault.supply_apr_bps, 720)
        self.assertEqual(vault.withdrawal.max_withdrawal_per_epoch_units, 500_000_000_000)
        self.assertEqual(vault.withdrawal.exit_fee_bps, 5)

    def test_gas_conversion_rounds_up_conservatively(self) -> None:
        # 180,000 gas * 25 gwei = 0.0045 ETH; @ $3200 = $14.40; @ USDC $0.9999 = 14.4014401... -> ceil 14_401_441
        cost = estimate_gas_quote_units(
            gas_units=180_000,
            gas_price_gwei=25,
            native_token_price_usd_e8=320_000_000_000,
            quote_asset_price_usd_e8=99_990_000,
            quote_asset_decimals=6,
        )
        self.assertEqual(cost, 14_401_441)
        self.assertEqual(
            estimate_gas_quote_units(
                gas_units=0,
                gas_price_gwei=25,
                native_token_price_usd_e8=320_000_000_000,
                quote_asset_price_usd_e8=100_000_000,
                quote_asset_decimals=6,
            ),
            0,
        )

    def test_missing_or_live_execution_config_rejected(self) -> None:
        with self.assertRaises(ConfigurationError) as ctx:
            load_run_config(self.config_dir / "does_not_exist.json")
        self.assertEqual(ctx.exception.code, "ERR_MISSING_CONFIG")

        default_raw = json.loads((self.config_dir / "default.json").read_text(encoding="utf-8"))
        default_raw["execution_mode"] = "LIVE_MAINNET"
        with tempfile.TemporaryDirectory() as tmp:
            bad_cfg = Path(tmp) / "live.json"
            bad_cfg.write_text(json.dumps(default_raw), encoding="utf-8")
            with self.assertRaises(ConfigurationError) as ctx2:
                load_run_config(bad_cfg)
            self.assertEqual(ctx2.exception.code, "ERR_LIVE_EXECUTION_FORBIDDEN")

    def test_contract_rejects_unsupported_schema_negative_balance_and_float_units(self) -> None:
        with self.assertRaises(UnsupportedInputError) as ctx:
            validate_schema_version("2.0.0")
        self.assertEqual(ctx.exception.code, "ERR_SCHEMA_VERSION")

        adapter = SyntheticFixtureAdapter(self.fixtures_dir / "reference_hand_calc.json")
        portfolio = adapter.load_portfolio()

        bad_neg = dataclasses.replace(portfolio, idle_units=-100)
        with self.assertRaises(ValidationError) as ctx_neg:
            validate_portfolio(bad_neg)
        self.assertEqual(ctx_neg.exception.code, "ERR_NEGATIVE_AMOUNT")

        bad_float = dataclasses.replace(portfolio, idle_units=100.5)  # type: ignore[arg-type]
        with self.assertRaises(ValidationError) as ctx_flt:
            validate_portfolio(bad_float)
        self.assertEqual(ctx_flt.exception.code, "ERR_NON_INTEGER_UNIT")

    def test_contract_rejects_unfinalized_state_and_asset_mismatch(self) -> None:
        adapter = SyntheticFixtureAdapter(self.fixtures_dir / "reference_hand_calc.json")
        portfolio = adapter.load_portfolio()
        constraints = adapter.load_embedded_constraints()
        assert constraints is not None
        market = adapter.load_snapshots()[0]

        pending_chain = dataclasses.replace(market.chain, finality=FinalityState.PENDING)
        pending_market = dataclasses.replace(market, chain=pending_chain)
        with self.assertRaises(UnsupportedInputError) as ctx:
            validate_market(pending_market, portfolio=portfolio, constraints=constraints)
        self.assertEqual(ctx.exception.code, "ERR_FINALITY_INSUFFICIENT")

        dai_market = dataclasses.replace(
            market,
            asset=AssetSpec(symbol="DAI", decimals=18, contract_address="0x0000000000000000000000000000000000000002"),
        )
        with self.assertRaises(UnsupportedInputError) as ctx2:
            validate_market(dai_market, portfolio=portfolio, constraints=constraints)
        self.assertEqual(ctx2.exception.code, "ERR_ASSET_MISMATCH")

    def test_contract_rejects_missing_and_stale_oracle(self) -> None:
        adapter = SyntheticFixtureAdapter(self.fixtures_dir / "reference_hand_calc.json")
        portfolio = adapter.load_portfolio()
        constraints = adapter.load_embedded_constraints()
        assert constraints is not None
        market = adapter.load_snapshots()[0]

        no_oracle_market = dataclasses.replace(market, oracle=None)
        with self.assertRaises(OracleUnavailableError) as ctx:
            validate_market(no_oracle_market, portfolio=portfolio, constraints=constraints, strict_oracle=True)
        self.assertEqual(ctx.exception.code, "ERR_ORACLE_MISSING")

        assert market.oracle is not None
        stale_oracle = dataclasses.replace(market.oracle, timestamp_utc="2026-03-31T20:00:00Z")
        stale_market = dataclasses.replace(market, oracle=stale_oracle)
        with self.assertRaises(OracleUnavailableError) as ctx2:
            validate_market(stale_market, portfolio=portfolio, constraints=constraints, strict_oracle=True)
        self.assertEqual(ctx2.exception.code, "ERR_ORACLE_STALE")

    def test_optional_polars_adapter_behavior(self) -> None:
        rows = [{"market_id": "m1", "net_apy_bps": 450}]
        self.assertEqual(TabularExportAdapter.to_rows(rows), rows)
        if not TabularExportAdapter.polars_available():
            with self.assertRaises(UnsupportedInputError) as ctx:
                TabularExportAdapter.to_polars_dataframe(rows)
            self.assertEqual(ctx.exception.code, "ERR_POLARS_NOT_INSTALLED")


if __name__ == "__main__":
    unittest.main()
