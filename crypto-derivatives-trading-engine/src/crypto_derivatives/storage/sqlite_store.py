"""SQLite event-sourced audit store with deterministic replay verification."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from ..adapters.venue import parse_domain_event
from ..domain.config import EngineConfig
from ..domain.engine import PerpetualEngine
from ..domain.errors import DomainError
from ..domain.models import ContractSpec, SimulationResult
from ..domain.precision import canonical_json

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS simulation_runs (
    run_id TEXT PRIMARY KEY,
    scenario_id TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    config_json TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    state_hash TEXT NOT NULL,
    ledger_hash TEXT NOT NULL,
    result_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_contracts (
    run_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    PRIMARY KEY (run_id, symbol),
    FOREIGN KEY (run_id) REFERENCES simulation_runs(run_id)
);

CREATE TABLE IF NOT EXISTS run_events (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (run_id, seq),
    FOREIGN KEY (run_id) REFERENCES simulation_runs(run_id)
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    run_id TEXT NOT NULL,
    sequence_no INTEGER NOT NULL,
    entry_id TEXT NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    account_id TEXT NOT NULL,
    symbol TEXT,
    entry_type TEXT NOT NULL,
    amount TEXT NOT NULL,
    balance_after TEXT NOT NULL,
    event_id TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    PRIMARY KEY (run_id, sequence_no),
    FOREIGN KEY (run_id) REFERENCES simulation_runs(run_id)
);
"""


class SQLiteAuditStore:
    """Persists simulation inputs, immutable ledger entries, and supports deterministic replay."""

    def __init__(self, db_path: Union[str, Path] = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SQLiteAuditStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def save_run(
        self,
        engine: PerpetualEngine,
        result: SimulationResult,
        *,
        scenario_id: str = "unnamed",
    ) -> str:
        """Persist a completed simulation run, its contracts, raw event log, and ledger entries."""
        q_dec = engine.config.precision.quote_decimals
        with self._conn:
            self._conn.execute("DELETE FROM ledger_entries WHERE run_id = ?", (result.run_id,))
            self._conn.execute("DELETE FROM run_events WHERE run_id = ?", (result.run_id,))
            self._conn.execute("DELETE FROM run_contracts WHERE run_id = ?", (result.run_id,))
            self._conn.execute("DELETE FROM simulation_runs WHERE run_id = ?", (result.run_id,))

            self._conn.execute(
                """
                INSERT INTO simulation_runs (
                    run_id, scenario_id, engine_version, schema_version,
                    config_json, config_hash, input_hash, state_hash, ledger_hash, result_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.run_id,
                    scenario_id,
                    result.engine_version,
                    result.schema_version,
                    canonical_json(engine.config.to_dict()),
                    result.config_hash,
                    result.input_hash,
                    result.state_hash,
                    result.ledger_hash,
                    canonical_json(result.to_dict()),
                ),
            )

            for symbol in sorted(engine.contracts.keys()):
                self._conn.execute(
                    "INSERT INTO run_contracts (run_id, symbol, spec_json) VALUES (?, ?, ?)",
                    (result.run_id, symbol, canonical_json(engine.contracts[symbol].to_dict())),
                )

            for seq, evt in enumerate(engine.event_log, start=1):
                self._conn.execute(
                    """
                    INSERT INTO run_events (run_id, seq, event_id, event_type, timestamp_ms, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        result.run_id,
                        seq,
                        evt["event_id"],
                        evt["event_type"],
                        evt["timestamp_ms"],
                        canonical_json(evt),
                    ),
                )

            for entry in engine.ledger:
                e_dict = entry.to_dict(q_dec)
                self._conn.execute(
                    """
                    INSERT INTO ledger_entries (
                        run_id, sequence_no, entry_id, timestamp_ms, account_id,
                        symbol, entry_type, amount, balance_after, event_id, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        result.run_id,
                        entry.sequence_no,
                        entry.entry_id,
                        entry.timestamp_ms,
                        entry.account_id,
                        entry.symbol,
                        entry.entry_type.value,
                        e_dict["amount"],
                        e_dict["balance_after"],
                        entry.event_id,
                        canonical_json(entry.metadata),
                    ),
                )
        return result.run_id

    def list_runs(self) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT run_id, scenario_id, engine_version, config_hash, input_hash, state_hash, ledger_hash FROM simulation_runs ORDER BY run_id"
        ).fetchall()
        return [dict(r) for r in rows]

    def load_run_record(self, run_id: str) -> Dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM simulation_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            raise DomainError(
                f"Simulation run '{run_id}' not found in SQLite store",
                code="ERR_RUN_NOT_FOUND",
                context={"run_id": run_id, "db_path": self.db_path},
            )
        return dict(row)

    def load_ledger(self, run_id: str) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM ledger_entries WHERE run_id = ? ORDER BY sequence_no ASC",
            (run_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def replay_run(
        self,
        run_id: str,
        *,
        override_config: Optional[EngineConfig] = None,
    ) -> Tuple[SimulationResult, bool]:
        """Deterministically replay a persisted run and verify exact state/ledger hash equality."""
        record = self.load_run_record(run_id)
        config = override_config or EngineConfig.from_dict(json.loads(record["config_json"]))
        engine = PerpetualEngine(config)

        contract_rows = self._conn.execute(
            "SELECT spec_json FROM run_contracts WHERE run_id = ? ORDER BY symbol ASC",
            (run_id,),
        ).fetchall()
        for row in contract_rows:
            engine.register_contract(ContractSpec.from_dict(json.loads(row["spec_json"])))

        event_rows = self._conn.execute(
            "SELECT payload_json FROM run_events WHERE run_id = ? ORDER BY seq ASC",
            (run_id,),
        ).fetchall()
        for row in event_rows:
            event = parse_domain_event(json.loads(row["payload_json"]))
            engine.process_event(event)

        replayed = engine.build_result(input_hash=record["input_hash"])
        exact_match = (
            replayed.state_hash == record["state_hash"]
            and replayed.ledger_hash == record["ledger_hash"]
            and replayed.run_id == record["run_id"]
        )
        return replayed, exact_match
