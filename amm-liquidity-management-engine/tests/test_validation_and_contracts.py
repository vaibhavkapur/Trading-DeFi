"""Validation, contract schema, and adapter boundary tests."""

from __future__ import annotations

import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from amm_engine.adapters.json_fixture import JsonFixtureAdapter, parse_pool_config, parse_swap_events
from amm_engine.adapters.uniswap_v3_mock import UniswapV3MockAdapter
from amm_engine.errors import AMMConfigError, AMMEngineError, AMMUnsupportedError, AMMValidationError
from amm_engine.models import ChainFinality, PolicyConfig, PolicyType, RebalanceCostModel, SwapEvent, TickRange
from amm_engine.validation import (
    validate_cost_model,
    validate_policy_config,
    validate_pool_config,
    validate_swap_event,
    validate_swap_sequence,
    validate_tick_range,
)


class TestValidationAndContracts(unittest.TestCase):
    def test_invalid_inputs_fixture_cases(self) -> None:
        fixture_path = PROJECT_ROOT / "data" / "fixtures" / "invalid_inputs.json"
        data = json.loads(fixture_path.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(data["cases"]), 8)

        for case in data["cases"]:
            kind = case["kind"]
            expected_code = case["expected_error_code"]
            with self.subTest(case_id=case["case_id"]):
                with self.assertRaises(AMMEngineError) as ctx:
                    if kind == "tick_range":
                        tr = TickRange(
                            tick_lower=case["payload"]["tick_lower"],
                            tick_upper=case["payload"]["tick_upper"],
                        )
                        validate_tick_range(tr, case["tick_spacing"])
                    elif kind == "pool":
                        cfg = parse_pool_config(case["payload"])
                        validate_pool_config(cfg)
                    elif kind == "swap":
                        ev = parse_swap_events([case["payload"]])[0]
                        validate_swap_event(ev, require_finalized=case.get("require_finalized", True))
                    else:
                        self.fail(f"Unknown test case kind: {kind}")
                self.assertEqual(ctx.exception.code, expected_code)

    def test_swap_sequence_monotonicity_and_duplicates(self) -> None:
        s1 = SwapEvent("ev-1", 1000, 100, True, 500, finality=ChainFinality.FINALIZED)
        s2_dup = SwapEvent("ev-1", 1010, 101, True, 500, finality=ChainFinality.FINALIZED)
        with self.assertRaises(AMMValidationError) as ctx_dup:
            validate_swap_sequence([s1, s2_dup])
        self.assertEqual(ctx_dup.exception.code, "DUPLICATE_EVENT_ID")

        s2_ts = SwapEvent("ev-2", 999, 101, True, 500, finality=ChainFinality.FINALIZED)
        with self.assertRaises(AMMValidationError) as ctx_ts:
            validate_swap_sequence([s1, s2_ts])
        self.assertEqual(ctx_ts.exception.code, "NON_MONOTONIC_TIMESTAMP")

        s2_blk = SwapEvent("ev-2", 1010, 99, True, 500, finality=ChainFinality.FINALIZED)
        with self.assertRaises(AMMValidationError) as ctx_blk:
            validate_swap_sequence([s1, s2_blk])
        self.assertEqual(ctx_blk.exception.code, "NON_MONOTONIC_BLOCK")

    def test_policy_and_cost_model_validation(self) -> None:
        with self.assertRaises(AMMValidationError) as ctx1:
            validate_policy_config(
                PolicyConfig("bad-periodic", PolicyType.PERIODIC, half_width_ticks=120),
                tick_spacing=60,
            )
        self.assertEqual(ctx1.exception.code, "MISSING_REBALANCE_INTERVAL")

        with self.assertRaises(AMMValidationError) as ctx2:
            validate_policy_config(
                PolicyConfig("bad-align", PolicyType.PASSIVE, half_width_ticks=100),
                tick_spacing=60,
            )
        self.assertEqual(ctx2.exception.code, "HALF_WIDTH_MISALIGNED")

        with self.assertRaises(AMMValidationError) as ctx3:
            validate_cost_model(RebalanceCostModel(gas_price_gwei=Decimal("-1")))
        self.assertEqual(ctx3.exception.code, "NEGATIVE_GAS_PRICE")

    def test_missing_fixture_raises_config_error(self) -> None:
        adapter = JsonFixtureAdapter()
        with self.assertRaises(AMMConfigError) as ctx:
            adapter.load_scenario("/nonexistent/path/to/missing.json")
        self.assertEqual(ctx.exception.code, "MISSING_FIXTURE_FILE")

    def test_uniswap_v3_mock_adapter_normalization_and_errors(self) -> None:
        logs = [
            {
                "transactionHash": "0xabc",
                "logIndex": 1,
                "blockNumber": 18500001,
                "blockTimestamp": 1700000100,
                "amount0": "1000000000000000000",
                "amount1": "-1999000000",
                "finality": "finalized",
            },
            {
                "transactionHash": "0xdef",
                "logIndex": 2,
                "blockNumber": 18500002,
                "blockTimestamp": 1700000112,
                "amount0": "-500000000000000000",
                "amount1": "1001000000",
                "finality": "finalized",
            },
        ]
        events = UniswapV3MockAdapter.normalize_swap_logs(logs)
        self.assertEqual(len(events), 2)
        self.assertTrue(events[0].zero_for_one)
        self.assertEqual(events[0].amount_in, 10**18)
        self.assertFalse(events[1].zero_for_one)
        self.assertEqual(events[1].amount_in, 1_001_000_000)

        with self.assertRaises(AMMUnsupportedError) as ctx_proto:
            UniswapV3MockAdapter.normalize_swap_logs(logs, protocol="uniswap_v4_live")
        self.assertEqual(ctx_proto.exception.code, "UNSUPPORTED_PROTOCOL")


if __name__ == "__main__":
    unittest.main()
