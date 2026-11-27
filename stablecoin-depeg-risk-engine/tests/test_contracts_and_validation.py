"""Contract validation, exact integer boundary, and operational error tests (M1/M2)."""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from stablecoin_depeg_risk.config import load_alert_rules, load_engine_config
from stablecoin_depeg_risk.domain.normalization import (
    normalize_attestations,
    normalize_pool_observations,
    normalize_price_observations,
)
from stablecoin_depeg_risk.models import (
    ContractValidationError,
    RawPoolDepthObservation,
    RawPriceObservation,
    RawReserveAttestation,
    parse_utc_timestamp,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config" / "default_config.json"
RULES_PATH = PROJECT_ROOT / "config" / "alert_rules.json"


class TestContractsAndValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_engine_config(CONFIG_PATH)
        self.rules = load_alert_rules(RULES_PATH)
        self.eval_ts = parse_utc_timestamp("2026-11-27T12:00:00Z", "evaluation_timestamp")

    def test_exact_18_decimal_dai_precision_preserved(self) -> None:
        raw_pool = RawPoolDepthObservation.from_dict(
            {
                "observation_id": "pool_dai_18dec",
                "stablecoin": "DAI",
                "venue": "curve_3pool",
                "pool_id": "curve_3pool_dai",
                "stablecoin_decimals": 18,
                "counter_decimals": 6,
                "stablecoin_reserve_units": 12345678901234567890123456,
                "counter_reserve_units": 12345678901234,
                "usable_depth_2pct_usd_cents": 2000000000,
                "source_timestamp": "2026-11-27T11:59:50Z",
                "chain_id": "ethereum-mainnet",
                "finality": "finalized",
                "block_number": 21000000,
            }
        )
        norm = normalize_pool_observations([raw_pool], self.eval_ts, self.config)[0]
        self.assertEqual(norm.stablecoin_reserve, Decimal("12345678.901234567890123456"))
        self.assertEqual(norm.counter_reserve, Decimal("12345678.901234"))

    def test_float_and_bool_rejected_at_integer_boundaries(self) -> None:
        base = {
            "observation_id": "px_bad_type",
            "stablecoin": "USDC",
            "venue": "coinbase_spot",
            "venue_type": "cex",
            "price_micro_usd": 999500.5,  # invalid float
            "quote_depth_usd_cents": 100000,
            "source_timestamp": "2026-11-27T11:59:50Z",
            "ingest_timestamp": "2026-11-27T11:59:51Z",
            "chain_id": "offchain",
            "finality": "finalized",
            "block_number": None,
        }
        with self.assertRaises(ContractValidationError) as ctx:
            RawPriceObservation.from_dict(base)
        self.assertEqual(ctx.exception.error_code, "ERR_INVALID_TYPE")

        base_bool = dict(base, price_micro_usd=True)
        with self.assertRaises(ContractValidationError) as ctx2:
            RawPriceObservation.from_dict(base_bool)
        self.assertEqual(ctx2.exception.error_code, "ERR_INVALID_TYPE")

    def test_naive_timestamp_and_inverted_ingest_rejected(self) -> None:
        naive = {
            "observation_id": "px_naive",
            "stablecoin": "USDC",
            "venue": "coinbase_spot",
            "venue_type": "cex",
            "price_micro_usd": 1000000,
            "quote_depth_usd_cents": 100000,
            "source_timestamp": "2026-11-27T11:59:50",  # missing Z / offset
            "ingest_timestamp": "2026-11-27T11:59:51Z",
            "chain_id": "offchain",
            "finality": "finalized",
            "block_number": None,
        }
        with self.assertRaises(ContractValidationError) as ctx:
            RawPriceObservation.from_dict(naive)
        self.assertEqual(ctx.exception.error_code, "ERR_INVALID_TIMESTAMP")

        inverted = dict(
            naive,
            source_timestamp="2026-11-27T11:59:50Z",
            ingest_timestamp="2026-11-27T11:59:00Z",
        )
        with self.assertRaises(ContractValidationError) as ctx2:
            RawPriceObservation.from_dict(inverted)
        self.assertEqual(ctx2.exception.error_code, "ERR_INCONSISTENT_STATE")

    def test_onchain_missing_block_and_unsupported_asset_rejected(self) -> None:
        missing_block = {
            "observation_id": "px_noblock",
            "stablecoin": "USDC",
            "venue": "curve_3pool",
            "venue_type": "dex",
            "price_micro_usd": 999500,
            "quote_depth_usd_cents": 100000,
            "source_timestamp": "2026-11-27T11:59:50Z",
            "ingest_timestamp": "2026-11-27T11:59:51Z",
            "chain_id": "ethereum-mainnet",
            "finality": "finalized",
            "block_number": None,
        }
        with self.assertRaises(ContractValidationError) as ctx:
            RawPriceObservation.from_dict(missing_block)
        self.assertEqual(ctx.exception.error_code, "ERR_INCONSISTENT_STATE")

        unsupported_obs = RawPriceObservation.from_dict(
            dict(missing_block, stablecoin="FAKEUSD", chain_id="offchain", block_number=None)
        )
        with self.assertRaises(ContractValidationError) as ctx2:
            normalize_price_observations([unsupported_obs], self.eval_ts, self.config)
        self.assertEqual(ctx2.exception.error_code, "ERR_UNSUPPORTED_ASSET")

    def test_attestation_liquid_exceeds_attested_rejected(self) -> None:
        bad_att = {
            "attestation_id": "att_bad",
            "stablecoin": "USDC",
            "issuer": "Mock",
            "auditor": "Mock",
            "report_timestamp": "2026-11-20T00:00:00Z",
            "published_timestamp": "2026-11-21T00:00:00Z",
            "token_decimals": 6,
            "circulating_supply_units": 1000000000,
            "attested_reserves_usd_cents": 100000,
            "liquid_reserves_usd_cents": 200000,  # > attested
            "scope_note": "Mock",
        }
        with self.assertRaises(ContractValidationError) as ctx:
            RawReserveAttestation.from_dict(bad_att)
        self.assertEqual(ctx.exception.error_code, "ERR_INCONSISTENT_STATE")

    def test_missing_or_invalid_config_fails_explicitly(self) -> None:
        with self.assertRaises(ContractValidationError) as ctx:
            load_engine_config(PROJECT_ROOT / "config" / "nonexistent.json")
        self.assertEqual(ctx.exception.error_code, "ERR_MISSING_CONFIG")

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_cfg_path = Path(tmpdir) / "bad_weights.json"
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            data["risk_weights"]["deviation"] = 0.90  # sum != 1.0
            bad_cfg_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ContractValidationError) as ctx2:
                load_engine_config(bad_cfg_path)
            self.assertEqual(ctx2.exception.error_code, "ERR_INCONSISTENT_STATE")

    def test_attestation_staleness_flag_set_when_beyond_limit(self) -> None:
        old_att = RawReserveAttestation.from_dict(
            {
                "attestation_id": "att_old",
                "stablecoin": "USDC",
                "issuer": "Mock",
                "auditor": "Mock",
                "report_timestamp": "2026-09-01T00:00:00Z",
                "published_timestamp": "2026-09-05T00:00:00Z",
                "token_decimals": 6,
                "circulating_supply_units": 1000000000000,
                "attested_reserves_usd_cents": 100000000,
                "liquid_reserves_usd_cents": 90000000,
                "scope_note": "Old snapshot",
            }
        )
        norm = normalize_attestations([old_att], self.eval_ts, self.config)[0]
        self.assertTrue(norm.is_stale)
        self.assertGreater(norm.attestation_age_days, 45.0)


if __name__ == "__main__":
    unittest.main()
