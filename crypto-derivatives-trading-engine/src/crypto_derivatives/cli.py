"""Structured JSON logging and CLI entry point for offline simulations and replay."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .adapters.venue import FixtureScenarioAdapter
from .domain.config import EngineConfig, load_config
from .domain.engine import PerpetualEngine
from .domain.errors import DomainError
from .storage.sqlite_store import SQLiteAuditStore


class JsonLogFormatter(logging.Formatter):
    """Structured JSON formatter for diagnostic audit logs."""

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        return json.dumps(payload, sort_keys=True)


def configure_logging(level: str = "WARNING") -> None:
    root = logging.getLogger("crypto_derivatives")
    root.setLevel(getattr(logging, level.upper(), logging.WARNING))
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonLogFormatter())
        root.addHandler(handler)


def run_fixture_simulation(
    fixture_path: Path,
    config_path: Optional[Path] = None,
    sqlite_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Run a fixture scenario end-to-end, optionally persisting and replaying via SQLite."""
    config = load_config(config_path) if config_path is not None else EngineConfig()
    adapter = FixtureScenarioAdapter(fixture_path)
    engine = PerpetualEngine(config)

    for spec in adapter.load_contracts():
        engine.register_contract(spec)
    for event in adapter.load_events():
        engine.process_event(event)

    result = engine.build_result(input_hash=adapter.bundle.input_hash)
    output = result.to_dict()
    output["scenario_id"] = adapter.bundle.scenario_id

    db_target = sqlite_path or config.simulation.sqlite_path
    with SQLiteAuditStore(db_target) as store:
        store.save_run(engine, result, scenario_id=adapter.bundle.scenario_id)
        replayed, exact_match = store.replay_run(result.run_id)
        output["replay_verified"] = exact_match
        output["replay_state_hash"] = replayed.state_hash

    return output


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cdte-sim",
        description="Crypto Derivatives Trading Engine — offline linear perpetual simulator",
    )
    parser.add_argument("--log-level", default="WARNING", help="Logging level (DEBUG, INFO, WARNING, ERROR)")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Run a JSON scenario fixture")
    run_p.add_argument("--fixture", required=True, help="Path to scenario JSON fixture")
    run_p.add_argument("--config", default=None, help="Path to EngineConfig JSON file")
    run_p.add_argument("--sqlite", default=None, help="SQLite DB path (defaults to config value)")
    run_p.add_argument("--output", default=None, help="Optional output JSON report path")

    replay_p = sub.add_parser("replay", help="Replay a persisted run from SQLite")
    replay_p.add_argument("--sqlite", required=True, help="Path to SQLite audit database")
    replay_p.add_argument("--run-id", required=True, help="Run ID to replay")

    args = parser.parse_args(argv)
    configure_logging(args.log_level)

    try:
        if args.command == "run":
            out = run_fixture_simulation(
                fixture_path=Path(args.fixture),
                config_path=Path(args.config) if args.config else None,
                sqlite_path=args.sqlite,
            )
            text = json.dumps(out, indent=2, sort_keys=True)
            if args.output:
                Path(args.output).parent.mkdir(parents=True, exist_ok=True)
                Path(args.output).write_text(text + "\n", encoding="utf-8")
            else:
                print(text)
            return 0

        if args.command == "replay":
            with SQLiteAuditStore(args.sqlite) as store:
                replayed, matched = store.replay_run(args.run_id)
                payload = {
                    "run_id": replayed.run_id,
                    "replay_verified": matched,
                    "state_hash": replayed.state_hash,
                    "ledger_hash": replayed.ledger_hash,
                }
                print(json.dumps(payload, indent=2, sort_keys=True))
                return 0 if matched else 2
    except DomainError as exc:
        print(json.dumps({"error": exc.to_dict()}, indent=2, sort_keys=True), file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
