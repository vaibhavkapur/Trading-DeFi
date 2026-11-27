"""Event clock normalization and deterministic stream ordering.

Venues report timestamps on independent clocks (and occasionally in seconds,
milliseconds, or microseconds). ClockNormalizer converts all raw timestamps to
canonical integer milliseconds with configured per-venue skew offsets and orders
events deterministically by (canonical_timestamp_ms, sequence_no, event_id).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from cex_dex_sim.domain.models import NormalizedEvent
from cex_dex_sim.errors import SchemaValidationError, UnsupportedInputError

SUPPORTED_TIMESTAMP_UNITS = ("ms", "s", "us")
SUPPORTED_EVENT_TYPES = (
    "cex_book",
    "dex_pool",
    "gas_update",
    "intent",
    "chain_reorg",
    "block_tick",
)


def to_milliseconds(raw_timestamp: int, unit: str = "ms") -> int:
    """Convert an integer timestamp from s/ms/us into integer milliseconds."""
    if isinstance(raw_timestamp, bool) or not isinstance(raw_timestamp, int):
        raise SchemaValidationError(
            f"Timestamp must be an integer, got {type(raw_timestamp).__name__}",
            details={"raw_timestamp": raw_timestamp},
        )
    if raw_timestamp < 0:
        raise SchemaValidationError(
            f"Timestamp must be non-negative, got {raw_timestamp}",
            details={"raw_timestamp": raw_timestamp},
        )
    if unit == "ms":
        return raw_timestamp
    if unit == "s":
        return raw_timestamp * 1000
    if unit == "us":
        return raw_timestamp // 1000
    raise UnsupportedInputError(
        f"Unsupported timestamp_unit: {unit!r}",
        details={"timestamp_unit": unit, "supported": list(SUPPORTED_TIMESTAMP_UNITS)},
    )


class ClockNormalizer:
    """Applies per-venue clock offsets to map venue timestamps onto a single canonical clock."""

    def __init__(self, clock_offsets_ms: Mapping[str, int]) -> None:
        self._offsets: Dict[str, int] = {}
        for venue, offset in clock_offsets_ms.items():
            if isinstance(offset, bool) or not isinstance(offset, int):
                raise SchemaValidationError(
                    f"Clock offset for {venue!r} must be an integer in ms, got {offset!r}"
                )
            self._offsets[venue] = offset

    def offset_for(self, venue: str) -> int:
        return self._offsets.get(venue, 0)

    def normalize_timestamp(self, venue: str, raw_timestamp: int, unit: str = "ms") -> Tuple[int, int]:
        """Return (venue_timestamp_ms, canonical_timestamp_ms)."""
        venue_ms = to_milliseconds(raw_timestamp, unit=unit)
        canonical_ms = venue_ms + self.offset_for(venue)
        if canonical_ms < 0:
            raise SchemaValidationError(
                f"Normalized canonical timestamp is negative ({canonical_ms} ms) for venue {venue!r}",
                details={"venue": venue, "venue_ms": venue_ms, "offset_ms": self.offset_for(venue)},
            )
        return venue_ms, canonical_ms


def normalize_event_stream(
    raw_events: Iterable[Mapping[str, Any]],
    normalizer: ClockNormalizer,
) -> List[NormalizedEvent]:
    """Validate, normalize clocks, and deterministically sort raw fixture events."""
    normalized: List[NormalizedEvent] = []
    seen_ids = set()

    for idx, raw in enumerate(raw_events):
        if not isinstance(raw, Mapping):
            raise SchemaValidationError(f"Event at index {idx} must be a mapping")

        event_id = raw.get("event_id")
        event_type = raw.get("event_type")
        venue = raw.get("venue", "system")

        if not isinstance(event_id, str) or not event_id:
            raise SchemaValidationError(f"Event at index {idx} missing valid string event_id")
        if event_id in seen_ids:
            raise SchemaValidationError(f"Duplicate event_id detected: {event_id!r}")
        seen_ids.add(event_id)

        if event_type not in SUPPORTED_EVENT_TYPES:
            raise UnsupportedInputError(
                f"Unsupported event_type {event_type!r} in event {event_id!r}",
                details={"event_id": event_id, "event_type": event_type, "supported": list(SUPPORTED_EVENT_TYPES)},
            )

        if "timestamp" in raw:
            raw_ts = raw["timestamp"]
            unit = raw.get("timestamp_unit", "ms")
        elif "timestamp_ms" in raw:
            raw_ts = raw["timestamp_ms"]
            unit = "ms"
        else:
            raise SchemaValidationError(
                f"Event {event_id!r} must include 'timestamp_ms' or 'timestamp'",
                details={"event_id": event_id},
            )

        venue_ms, canonical_ms = normalizer.normalize_timestamp(str(venue), raw_ts, unit=str(unit))
        seq = raw.get("sequence_no", idx)
        if isinstance(seq, bool) or not isinstance(seq, int):
            raise SchemaValidationError(f"Event {event_id!r} sequence_no must be an integer")

        payload = raw.get("payload")
        if not isinstance(payload, dict):
            raise SchemaValidationError(f"Event {event_id!r} payload must be a JSON object")

        normalized.append(
            NormalizedEvent(
                canonical_timestamp_ms=canonical_ms,
                sequence_no=seq,
                event_id=event_id,
                event_type=str(event_type),
                venue=str(venue),
                venue_timestamp_ms=venue_ms,
                payload=dict(payload),
            )
        )

    normalized.sort(key=lambda e: (e.canonical_timestamp_ms, e.sequence_no, e.event_id))
    return normalized
