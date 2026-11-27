#!/usr/bin/env python3
"""Reproducible end-to-end demo comparing CEX-DEX scenarios across timing, exposure, and shortfall."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from cex_dex_sim.adapters.file_adapter import (
    load_config,
    load_scenario_fixture,
    run_fixture_file,
    write_json_report,
)
from cex_dex_sim.adapters.mock_stochastic import run_stochastic_sensitivity
from cex_dex_sim.domain.units import format_atomic
from cex_dex_sim.engine.analytics import compare_simulation_runs


def main() -> int:
    default_cfg = PROJECT_ROOT / "config" / "default.json"
    stoch_cfg_path = PROJECT_ROOT / "config" / "stochastic.json"
    valid_dir = PROJECT_ROOT / "data" / "fixtures" / "valid"
    reports_dir = PROJECT_ROOT / "reports"

    scenario_files = [
        valid_dir / "reference_atomic_arb.json",
        valid_dir / "reorg_with_recovery.json",
        valid_dir / "one_leg_reject.json",
        valid_dir / "delayed_confirmation_and_reorg.json",
        valid_dir / "stale_quotes.json",
    ]

    results = [run_fixture_file(fx, default_cfg) for fx in scenario_files]
    comparison = compare_simulation_runs(results)
    write_json_report(comparison, reports_dir / "demo_comparison.json")

    # Also run fixed-seed stochastic sensitivity on the reference fixture
    stoch_cfg, stoch_sha = load_config(stoch_cfg_path)
    ref_scenario = load_scenario_fixture(valid_dir / "reference_atomic_arb.json")
    stoch_report = run_stochastic_sensitivity(ref_scenario, stoch_cfg, config_sha256=stoch_sha)
    write_json_report(stoch_report, reports_dir / "stochastic_sensitivity.json")

    print("CEX-DEX Execution Simulator — Offline Research Demo")
    print("=" * 98)
    print(
        f"{'Scenario':<34} {'Rec/Tot':>7} {'Unres':>5} {'Delay(ms)':>10} "
        f"{'Fees(USDC)':>11} {'Gas(USDC)':>10} {'NetPnL(USDC)':>13}"
    )
    print("-" * 98)
    for row in comparison["comparisons"]:
        fees = row["total_cex_fee_quote_atomic"] + row["total_dex_lp_fee_quote_atomic"]
        print(
            f"{row['scenario_id']:<34} "
            f"{row['reconciled_intents']}/{row['total_intents']:>5} "
            f"{row['unresolved_intents']:>5} "
            f"{row['avg_settlement_delay_ms']:>10} "
            f"{format_atomic(fees, 6, precision=4):>11} "
            f"{format_atomic(row['total_gas_quote_atomic'], 6, precision=4):>10} "
            f"{format_atomic(row['total_net_quote_pnl_atomic'], 6, precision=4):>13}"
        )
    print("-" * 98)
    agg = stoch_report["aggregate"]
    print(
        f"Stochastic Sensitivity ({stoch_report['num_trials']} trials, seed={stoch_report['seed']}): "
        f"reorgs={agg['reorg_trials']}, "
        f"mean_delay={agg['mean_settlement_delay_ms']}ms, "
        f"mean_gas={format_atomic(agg['mean_gas_quote_atomic'], 6, precision=4)} USDC, "
        f"mean_net_pnl={format_atomic(agg['mean_net_quote_pnl_atomic'], 6, precision=4)} USDC"
    )
    print("Note: All values are synthetic offline simulation outputs, not actionable trading profits.")
    print(f"Wrote: {reports_dir / 'demo_comparison.json'}")
    print(f"Wrote: {reports_dir / 'stochastic_sensitivity.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
