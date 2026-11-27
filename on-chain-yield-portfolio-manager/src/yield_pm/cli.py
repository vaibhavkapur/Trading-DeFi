"""Command-line interface for the offline On-Chain Yield Portfolio Manager prototype."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from yield_pm.adapters import (
    SyntheticFixtureAdapter,
    generate_seeded_synthetic_markets,
    load_raw_venue_bundle,
    load_run_config,
    load_scenarios_fixture,
)
from yield_pm.allocator import compute_allocation
from yield_pm.engine import (
    YieldPortfolioEngine,
    collect_runtime_metadata,
    compare_against_reference_oracle,
)
from yield_pm.errors import YieldPMError
from yield_pm.models import (
    SCHEMA_VERSION,
    AllocationConstraints,
    AssetSpec,
    PortfolioBalance,
    RunConfig,
)
from yield_pm.validation import validate_markets_collection, validate_portfolio


def _project_root() -> Path:
    # src/yield_pm/cli.py -> project root
    return Path(__file__).resolve().parents[2]


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def cmd_validate(args: argparse.Namespace) -> int:
    fixture_path = Path(args.fixture)
    config_path = Path(args.config)
    config = load_run_config(config_path)
    adapter = SyntheticFixtureAdapter(fixture_path)
    portfolio = adapter.load_portfolio()
    markets = adapter.load_snapshots()
    validate_portfolio(portfolio)
    validate_markets_collection(markets, portfolio=portfolio, constraints=config.constraints, strict_oracle=True)
    result = {
        "status": "VALID",
        "fixture": str(fixture_path),
        "config_id": config.config_id,
        "portfolio_id": portfolio.portfolio_id,
        "total_portfolio_units": portfolio.total_units,
        "markets_validated": len(markets),
    }
    print(json.dumps(result, indent=2))
    return 0


def cmd_allocate(args: argparse.Namespace) -> int:
    config = load_run_config(Path(args.config))
    adapter = SyntheticFixtureAdapter(Path(args.fixture))
    portfolio = adapter.load_portfolio()
    markets = adapter.load_snapshots()
    engine = YieldPortfolioEngine(config)
    run_res = engine.run(portfolio=portfolio, markets=markets, scenarios=())
    payload = run_res.to_dict()
    if args.output:
        _write_json(Path(args.output), payload)
    print(json.dumps(payload, indent=2))
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    root = _project_root()
    reports_dir = Path(args.reports_dir) if args.reports_dir else root / "reports"
    config = load_run_config(Path(args.config) if args.config else root / "config" / "default.json")

    # 1. Hand-calculated reference baseline verification
    ref_adapter = SyntheticFixtureAdapter(root / "data" / "fixtures" / "reference_hand_calc.json")
    ref_meta = ref_adapter.load_metadata()
    ref_portfolio = ref_adapter.load_portfolio()
    ref_markets = ref_adapter.load_snapshots()
    ref_constraints = ref_adapter.load_embedded_constraints() or config.constraints
    ref_plan = compute_allocation(
        portfolio=ref_portfolio,
        markets=ref_markets,
        constraints=ref_constraints,
        horizon_days=int(ref_meta["horizon_days"]),
        compounding_periods_per_year=int(ref_meta["compounding_periods_per_year"]),
        strict_oracle=True,
    )
    ref_comparison = compare_against_reference_oracle(ref_plan, ref_meta["expected_oracle"])
    ref_report = {
        "runtime_metadata": collect_runtime_metadata(seed=config.seed),
        "fixture_id": ref_meta["fixture_id"],
        "comparison": ref_comparison,
        "allocation_plan": ref_plan.to_dict(),
    }
    _write_json(reports_dir / "reference_baseline_result.json", ref_report)

    # 2. Multi-protocol synthetic snapshot + stress scenarios + approval-bound paper proposal
    synth_adapter = SyntheticFixtureAdapter(root / "data" / "fixtures" / "synthetic_lending_markets.json")
    synth_portfolio = synth_adapter.load_portfolio()
    synth_markets = synth_adapter.load_snapshots()
    scenarios = load_scenarios_fixture(root / "data" / "fixtures" / "stress_scenarios.json")

    engine = YieldPortfolioEngine(config)
    run_res = engine.run(
        portfolio=synth_portfolio,
        markets=synth_markets,
        scenarios=scenarios,
        strict_oracle=True,
        stress_target_portfolio=True,
    )
    _write_json(reports_dir / "demo_run_output.json", run_res.to_dict())
    _write_json(reports_dir / "paper_proposal_latest.json", run_res.proposal.to_dict())

    # 3. Raw venue adapter bundle check
    raw_markets = load_raw_venue_bundle(root / "data" / "fixtures" / "raw_venue_payloads.json")
    raw_summary = {
        "runtime_metadata": collect_runtime_metadata(config=config),
        "normalized_markets_count": len(raw_markets),
        "markets": [
            {
                "market_id": m.market_id,
                "protocol_id": m.protocol_id,
                "supply_apr_bps": m.supply_apr_bps,
                "utilization_bps": m.utilization_bps,
                "entry_gas_units_quote": m.entry_gas_units_quote,
                "finality": m.chain.finality.value,
            }
            for m in raw_markets
        ],
    }
    _write_json(reports_dir / "raw_adapter_normalization.json", raw_summary)

    # Print concise operator summary
    summary = {
        "status": "OK",
        "reference_baseline_passed": ref_comparison["passed"],
        "run_id": run_res.run_id,
        "proposal_id": run_res.proposal.proposal_id,
        "proposal_status": run_res.proposal.status,
        "execution_mode": run_res.proposal.execution_mode,
        "portfolio_total_units": run_res.allocation_plan.total_portfolio_units,
        "deployed_units": run_res.allocation_plan.deployed_units,
        "target_idle_units": run_res.allocation_plan.target_idle_units,
        "conservation_delta_units": run_res.allocation_plan.conservation_delta_units,
        "portfolio_gross_apy_bps": run_res.allocation_plan.portfolio_gross_apy_bps,
        "portfolio_net_apy_bps": run_res.allocation_plan.portfolio_net_apy_bps,
        "stress_scenarios": [
            {
                "scenario_id": sr.scenario_id,
                "requested_units": sr.requested_redemption_units,
                "net_redeemed_units": sr.total_net_redeemed_units,
                "unredeemable_units": sr.total_unredeemable_units,
                "liquidity_coverage_bps": sr.liquidity_coverage_bps,
            }
            for sr in run_res.stress_reports
        ],
        "artifacts_written": [
            str(reports_dir / "reference_baseline_result.json"),
            str(reports_dir / "demo_run_output.json"),
            str(reports_dir / "paper_proposal_latest.json"),
            str(reports_dir / "raw_adapter_normalization.json"),
        ],
    }
    print(json.dumps(summary, indent=2))
    return 0


def cmd_benchmark(args: argparse.Namespace) -> int:
    root = _project_root()
    reports_dir = Path(args.reports_dir) if args.reports_dir else root / "reports"
    config = load_run_config(Path(args.config) if args.config else root / "config" / "default.json")
    seeds = [20260401, 20260402, 20260403]
    market_counts = [8, 25, 50]

    bench_rows: List[Dict[str, Any]] = []
    for n_markets in market_counts:
        for seed in seeds:
            markets = generate_seeded_synthetic_markets(seed=seed, num_markets=n_markets)
            portfolio = PortfolioBalance(
                portfolio_id=f"bench-{n_markets}m-seed-{seed}",
                base_asset=AssetSpec(
                    symbol="USDC",
                    decimals=6,
                    contract_address="0x0000000000000000000000000000000000000001",
                ),
                idle_units=5_000_000_000_000,  # 5M USDC
                positions=(),
                as_of_utc="2026-04-01T12:00:00Z",
            )
            t0 = time.perf_counter()
            run_a = YieldPortfolioEngine(config).run(portfolio=portfolio, markets=markets)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            run_b = YieldPortfolioEngine(config).run(portfolio=portfolio, markets=markets)
            deterministic = run_a.run_id == run_b.run_id and run_a.proposal.proposal_id == run_b.proposal.proposal_id
            bench_rows.append(
                {
                    "num_markets": n_markets,
                    "seed": seed,
                    "elapsed_ms": elapsed_ms,
                    "deterministic_replay": deterministic,
                    "run_id": run_a.run_id,
                    "conservation_delta_units": run_a.allocation_plan.conservation_delta_units,
                    "portfolio_net_apy_bps": run_a.allocation_plan.portfolio_net_apy_bps,
                    "deployed_units": run_a.allocation_plan.deployed_units,
                    "target_idle_units": run_a.allocation_plan.target_idle_units,
                }
            )

    payload = {
        "schema_version": SCHEMA_VERSION,
        "runtime_metadata": collect_runtime_metadata(config=config),
        "all_deterministic": all(r["deterministic_replay"] for r in bench_rows),
        "all_conserved": all(r["conservation_delta_units"] == 0 for r in bench_rows),
        "benchmarks": bench_rows,
    }
    _write_json(reports_dir / "benchmark_results.json", payload)
    print(json.dumps(payload, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yield-pm",
        description="On-Chain Yield Portfolio Manager (Offline Paper Research Prototype)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run full reference baseline, multi-market allocation, and stress demo")
    p_demo.add_argument("--config", help="Path to JSON run configuration")
    p_demo.add_argument("--reports-dir", help="Directory to write raw JSON outputs")
    p_demo.set_defaults(func=cmd_demo)

    p_val = sub.add_parser("validate", help="Validate fixture and configuration contracts")
    p_val.add_argument("--fixture", required=True, help="Path to lending market fixture JSON")
    p_val.add_argument("--config", required=True, help="Path to run configuration JSON")
    p_val.set_defaults(func=cmd_validate)

    p_alloc = sub.add_parser("allocate", help="Run constrained allocation and paper proposal generation")
    p_alloc.add_argument("--fixture", required=True, help="Path to lending market fixture JSON")
    p_alloc.add_argument("--config", required=True, help="Path to run configuration JSON")
    p_alloc.add_argument("--output", help="Optional output JSON path")
    p_alloc.set_defaults(func=cmd_allocate)

    p_bench = sub.add_parser("benchmark", help="Run deterministic reproducibility and latency benchmark")
    p_bench.add_argument("--config", help="Path to JSON run configuration")
    p_bench.add_argument("--reports-dir", help="Directory to write benchmark JSON")
    p_bench.set_defaults(func=cmd_benchmark)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except YieldPMError as exc:
        print(json.dumps({"status": "ERROR", "error": exc.to_dict()}, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
