"""Command-line interface for Stablecoin Depeg Risk Engine."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .adapters.dataframe import export_snapshots_csv
from .adapters.fixtures import load_json_fixture
from .adapters.storage import RiskStorage
from .api.app import active_api_backend, create_stdlib_http_server
from .api.dashboard import render_dashboard_html
from .config import load_alert_rules, load_engine_config
from .models import ContractValidationError
from .service import RiskEngineService, capture_runtime_metadata


def _project_root() -> Path:
    # src/stablecoin_depeg_risk/cli.py -> project root
    return Path(__file__).resolve().parents[2]


def run_full_demo(
    *,
    config_path: Path,
    rules_path: Path,
    fixtures_dir: Path,
    reports_dir: Path,
    db_path: Path,
) -> Dict[str, Any]:
    """Execute reproducible end-to-end demo across all fixtures and write versioned reports."""
    config = load_engine_config(config_path)
    rules = load_alert_rules(rules_path)
    storage = RiskStorage(db_path)
    service = RiskEngineService(config, rules, storage=storage, emit_logs=False)

    # 1. Reference baseline comparison against hand-calculated oracle
    ref_fixture = load_json_fixture(fixtures_dir / "reference_minimal.json")
    ref_expected = load_json_fixture(fixtures_dir / "reference_expected.json")
    ref_run_id, ref_snap, _, _ = service.evaluate_single_window(
        ref_fixture, stablecoin="USDC", window_id="reference_minimal", persist=True
    )
    baseline_diffs: Dict[str, Any] = {}
    ref_dict = ref_snap.to_dict()
    tolerances = ref_expected["tolerance"]
    all_within_tolerance = True
    for field_name, exp_val in ref_expected["expected"].items():
        actual_val = ref_dict.get(field_name)
        if isinstance(exp_val, float):
            tol = (
                tolerances["price_usd"]
                if "price" in field_name
                else tolerances["bps"]
                if "bps" in field_name
                else tolerances["usd"]
                if "depth_usd" in field_name
                else tolerances["score"]
                if "score" in field_name
                else tolerances["ratio"]
            )
            diff = abs(float(actual_val) - exp_val)
            ok = diff <= tol
            if not ok:
                all_within_tolerance = False
            baseline_diffs[field_name] = {
                "expected": exp_val,
                "actual": actual_val,
                "abs_diff": round(diff, 9),
                "tolerance": tol,
                "within_tolerance": ok,
            }
        else:
            ok = actual_val == exp_val
            if not ok:
                all_within_tolerance = False
            baseline_diffs[field_name] = {
                "expected": exp_val,
                "actual": actual_val,
                "within_tolerance": ok,
            }

    # 2. Integration scenario: temporary spike vs sustained deviation
    spike_fixture = load_json_fixture(fixtures_dir / "spike_vs_sustained.json")
    timeline_run_id, timeline_snaps, timeline_alerts, timeline_suppressed = service.evaluate_timeline(
        spike_fixture, stablecoin="USDC", persist=True
    )

    # 3. Deterministic SQLite replay check
    replay_result = service.replay_run(timeline_run_id)

    # 4. Redemption & contagion stress suite (including extreme boundary)
    stress_fixture = load_json_fixture(fixtures_dir / "synthetic_redemption_stress.json")
    stress_results = service.run_stress_suite(stress_fixture, run_id=timeline_run_id, persist=True)

    # 5. Labelled alert backtest (false-alert rate report)
    backtest_fixture = load_json_fixture(fixtures_dir / "labelled_backtest.json")
    backtest_report = service.run_backtest(
        backtest_fixture, stablecoin="USDC", run_id=timeline_run_id, persist=True
    )

    # Write versioned machine-readable raw artifacts into reports/
    reports_dir.mkdir(parents=True, exist_ok=True)
    runtime_meta = capture_runtime_metadata(config)
    runtime_meta["api_backend"] = active_api_backend()

    csv_backend = export_snapshots_csv(timeline_snaps, reports_dir / "indicators_timeline.csv")

    (reports_dir / "baseline_comparison.json").write_text(
        json.dumps(
            {
                "schema_version": config.schema_version,
                "config_version": config.config_version,
                "reference_run_id": ref_run_id,
                "all_within_tolerance": all_within_tolerance,
                "comparisons": baseline_diffs,
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    (reports_dir / "indicators_output.json").write_text(
        json.dumps(
            {
                "schema_version": config.schema_version,
                "run_id": timeline_run_id,
                "tabular_export_backend": csv_backend,
                "snapshots": [s.to_dict() for s in timeline_snaps],
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    (reports_dir / "alerts_output.json").write_text(
        json.dumps(
            {
                "schema_version": config.schema_version,
                "run_id": timeline_run_id,
                "emitted_alerts": [a.to_dict() for a in timeline_alerts],
                "suppressed_transient_events": [s.to_dict() for s in timeline_suppressed],
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    (reports_dir / "stress_results.json").write_text(
        json.dumps(
            {
                "schema_version": config.schema_version,
                "run_id": timeline_run_id,
                "seed": config.seed,
                "results": [r.to_dict() for r in stress_results],
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    (reports_dir / "backtest_report.json").write_text(
        json.dumps(
            {
                "schema_version": config.schema_version,
                "run_id": timeline_run_id,
                "report": backtest_report.to_dict(),
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    summary = {
        "schema_version": config.schema_version,
        "config_version": config.config_version,
        "reference_run_id": ref_run_id,
        "timeline_run_id": timeline_run_id,
        "baseline_within_tolerance": all_within_tolerance,
        "replay_exact_match": replay_result["exact_match"],
        "timeline_windows": len(timeline_snaps),
        "alerts_emitted": len(timeline_alerts),
        "transient_spikes_suppressed": len(timeline_suppressed),
        "stress_scenarios_count": len(stress_results),
        "backtest_false_alert_rate": backtest_report.false_alert_rate,
        "backtest_precision": backtest_report.precision,
        "backtest_recall": backtest_report.recall,
        "diagnostic_counters": service.counters.to_dict(),
        "runtime_metadata": runtime_meta,
    }
    (reports_dir / "demo_run_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8"
    )

    dashboard_html = render_dashboard_html(
        snapshots=[s.to_dict() for s in timeline_snaps],
        alerts=[a.to_dict() for a in timeline_alerts],
        stress_results=[r.to_dict() for r in stress_results],
        backtest_report=backtest_report.to_dict(),
        metadata=summary,
    )
    (reports_dir / "dashboard.html").write_text(dashboard_html, encoding="utf-8")
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    root = _project_root()
    parser = argparse.ArgumentParser(
        prog="depeg-risk",
        description="Stablecoin Depeg Risk Engine CLI (offline simulation & research prototype).",
    )
    parser.add_argument(
        "--config", type=Path, default=root / "config" / "default_config.json", help="Engine config JSON."
    )
    parser.add_argument(
        "--rules", type=Path, default=root / "config" / "alert_rules.json", help="Alert rules JSON."
    )
    parser.add_argument(
        "--db", type=Path, default=root / "reports" / "risk_engine.sqlite", help="SQLite DB path."
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run full reproducible offline demo and generate reports.")
    p_demo.add_argument("--fixtures-dir", type=Path, default=root / "data" / "fixtures")
    p_demo.add_argument("--reports-dir", type=Path, default=root / "reports")

    p_val = sub.add_parser("validate-config", help="Validate engine config and alert rules.")
    p_val.set_defaults(validate_only=True)

    p_bt = sub.add_parser("backtest", help="Run labelled fixture alert backtest.")
    p_bt.add_argument("--fixture", type=Path, default=root / "data" / "fixtures" / "labelled_backtest.json")

    p_replay = sub.add_parser("replay", help="Replay a persisted run_id from SQLite and verify determinism.")
    p_replay.add_argument("--run-id", required=True)

    p_serve = sub.add_parser("serve", help="Start local HTTP REST API & evidence-linked dashboard.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)

    args = parser.parse_args(argv)

    try:
        if args.command == "validate-config":
            cfg = load_engine_config(args.config)
            rules = load_alert_rules(args.rules)
            print(
                json.dumps(
                    {
                        "status": "valid",
                        "config_version": cfg.config_version,
                        "stablecoins": sorted(cfg.stablecoins.keys()),
                        "alert_rules": len(rules),
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "demo":
            summary = run_full_demo(
                config_path=args.config,
                rules_path=args.rules,
                fixtures_dir=args.fixtures_dir,
                reports_dir=args.reports_dir,
                db_path=args.db,
            )
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0

        if args.command == "backtest":
            cfg = load_engine_config(args.config)
            rules = load_alert_rules(args.rules)
            service = RiskEngineService(cfg, rules, storage=RiskStorage(args.db))
            fixture = load_json_fixture(args.fixture)
            report = service.run_backtest(fixture)
            print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
            return 0

        if args.command == "replay":
            cfg = load_engine_config(args.config)
            rules = load_alert_rules(args.rules)
            service = RiskEngineService(cfg, rules, storage=RiskStorage(args.db))
            result = service.replay_run(args.run_id)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["exact_match"] else 2

        if args.command == "serve":
            cfg = load_engine_config(args.config)
            storage = RiskStorage(args.db)
            server = create_stdlib_http_server(
                storage,
                host=args.host,
                port=args.port,
                runtime_metadata=capture_runtime_metadata(cfg),
            )
            print(f"Serving Stablecoin Depeg Risk Engine on http://{args.host}:{args.port} (Ctrl+C to stop)")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                server.shutdown()
            return 0

    except ContractValidationError as exc:
        print(json.dumps({"error": exc.to_dict()}, indent=2), file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
