"""Command-line interface for the CEX-DEX Execution Simulator."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from cex_dex_sim.adapters.file_adapter import (
    load_config,
    load_scenario_fixture,
    run_fixture_file,
    write_json_report,
)
from cex_dex_sim.adapters.mock_stochastic import run_stochastic_sensitivity
from cex_dex_sim.engine.analytics import compare_simulation_runs
from cex_dex_sim.errors import SimError


def _cmd_run(args: argparse.Namespace) -> int:
    result = run_fixture_file(args.fixture, args.config, seed_override=args.seed)
    payload = result.to_dict()
    if args.output:
        write_json_report(payload, args.output)
    if args.quiet:
        print(json.dumps(payload["summary"], indent=2, sort_keys=True))
    else:
        print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    results = [run_fixture_file(fx, args.config) for fx in args.fixtures]
    comp = compare_simulation_runs(results)
    if args.output:
        write_json_report(comp, args.output)
    print(json.dumps(comp, indent=2, sort_keys=True))
    return 0


def _cmd_stochastic(args: argparse.Namespace) -> int:
    cfg, cfg_sha = load_config(args.config)
    scenario = load_scenario_fixture(args.fixture)
    report = run_stochastic_sensitivity(scenario, cfg, config_sha256=cfg_sha)
    if args.output:
        write_json_report(report, args.output)
    print(json.dumps(report["aggregate"], indent=2, sort_keys=True))
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    cfg, cfg_sha = load_config(args.config)
    scenario = load_scenario_fixture(args.fixture)
    print(
        json.dumps(
            {
                "valid": True,
                "config_id": cfg.config_id,
                "config_sha256": cfg_sha,
                "scenario_id": scenario.scenario_id,
                "input_sha256": scenario.input_sha256,
                "event_count": len(scenario.events),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cex-dex-sim",
        description="Offline discrete-event CEX-DEX execution and settlement risk simulator.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run a single scenario fixture and output JSON report.")
    p_run.add_argument("--fixture", required=True, help="Path to scenario JSON fixture.")
    p_run.add_argument("--config", required=True, help="Path to simulation config JSON.")
    p_run.add_argument("--output", help="Optional destination path for full JSON report.")
    p_run.add_argument("--seed", type=int, default=None, help="Optional seed override.")
    p_run.add_argument("--quiet", action="store_true", help="Print only summary JSON to stdout.")
    p_run.set_defaults(func=_cmd_run)

    p_cmp = sub.add_parser("compare", help="Run multiple fixtures and compare timing, exposure, and shortfall.")
    p_cmp.add_argument("--fixtures", nargs="+", required=True, help="Paths to scenario JSON fixtures.")
    p_cmp.add_argument("--config", required=True, help="Path to simulation config JSON.")
    p_cmp.add_argument("--output", help="Optional destination path for comparison JSON.")
    p_cmp.set_defaults(func=_cmd_compare)

    p_sto = sub.add_parser("stochastic", help="Run fixed-seed stochastic sensitivity trials.")
    p_sto.add_argument("--fixture", required=True, help="Base scenario JSON fixture.")
    p_sto.add_argument("--config", required=True, help="Stochastic simulation config JSON.")
    p_sto.add_argument("--output", help="Optional destination path for stochastic report JSON.")
    p_sto.set_defaults(func=_cmd_stochastic)

    p_val = sub.add_parser("validate", help="Validate config and scenario fixture schemas without executing.")
    p_val.add_argument("--fixture", required=True, help="Path to scenario JSON fixture.")
    p_val.add_argument("--config", required=True, help="Path to simulation config JSON.")
    p_val.set_defaults(func=_cmd_validate)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SimError as exc:
        print(json.dumps({"error": exc.to_dict()}, indent=2, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
