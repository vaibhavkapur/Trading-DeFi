#!/usr/bin/env python3
"""End-to-end demo & baseline report generator for AMM Liquidity Management Engine."""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from amm_engine.adapters.json_fixture import JsonFixtureAdapter, parse_cost_model, parse_policy_config
from amm_engine.engine import compare_policies, run_simulation
from amm_engine.math_clmm import (
    analytical_amounts_for_liquidity,
    analytical_impermanent_loss_ratio,
    sqrt_price_x96_to_price,
    tick_to_sqrt_price_x96,
)
from amm_engine.models import PolicyConfig, PolicyType
from amm_engine.reporting import (
    format_policy_comparison_table,
    write_comparison_report,
    write_json_report,
)


def run_reference_baseline(reports_dir: Path) -> dict:
    """Reconcile exact fixed-point engine outputs against independent analytical Decimal oracle."""
    adapter = JsonFixtureAdapter()
    bundle = adapter.load_scenario(str(PROJECT_ROOT / "data" / "fixtures" / "reference_hand_calculated.json"))
    passive = PolicyConfig(name="reference_passive", policy_type=PolicyType.PASSIVE, half_width_ticks=600)

    res = run_simulation(
        bundle.pool_config,
        passive,
        bundle.swaps,
        initial_range=bundle.initial_range,
        initial_liquidity=bundle.initial_liquidity,
        cost_model=bundle.cost_model,
    )

    # Analytical oracle check at t=0, t=1, t=2
    p_low = sqrt_price_x96_to_price(tick_to_sqrt_price_x96(-600), 18, 18)
    p_high = sqrt_price_x96_to_price(tick_to_sqrt_price_x96(600), 18, 18)
    liq_human = Decimal(bundle.initial_liquidity) / (Decimal(10) ** 18)

    step_comparisons = []
    max_abs_diff = Decimal(0)
    for snap in res.snapshots:
        ana_x, ana_y = analytical_amounts_for_liquidity(snap.price_token1_per_token0, p_low, p_high, liq_human)
        eng_x = bundle.pool_config.token0.to_human(snap.amount0)
        eng_y = bundle.pool_config.token1.to_human(snap.amount1)
        diff_x = abs(eng_x - ana_x)
        diff_y = abs(eng_y - ana_y)
        max_abs_diff = max(max_abs_diff, diff_x, diff_y)

        ana_il_ratio = analytical_impermanent_loss_ratio(
            res.snapshots[0].price_token1_per_token0,
            snap.price_token1_per_token0,
            p_low,
            p_high,
        )
        eng_il_ratio = (
            snap.impermanent_loss_token1 / snap.hodl_value_token1
            if snap.hodl_value_token1 > 0
            else Decimal(0)
        )
        step_comparisons.append(
            {
                "step_index": snap.step_index,
                "event_id": snap.event_id,
                "price": str(snap.price_token1_per_token0),
                "engine_amount0_human": str(eng_x),
                "analytical_amount0_human": str(ana_x),
                "abs_diff_token0": str(diff_x),
                "engine_amount1_human": str(eng_y),
                "analytical_amount1_human": str(ana_y),
                "abs_diff_token1": str(diff_y),
                "engine_il_ratio": str(eng_il_ratio),
                "analytical_il_ratio": str(ana_il_ratio),
                "fee_income_token1": str(snap.fee_income_token1),
            }
        )

    payload = {
        "report_type": "reference_baseline_reconciliation",
        "scenario_id": bundle.scenario_id,
        "run_id": res.run_id,
        "tolerance_human_tokens": "0.000001",
        "max_observed_abs_diff_human_tokens": str(max_abs_diff),
        "within_tolerance": max_abs_diff < Decimal("0.000001"),
        "step_comparisons": step_comparisons,
        "metrics": res.metrics.to_dict(),
    }
    write_json_report(reports_dir / "reference_baseline.json", payload)
    return payload


def run_scenario_validations(reports_dir: Path) -> dict:
    """Run boundary-crossing, zero-fee, and decimal-precision scenarios and persist raw evidence."""
    adapter = JsonFixtureAdapter()
    scenarios = {}

    for key, filename in [
        ("boundary_crossing", "boundary_crossing_swaps.json"),
        ("zero_fee_roundtrip", "zero_fee_no_price_change.json"),
        ("decimal_precision_wbtc_usdc", "decimal_precision_edge.json"),
    ]:
        bundle = adapter.load_scenario(str(PROJECT_ROOT / "data" / "fixtures" / filename))
        half_w = (bundle.initial_range.tick_upper - bundle.initial_range.tick_lower) // 2
        policy = PolicyConfig(name=f"passive_{key}", policy_type=PolicyType.PASSIVE, half_width_ticks=half_w)
        res = run_simulation(
            bundle.pool_config,
            policy,
            bundle.swaps,
            initial_range=bundle.initial_range,
            initial_liquidity=bundle.initial_liquidity,
            initial_amount0=bundle.initial_amount0,
            initial_amount1=bundle.initial_amount1,
            cost_model=bundle.cost_model,
        )
        scenarios[key] = res.to_dict(include_snapshots=True)

    payload = {
        "report_type": "scenario_validation",
        "scenarios": scenarios,
    }
    write_json_report(reports_dir / "scenario_validation_report.json", payload)
    return payload


def run_policy_comparison(reports_dir: Path) -> list:
    """Run default Passive vs Periodic vs Threshold policy comparison and save JSON report."""
    cfg_path = PROJECT_ROOT / "config" / "default_simulation.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    fixture_path = PROJECT_ROOT / cfg["fixture_path"]

    adapter = JsonFixtureAdapter()
    bundle = adapter.load_scenario(str(fixture_path))
    policies = [parse_policy_config(p) for p in cfg["policies"]]
    cost_model = parse_cost_model(cfg.get("cost_model"))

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
    write_comparison_report(
        reports_dir / "policy_comparison_report.json",
        results,
        scenario_id=bundle.scenario_id,
        config_metadata={"config_id": cfg["config_id"], "seed": cfg["seed"]},
        include_snapshots=False,
    )
    return results


def main() -> int:
    reports_dir = PROJECT_ROOT / "reports"
    baseline = run_reference_baseline(reports_dir)
    run_scenario_validations(reports_dir)
    results = run_policy_comparison(reports_dir)

    print("=== Reference Baseline Reconciliation ===")
    print(
        f"Scenario: {baseline['scenario_id']} | Max abs diff: {baseline['max_observed_abs_diff_human_tokens']} "
        f"| Within tolerance: {baseline['within_tolerance']}"
    )
    print("\n=== Policy Comparison (WETH/USDC 0.05%, 120 hourly swaps, seed=42) ===")
    print(format_policy_comparison_table(results))
    print(f"\nRaw JSON reports saved under: {reports_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
