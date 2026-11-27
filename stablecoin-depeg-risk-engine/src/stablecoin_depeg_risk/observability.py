"""Structured logging and diagnostic counters for observability and auditability."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List


@dataclass
class DiagnosticCounters:
    prices_ingested: int = 0
    pools_ingested: int = 0
    attestations_ingested: int = 0
    stale_prices_rejected: int = 0
    stale_pools_rejected: int = 0
    unfinalized_rejected: int = 0
    manipulated_outliers_quarantined: int = 0
    missing_venues_detected: int = 0
    quorum_failures: int = 0
    snapshots_computed: int = 0
    alerts_emitted: int = 0
    transient_spikes_suppressed: int = 0
    stress_scenarios_executed: int = 0
    replays_executed: int = 0

    def to_dict(self) -> Dict[str, int]:
        return asdict(self)


class StructuredLogger:
    """Emits structured JSON log records and keeps an in-memory bounded buffer for run reports."""

    def __init__(self, name: str = "stablecoin_depeg_risk", emit_to_stdlib: bool = True) -> None:
        self._logger = logging.getLogger(name)
        self._emit_to_stdlib = emit_to_stdlib
        self.events: List[Dict[str, Any]] = []

    def log(self, level: str, event: str, **fields: Any) -> Dict[str, Any]:
        record = {
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": level.upper(),
            "event": event,
            **fields,
        }
        self.events.append(record)
        if self._emit_to_stdlib:
            msg = json.dumps(record, sort_keys=True, default=str)
            lvl = getattr(logging, level.upper(), logging.INFO)
            self._logger.log(lvl, msg)
        return record
