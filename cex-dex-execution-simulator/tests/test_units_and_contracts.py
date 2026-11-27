"""M1 tests: exact integer units, decimal contracts, clock normalization, and schema validation."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from cex_dex_sim.domain.clock import ClockNormalizer, normalize_event_stream
from cex_dex_sim.domain.units import (
    TokenRegistry,
    TokenSpec,
    bps_fee_ceil,
    compute_quote_atomic,
    decimal_to_atomic,
    format_atomic,
    implied_price_e8,
    parse_price_scaled,
)
from cex_dex_sim.errors import DecimalMismatchError, SchemaValidationError, UnsupportedInputError


class TestUnitsAndContracts(unittest.TestCase):
    def test_exact_integer_unit_conversions_and_rounding(self) -> None:
        self.assertEqual(decimal_to_atomic("1.5", 18), 1_500_000_000_000_000_000)
        self.assertEqual(decimal_to_atomic("2000.123456", 6), 2_000_123_456)
        self.assertEqual(format_atomic(2_000_123_456, 6), "2000.123456")
        self.assertEqual(format_atomic(-5_802_390, 6), "-5.80239")

        # Reject silent truncation beyond token decimals
        with self.assertRaises(SchemaValidationError):
            decimal_to_atomic("1.1234567", 6)

        price_e8 = parse_price_scaled("2000.50")
        self.assertEqual(price_e8, 200_050_000_000)

        quote_buy = compute_quote_atomic(10**18, price_e8, 18, 6, round_up=True)
        self.assertEqual(quote_buy, 2_000_500_000)
        self.assertEqual(implied_price_e8(10**18, quote_buy, 18, 6), price_e8)

        # Ceiling fee ensures fee is never understated
        self.assertEqual(bps_fee_ceil(1, 10), 1)
        self.assertEqual(bps_fee_ceil(2_000_000_000, 10), 2_000_000)

    def test_token_registry_detects_decimal_mismatch(self) -> None:
        reg = TokenRegistry(
            {
                "ETH": TokenSpec("ETH", 18, chain_id=1),
                "USDC": TokenSpec("USDC", 6, chain_id=1),
            }
        )
        self.assertEqual(reg.validate_decimals("USDC", 6, context="test").decimals, 6)
        with self.assertRaises(DecimalMismatchError) as ctx:
            reg.validate_decimals("USDC", 18, context="dex_pool:bad")
        self.assertEqual(ctx.exception.code, "DECIMAL_MISMATCH")
        self.assertEqual(ctx.exception.details["expected_decimals"], 6)
        self.assertEqual(ctx.exception.details["observed_decimals"], 18)

    def test_clock_normalization_units_offsets_and_deterministic_sort(self) -> None:
        normalizer = ClockNormalizer({"cex_a": -50, "dex_b": 100})
        raw = [
            {
                "event_id": "e_us",
                "event_type": "cex_book",
                "venue": "cex_a",
                "timestamp": 2_000_000,
                "timestamp_unit": "us",  # 2000 ms - 50 = 1950 ms
                "sequence_no": 2,
                "payload": {},
            },
            {
                "event_id": "e_s",
                "event_type": "dex_pool",
                "venue": "dex_b",
                "timestamp": 1,
                "timestamp_unit": "s",  # 1000 ms + 100 = 1100 ms
                "sequence_no": 1,
                "payload": {},
            },
            {
                "event_id": "e_ms",
                "event_type": "gas_update",
                "venue": "dex_b",
                "timestamp_ms": 1000,  # 1000 ms + 100 = 1100 ms
                "sequence_no": 0,
                "payload": {},
            },
        ]
        ordered = normalize_event_stream(raw, normalizer)
        self.assertEqual([e.event_id for e in ordered], ["e_ms", "e_s", "e_us"])
        self.assertEqual([e.canonical_timestamp_ms for e in ordered], [1100, 1100, 1950])

    def test_clock_normalization_rejects_unsupported_unit_and_duplicate_id(self) -> None:
        normalizer = ClockNormalizer({})
        with self.assertRaises(UnsupportedInputError):
            normalize_event_stream(
                [{"event_id": "e1", "event_type": "cex_book", "venue": "x", "timestamp": 1, "timestamp_unit": "ns", "payload": {}}],
                normalizer,
            )
        with self.assertRaises(SchemaValidationError):
            normalize_event_stream(
                [
                    {"event_id": "dup", "event_type": "cex_book", "venue": "x", "timestamp_ms": 1, "payload": {}},
                    {"event_id": "dup", "event_type": "cex_book", "venue": "x", "timestamp_ms": 2, "payload": {}},
                ],
                normalizer,
            )


if __name__ == "__main__":
    unittest.main()
