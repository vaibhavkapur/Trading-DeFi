#!/usr/bin/env python3
"""Generate versioned machine-readable baseline, integration, benchmark, and acceptance reports."""

from __future__ import annotations

import json
import platform
import sys
import time
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from crypto_derivatives import SCHEMA_VERSION, __version__  # noqa: E402
from crypto_derivatives.adapters.venue import FixtureScenarioAdapter  # noqa: E402
from crypto_derivatives.cli import run_fixture_simulation  # noqa: E402
from crypto_derivatives.domain.config import load_config  # noqa: E402
from crypto_derivatives.domain.engine import PerpetualEngine  # noqa: E402
from crypto_derivatives.oracle import (  # noqa: E402
    compare_with_tolerance,
    oracle_evaluate_margin,
    oracle_funding_cashflow,
    oracle_liquidation_price_single_position,
)
from crypto_derivatives.scenarios import generate_stochastic_jump_scenario  # noqa: E402
from crypto_derivatives.storage.sqlite_store import SQLiteAuditStore  # noqa: E402


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def generate_reference_baseline(reports_dir: Path, config_path: Path) -> Dict[str, Any]:
    fixture = PROJECT_ROOT / "data" / "fixtures" / "reference_hand_calc.json"
    out = run_fixture_simulation(fixture, config_path=config_path, sqlite_path=":memory:")

    # Cross-verify against independent reference oracle
    alice_funding_oracle = oracle_funding_cashflow(Decimal("1"), Decimal("1"), Decimal("52000.00"), Decimal("0.0001"))
    bob_funding_oracle = oracle_funding_cashflow(Decimal("-1"), Decimal("1"), Decimal("52000.00"), Decimal("0.0001"))
    alice_margin_oracle = oracle_evaluate_margin(
        wallet_balance=Decimal("9969.80000000"),
        size=Decimal("1"),
        multiplier=Decimal("1"),
        entry_price=Decimal("50000.00"),
        mark_price=Decimal("52000.00"),
        imr=Decimal("0.10"),
        mmr=Decimal("0.05"),
    )
    bob_margin_oracle = oracle_evaluate_margin(
        wallet_balance=Decimal("9995.20000000"),
        size=Decimal("-1"),
        multiplier=Decimal("1"),
        entry_price=Decimal("50000.00"),
        mark_price=Decimal("52000.00"),
        imr=Decimal("0.10"),
        mmr=Decimal("0.05"),
    )
    actual_metrics = {
        "alice_equity": Decimal(out["accounts"]["acct_alice"]["equity"]),
        "alice_upnl": Decimal(out["accounts"]["acct_alice"]["unrealized_pnl"]),
        "alice_mm": Decimal(out["accounts"]["acct_alice"]["maintenance_margin_required"]),
        "bob_equity": Decimal(out["accounts"]["acct_bob"]["equity"]),
        "bob_upnl": Decimal(out["accounts"]["acct_bob"]["unrealized_pnl"]),
        "net_funding": Decimal(out["reconciliation"]["net_funding_across_accounts"]),
    }
    expected_oracle = {
        "alice_equity": alice_margin_oracle.equity,
        "alice_upnl": alice_margin_oracle.unrealized_pnl,
        "alice_mm": alice_margin_oracle.maintenance_margin,
        "bob_equity": bob_margin_oracle.equity,
        "bob_upnl": bob_margin_oracle.unrealized_pnl,
        "net_funding": alice_funding_oracle + bob_funding_oracle,
    }
    matched, discrepancies = compare_with_tolerance(actual_metrics, expected_oracle, Decimal("0.00000000"))

    report = {
        "report_type": "reference_baseline",
        "data_provenance": "synthetic_hand_calculated_fixture",
        "oracle_comparison": {
            "tolerance": "0.00000000",
            "passed": matched,
            "discrepancies": discrepancies,
            "alice_funding_oracle": str(alice_funding_oracle),
            "bob_funding_oracle": str(bob_funding_oracle),
        },
        "simulation": out,
    }
    _write_json(reports_dir / "reference_baseline.json", report)
    return report


def generate_integration_and_boundary_reports(reports_dir: Path, config_path: Path) -> Dict[str, Any]:
    int_fixture = PROJECT_ROOT / "data" / "fixtures" / "integration_gap_shortfall_dup_funding.json"
    bnd_fixture = PROJECT_ROOT / "data" / "fixtures" / "boundary_partial_close_multiplier.json"

    int_out = run_fixture_simulation(int_fixture, config_path=config_path, sqlite_path=":memory:")
    bnd_out = run_fixture_simulation(bnd_fixture, config_path=config_path, sqlite_path=":memory:")

    # Closed-form oracle liquidation price for acct_long after fee & funding (wallet=5950, size=1, M=1, entry=50000, mmr=0.05)
    liq_price_oracle = oracle_liquidation_price_single_position(
        wallet_balance=Decimal("5950.00000000"),
        size=Decimal("1"),
        multiplier=Decimal("1"),
        entry_price=Decimal("50000.00"),
        mmr=Decimal("0.05"),
    )

    payload = {
        "report_type": "integration_and_boundary_scenarios",
        "data_provenance": "synthetic_deterministic_fixtures",
        "oracle_liquidation_price_btc_long": str(liq_price_oracle),
        "integration_gap_shortfall_dup_funding": int_out,
        "boundary_partial_close_multiplier": bnd_out,
    }
    _write_json(reports_dir / "integration_scenarios.json", payload)
    return payload


def generate_stochastic_and_benchmark_report(reports_dir: Path, config_path: Path) -> Dict[str, Any]:
    cfg = load_config(config_path)

    # Reproducibility test: run same seed=42 twice + SQLite replay
    def _run_seeded(seed: int, steps: int) -> Dict[str, Any]:
        contracts, events = generate_stochastic_jump_scenario(seed=seed, steps=steps)
        engine = PerpetualEngine(cfg)
        for c in contracts:
            engine.register_contract(c)
        for e in events:
            engine.process_event(e)
        res = engine.build_result()
        with SQLiteAuditStore(":memory:") as store:
            store.save_run(engine, res, scenario_id=f"stochastic_seed_{seed}")
            replayed, replay_ok = store.replay_run(res.run_id)
        return {
            "result": res.to_dict(),
            "replay_verified": replay_ok,
            "replay_state_hash": replayed.state_hash,
        }

    run_a = _run_seeded(seed=42, steps=48)
    run_b = _run_seeded(seed=42, steps=48)
    deterministic_match = (
        run_a["result"]["state_hash"] == run_b["result"]["state_hash"]
        and run_a["result"]["ledger_hash"] == run_b["result"]["ledger_hash"]
        and run_a["replay_verified"]
    )

    # Micro-benchmark: measure observed throughput over 500 synthetic hourly ticks + funding steps
    contracts, bench_events = generate_stochastic_jump_scenario(seed=7, steps=500)
    t0 = time.perf_counter()
    bench_engine = PerpetualEngine(cfg)
    for c in contracts:
        bench_engine.register_contract(c)
    for e in bench_events:
        bench_engine.process_event(e)
    bench_res = bench_engine.build_result()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    events_per_sec = len(bench_events) / (elapsed_ms / 1000.0) if elapsed_ms > 0 else 0.0

    report = {
        "report_type": "stochastic_reproducibility_and_benchmark",
        "data_provenance": "synthetic_seeded_jump_diffusion",
        "engine_version": __version__,
        "schema_version": SCHEMA_VERSION,
        "runtime_env": {
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "machine": platform.machine(),
        },
        "reproducibility": {
            "seed": 42,
            "steps": 48,
            "run_a_state_hash": run_a["result"]["state_hash"],
            "run_b_state_hash": run_b["result"]["state_hash"],
            "run_a_ledger_hash": run_a["result"]["ledger_hash"],
            "run_b_ledger_hash": run_b["result"]["ledger_hash"],
            "replay_verified": run_a["replay_verified"],
            "deterministic_match": deterministic_match,
            "reconciliation_passed": run_a["result"]["reconciliation"]["passed"],
            "liquidations_triggered": len(run_a["result"]["liquidations"]),
        },
        "benchmark_observed": {
            "seed": 7,
            "total_events": len(bench_events),
            "ledger_entries_generated": bench_res.ledger_entry_count,
            "elapsed_ms": round(elapsed_ms, 3),
            "events_per_second": round(events_per_sec, 1),
            "reconciliation_passed": bench_res.reconciliation["passed"],
        },
    }
    _write_json(reports_dir / "benchmark_results.json", report)
    return report


def main() -> int:
    reports_dir = PROJECT_ROOT / "reports"
    config_path = PROJECT_ROOT / "config" / "default.json"

    ref = generate_reference_baseline(reports_dir, config_path)
    integ = generate_integration_and_boundary_reports(reports_dir, config_path)
    bench = generate_stochastic_and_benchmark_report(reports_dir, config_path)

    # Run full unittest discovery to embed measured test counts in acceptance_summary.json
    loader = unittest.TestLoader()
    suite = loader.discover(str(PROJECT_ROOT / "tests"))
    runner = unittest.TextTestRunner(verbosity=0)
    test_result = runner.run(suite)

    summary = {
        "report_type": "acceptance_summary",
        "engine_version": __version__,
        "schema_version": SCHEMA_VERSION,
        "config_path": "config/default.json",
        "runtime_env": bench["runtime_env"],
        "tests": {
            "tests_run": test_result.testsRun,
            "failures": len(test_result.failures),
            "errors": len(test_result.errors),
            "skipped": len(test_result.skipped),
            "all_passed": test_result.wasSuccessful(),
        },
        "acceptance_checks": {
            "funding_and_ledger_reconcile": (
                ref["simulation"]["reconciliation"]["passed"]
                and ref["oracle_comparison"]["passed"]
                and integ["integration_gap_shortfall_dup_funding"]["reconciliation"]["passed"]
                and integ["boundary_partial_close_multiplier"]["reconciliation"]["passed"]
            ),
            "liquidation_triggers_match_policy": (
                len(integ["integration_gap_shortfall_dup_funding"]["liquidations"]) == 1
                and integ["integration_gap_shortfall_dup_funding"]["accounts"]["acct_long"]["status"]
                == "INSOLVENT_SHORTFALL"
            ),
            "replay_deterministic": (
                ref["simulation"]["replay_verified"]
                and integ["integration_gap_shortfall_dup_funding"]["replay_verified"]
                and integ["boundary_partial_close_multiplier"]["replay_verified"]
                and bench["reproducibility"]["deterministic_match"]
            ),
            "all_required_tests_pass": test_result.wasSuccessful(),
        },
        "benchmark_observed": bench["benchmark_observed"],
    }
    _write_json(reports_dir / "acceptance_summary.json", summary)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if test_result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
