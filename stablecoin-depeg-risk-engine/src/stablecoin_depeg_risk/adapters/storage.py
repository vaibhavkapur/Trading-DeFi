"""SQLite persistence and deterministic replay repository."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..models import (
    BacktestReport,
    RedemptionStressResult,
    RiskAlert,
    RiskIndicatorSnapshot,
    format_utc_timestamp,
)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    fixture_id TEXT NOT NULL,
    config_version TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    raw_payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS indicator_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    window_id TEXT NOT NULL,
    stablecoin TEXT NOT NULL,
    evaluation_timestamp TEXT NOT NULL,
    risk_regime TEXT NOT NULL,
    composite_risk_score REAL NOT NULL,
    payload_json TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    severity TEXT NOT NULL,
    stablecoin TEXT NOT NULL,
    source_timestamp TEXT NOT NULL,
    evaluation_timestamp TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);

CREATE TABLE IF NOT EXISTS stress_results (
    result_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    scenario_id TEXT NOT NULL,
    stablecoin TEXT NOT NULL,
    seed INTEGER NOT NULL,
    deterministic_depeg_bps REAL NOT NULL,
    payload_json TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);

CREATE TABLE IF NOT EXISTS backtest_reports (
    report_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    fixture_id TEXT NOT NULL,
    false_alert_rate REAL NOT NULL,
    payload_json TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);
"""


class RiskStorage:
    """SQLite repository for risk runs, snapshots, evidence-linked alerts, stress results, and replays."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def save_run(
        self,
        *,
        run_id: str,
        created_at: str,
        fixture_id: str,
        config_version: str,
        schema_version: str,
        metadata: Dict[str, Any],
        raw_payload: Dict[str, Any],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO runs
                (run_id, created_at, fixture_id, config_version, schema_version, metadata_json, raw_payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    created_at,
                    fixture_id,
                    config_version,
                    schema_version,
                    json.dumps(metadata, sort_keys=True),
                    json.dumps(raw_payload, sort_keys=True),
                ),
            )

    def save_snapshots(self, run_id: str, snapshots: List[RiskIndicatorSnapshot]) -> None:
        with self._connect() as conn:
            for snap in snapshots:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO indicator_snapshots
                    (snapshot_id, run_id, window_id, stablecoin, evaluation_timestamp, risk_regime, composite_risk_score, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snap.snapshot_id,
                        run_id,
                        snap.window_id,
                        snap.stablecoin,
                        format_utc_timestamp(snap.evaluation_timestamp),
                        snap.risk_regime.value,
                        snap.composite_risk_score,
                        json.dumps(snap.to_dict(), sort_keys=True),
                    ),
                )

    def save_alerts(self, run_id: str, alerts: List[RiskAlert]) -> None:
        with self._connect() as conn:
            for alert in alerts:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO alerts
                    (alert_id, run_id, rule_id, severity, stablecoin, source_timestamp, evaluation_timestamp, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        alert.alert_id,
                        run_id,
                        alert.rule_id,
                        alert.severity.value,
                        alert.stablecoin,
                        alert.source_timestamp,
                        alert.evaluation_timestamp,
                        json.dumps(alert.to_dict(), sort_keys=True),
                    ),
                )

    def save_stress_results(self, run_id: str, results: List[RedemptionStressResult]) -> None:
        with self._connect() as conn:
            for res in results:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO stress_results
                    (result_id, run_id, scenario_id, stablecoin, seed, deterministic_depeg_bps, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        res.result_id,
                        run_id,
                        res.scenario_id,
                        res.stablecoin,
                        res.seed,
                        res.deterministic_depeg_bps,
                        json.dumps(res.to_dict(), sort_keys=True),
                    ),
                )

    def save_backtest_report(self, run_id: str, report: BacktestReport) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO backtest_reports
                (report_id, run_id, fixture_id, false_alert_rate, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    report.report_id,
                    run_id,
                    report.fixture_id,
                    report.false_alert_rate,
                    json.dumps(report.to_dict(), sort_keys=True),
                ),
            )

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            return {
                "run_id": row["run_id"],
                "created_at": row["created_at"],
                "fixture_id": row["fixture_id"],
                "config_version": row["config_version"],
                "schema_version": row["schema_version"],
                "metadata": json.loads(row["metadata_json"]),
                "raw_payload": json.loads(row["raw_payload_json"]),
            }

    def list_runs(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, created_at, fixture_id, config_version, schema_version, metadata_json FROM runs ORDER BY created_at DESC"
            ).fetchall()
            return [
                {
                    "run_id": r["run_id"],
                    "created_at": r["created_at"],
                    "fixture_id": r["fixture_id"],
                    "config_version": r["config_version"],
                    "schema_version": r["schema_version"],
                    "metadata": json.loads(r["metadata_json"]),
                }
                for r in rows
            ]

    def get_snapshots(
        self, *, run_id: Optional[str] = None, stablecoin: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        query = "SELECT payload_json FROM indicator_snapshots WHERE 1=1"
        params: List[Any] = []
        if run_id:
            query += " AND run_id = ?"
            params.append(run_id)
        if stablecoin:
            query += " AND stablecoin = ?"
            params.append(stablecoin.upper())
        query += " ORDER BY evaluation_timestamp ASC, window_id ASC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]

    def get_alerts(
        self, *, run_id: Optional[str] = None, stablecoin: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        query = "SELECT payload_json FROM alerts WHERE 1=1"
        params: List[Any] = []
        if run_id:
            query += " AND run_id = ?"
            params.append(run_id)
        if stablecoin:
            query += " AND stablecoin = ?"
            params.append(stablecoin.upper())
        query += " ORDER BY evaluation_timestamp ASC, alert_id ASC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]

    def get_stress_results(self, *, run_id: Optional[str] = None) -> List[Dict[str, Any]]:
        query = "SELECT payload_json FROM stress_results"
        params: List[Any] = []
        if run_id:
            query += " WHERE run_id = ?"
            params.append(run_id)
        query += " ORDER BY scenario_id ASC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]

    def get_latest_backtest(self) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM backtest_reports ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            return json.loads(row["payload_json"]) if row is not None else None
