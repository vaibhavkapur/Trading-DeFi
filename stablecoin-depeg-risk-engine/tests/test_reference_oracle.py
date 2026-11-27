"""Independent hand-calculated reference oracle verification tests (M1/M2)."""

from __future__ import annotations

import unittest
from pathlib import Path

from stablecoin_depeg_risk.adapters.fixtures import load_json_fixture, parse_observation_bundle
from stablecoin_depeg_risk.config import load_engine_config
from stablecoin_depeg_risk.domain.indicators import compute_risk_indicators
from stablecoin_depeg_risk.domain.normalization import (
    normalize_attestations,
    normalize_pool_observations,
    normalize_price_observations,
)
from stablecoin_depeg_risk.models import parse_utc_timestamp

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestReferenceOracle(unittest.TestCase):
    def test_minimal_fixture_matches_hand_calculated_oracle(self) -> None:
        config = load_engine_config(PROJECT_ROOT / "config" / "default_config.json")
        fixture = load_json_fixture(PROJECT_ROOT / "data" / "fixtures" / "reference_minimal.json")
        oracle = load_json_fixture(PROJECT_ROOT / "data" / "fixtures" / "reference_expected.json")

        eval_ts = parse_utc_timestamp(fixture["evaluation_timestamp"], "evaluation_timestamp")
        prices, pools, atts = parse_observation_bundle(fixture)

        norm_prices = normalize_price_observations(prices, eval_ts, config)
        norm_pools = normalize_pool_observations(pools, eval_ts, config)
        norm_atts = normalize_attestations(atts, eval_ts, config)

        snapshot = compute_risk_indicators(
            stablecoin="USDC",
            window_id="reference_minimal",
            evaluation_timestamp=eval_ts,
            normalized_prices=norm_prices,
            normalized_pools=norm_pools,
            normalized_attestations=norm_atts,
            config=config,
        )

        actual = snapshot.to_dict()
        tol = oracle["tolerance"]
        for key, expected_val in oracle["expected"].items():
            if isinstance(expected_val, float):
                max_err = (
                    tol["price_usd"]
                    if "price" in key
                    else tol["bps"]
                    if "bps" in key
                    else tol["usd"]
                    if "depth_usd" in key
                    else tol["score"]
                    if "score" in key
                    else tol["ratio"]
                )
                self.assertAlmostEqual(
                    actual[key],
                    expected_val,
                    delta=max_err,
                    msg=f"Oracle mismatch on {key}: actual={actual[key]} expected={expected_val}",
                )
            else:
                self.assertEqual(actual[key], expected_val, msg=f"Exact mismatch on {key}")


if __name__ == "__main__":
    unittest.main()
