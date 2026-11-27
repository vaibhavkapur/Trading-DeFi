"""Versioned machine-readable JSON reporting and Markdown summary formatting."""

from __future__ import annotations

import json
import platform
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Sequence

from .models import SCHEMA_VERSION, SimulationResult


def runtime_metadata() -> Dict[str, str]:
    """Capture deterministic runtime environment metadata for reports."""
    return {
        "schema_version": SCHEMA_VERSION,
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
    }


def _fmt_dec(val: Decimal, places: int = 2) -> str:
    quant = Decimal(10) ** (-places)
    return f"{val.quantize(quant):,}"


def format_policy_comparison_table(results: Sequence[SimulationResult]) -> str:
    """Format an evaluation comparison table across policies in GitHub-flavored Markdown."""
    headers = [
        "Policy",
        "Type",
        "Initial Val",
        "Fee Income",
        "Rebal Cost",
        "IL vs HODL",
        "Net P&L",
        "P&L vs HODL",
        "In-Range %",
        "Rebalances",
        "Run ID",
    ]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for res in results:
        m = res.metrics
        row = [
            m.policy_name,
            m.policy_type.value,
            _fmt_dec(m.initial_value_token1, 2),
            _fmt_dec(m.total_fee_income_token1, 2),
            _fmt_dec(m.total_rebalance_cost_token1, 2),
            _fmt_dec(m.final_impermanent_loss_token1, 2),
            _fmt_dec(m.net_pnl_token1, 2),
            _fmt_dec(m.pnl_vs_hodl_token1, 2),
            f"{m.time_in_range_pct:.1f}%",
            str(m.rebalance_count),
            f"`{res.run_id}`",
        ]
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def write_comparison_report(
    output_path: Path,
    results: Sequence[SimulationResult],
    *,
    scenario_id: str,
    config_metadata: Dict[str, Any],
    include_snapshots: bool = False,
) -> Path:
    """Write versioned machine-readable JSON policy comparison report."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "report_type": "policy_comparison",
        "scenario_id": scenario_id,
        "runtime": runtime_metadata(),
        "config_metadata": config_metadata,
        "results": [r.to_dict(include_snapshots=include_snapshots) for r in results],
    }
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path


def write_json_report(output_path: Path, payload: Dict[str, Any]) -> Path:
    """Write arbitrary versioned machine-readable JSON artifact."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    enriched = {
        "runtime": runtime_metadata(),
        **payload,
    }
    output_path.write_text(json.dumps(enriched, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path
