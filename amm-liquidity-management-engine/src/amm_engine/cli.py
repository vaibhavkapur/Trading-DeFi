"""Command-line interface for running simulations, comparing policies, and verifying replays."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import List, Optional

from .adapters.json_fixture import JsonFixtureAdapter, parse_cost_model, parse_policy_config
from .engine import compare_policies, run_simulation
from .errors import AMMConfigError, AMMEngineError
from .reporting import format_policy_comparison_table, write_comparison_report


def _load_config_file(path: Path) -> dict:
    if not path.exists():
        raise AMMConfigError(
            f"Configuration file not found: {path}",
            code="MISSING_CONFIG_FILE",
            details={"path": str(path)},
        )
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AMMConfigError(
            f"Malformed JSON in configuration file {path}: {exc}",
            code="MALFORMED_CONFIG_JSON",
            details={"path": str(path)},
        ) from exc


def _cmd_validate(args: argparse.Namespace) -> int:
    adapter = JsonFixtureAdapter()
    bundle = adapter.load_scenario(args.fixture)
    from .validation import validate_cost_model, validate_pool_config, validate_swap_sequence, validate_tick_range

    validate_pool_config(bundle.pool_config)
    validate_tick_range(bundle.initial_range, bundle.pool_config.tick_spacing)
    validate_cost_model(bundle.cost_model)
    validate_swap_sequence(bundle.swaps, require_finalized=bundle.pool_config.require_finalized)
    print(
        json.dumps(
            {
                "status": "valid",
                "scenario_id": bundle.scenario_id,
                "pool_id": bundle.pool_config.pool_id,
                "swap_count": len(bundle.swaps),
            },
            indent=2,
        )
    )
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    cfg = _load_config_file(Path(args.config))
    fixture_path = Path(args.fixture) if args.fixture else (Path(args.config).parent.parent / cfg["fixture_path"])
    adapter = JsonFixtureAdapter()
    bundle = adapter.load_scenario(str(fixture_path))

    policies = [parse_policy_config(p) for p in cfg.get("policies", [])]
    cost_model = parse_cost_model(cfg.get("cost_model")) if "cost_model" in cfg else bundle.cost_model

    results = compare_policies(
        bundle.pool_config,
        policies,
        bundle.swaps,
        initial_range=bundle.initial_range,
        initial_liquidity=bundle.initial_liquidity,
        initial_amount0=bundle.initial_amount0,
        initial_amount1=bundle.initial_amount1,
        cost_model=cost_model,
    )

    print(format_policy_comparison_table(results))
    if args.output:
        write_comparison_report(
            Path(args.output),
            results,
            scenario_id=bundle.scenario_id,
            config_metadata={"config_path": str(args.config), "fixture_path": str(fixture_path)},
            include_snapshots=args.include_snapshots,
        )
        print(f"\nWrote machine-readable report to {args.output}")
    return 0


def _cmd_verify_replay(args: argparse.Namespace) -> int:
    cfg = _load_config_file(Path(args.config))
    fixture_path = Path(args.fixture) if args.fixture else (Path(args.config).parent.parent / cfg["fixture_path"])
    adapter = JsonFixtureAdapter()
    bundle = adapter.load_scenario(str(fixture_path))
    policies = [parse_policy_config(p) for p in cfg.get("policies", [])]
    cost_model = parse_cost_model(cfg.get("cost_model")) if "cost_model" in cfg else bundle.cost_model

    run1 = compare_policies(
        bundle.pool_config,
        policies,
        bundle.swaps,
        initial_range=bundle.initial_range,
        initial_liquidity=bundle.initial_liquidity,
        initial_amount0=bundle.initial_amount0,
        initial_amount1=bundle.initial_amount1,
        cost_model=cost_model,
    )
    run2 = compare_policies(
        bundle.pool_config,
        policies,
        bundle.swaps,
        initial_range=bundle.initial_range,
        initial_liquidity=bundle.initial_liquidity,
        initial_amount0=bundle.initial_amount0,
        initial_amount1=bundle.initial_amount1,
        cost_model=cost_model,
    )

    mismatches = []
    for r1, r2 in zip(run1, run2):
        if r1.to_dict(include_snapshots=True) != r2.to_dict(include_snapshots=True):
            mismatches.append(r1.policy_config.name)

    if mismatches:
        print(json.dumps({"status": "mismatch", "policies": mismatches}), file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "status": "deterministic_match",
                "scenario_id": bundle.scenario_id,
                "run_ids": {r.policy_config.name: r.run_id for r in run1},
            },
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="amm-engine",
        description="Concentrated-Liquidity AMM Simulation and Policy Evaluation Engine",
    )
    parser.add_argument("--log-level", default="WARNING", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate a scenario fixture against canonical data contracts")
    p_val.add_argument("--fixture", required=True, help="Path to JSON scenario fixture")
    p_val.set_defaults(func=_cmd_validate)

    p_cmp = sub.add_parser("compare", help="Compare range policies against a scenario fixture")
    p_cmp.add_argument("--config", required=True, help="Path to simulation JSON config")
    p_cmp.add_argument("--fixture", help="Optional override path to scenario fixture JSON")
    p_cmp.add_argument("--output", help="Optional output path for machine-readable JSON report")
    p_cmp.add_argument("--include-snapshots", action="store_true", help="Include per-step snapshots in JSON")
    p_cmp.set_defaults(func=_cmd_compare)

    p_rep = sub.add_parser("verify-replay", help="Run scenario twice and verify bit-exact deterministic replay")
    p_rep.add_argument("--config", required=True, help="Path to simulation JSON config")
    p_rep.add_argument("--fixture", help="Optional override path to scenario fixture JSON")
    p_rep.set_defaults(func=_cmd_verify_replay)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(message)s")
    try:
        return args.func(args)
    except AMMEngineError as exc:
        print(json.dumps(exc.to_dict(), indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
