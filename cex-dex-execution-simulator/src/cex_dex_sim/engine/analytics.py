"""Execution timing, inventory exposure, and net shortfall analytics.

Provides zero-dependency summaries and cross-scenario comparisons, plus an optional
Polars DataFrame exporter when `polars` is installed.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from cex_dex_sim.domain.models import ReconciliationStatus
from cex_dex_sim.engine.simulator import SimulationResult

try:
    import polars as pl  # type: ignore

    _POLARS_AVAILABLE = True
except ImportError:  # pragma: no cover - optional dependency
    pl = None
    _POLARS_AVAILABLE = False


def is_polars_available() -> bool:
    return _POLARS_AVAILABLE


def compute_time_weighted_exposure(result: SimulationResult) -> Dict[str, Any]:
    """Compute peak unhedged exposure, duration unhedged, and time-weighted average exposure."""
    history = result.exposure_history
    if not history:
        return {
            "peak_unhedged_abs_atomic": 0,
            "unhedged_duration_ms": 0,
            "time_weighted_avg_unhedged_atomic": 0,
            "final_net_delta_atomic": 0,
        }

    peak = max(pt.unhedged_abs_atomic for pt in history)
    unhedged_dur_ms = 0
    weighted_sum = 0
    total_span_ms = 0

    for idx in range(len(history) - 1):
        cur = history[idx]
        nxt = history[idx + 1]
        dt = max(0, nxt.timestamp_ms - cur.timestamp_ms)
        total_span_ms += dt
        if cur.unhedged_abs_atomic > 0:
            unhedged_dur_ms += dt
            weighted_sum += cur.unhedged_abs_atomic * dt

    twa = (weighted_sum // total_span_ms) if total_span_ms > 0 else history[-1].unhedged_abs_atomic
    return {
        "peak_unhedged_abs_atomic": peak,
        "unhedged_duration_ms": unhedged_dur_ms,
        "time_weighted_avg_unhedged_atomic": twa,
        "final_net_delta_atomic": history[-1].net_delta_atomic,
    }


def summarize_run_metrics(result: SimulationResult) -> Dict[str, Any]:
    """Compute canonical summary metrics for a single SimulationResult."""
    recs = result.reconciliations
    total_intents = len(recs)
    reconciled_count = sum(1 for r in recs if r.status == ReconciliationStatus.RECONCILED)
    rejected_both_count = sum(1 for r in recs if r.status == ReconciliationStatus.REJECTED_BOTH_LEGS)
    unresolved_count = total_intents - reconciled_count - rejected_both_count

    delays = [r.settlement_delay_ms for r in recs]
    avg_delay_ms = (sum(delays) // len(delays)) if delays else 0
    max_delay_ms = max(delays) if delays else 0

    total_cex_fee = sum(r.cex_leg.fee_quote_atomic for r in recs)
    total_dex_fee = sum(r.dex_leg.fee_quote_atomic for r in recs)
    total_gas_quote = sum(r.total_gas_quote_atomic for r in recs)
    total_net_quote_pnl = sum(r.net_quote_pnl_atomic for r in recs)
    total_net_shortfall = sum(r.net_execution_shortfall_quote_atomic for r in recs)
    total_base_residual = sum(r.net_base_residual_atomic for r in recs)

    unresolved_settlements = sum(1 for s in result.pending_settlements if not s.resolved)
    exposure = compute_time_weighted_exposure(result)

    return {
        "total_intents": total_intents,
        "reconciled_intents": reconciled_count,
        "rejected_both_legs_intents": rejected_both_count,
        "unresolved_intents": unresolved_count,
        "all_legs_reconciled_or_explicitly_unresolved": all(
            r.status in (ReconciliationStatus.RECONCILED, ReconciliationStatus.REJECTED_BOTH_LEGS)
            or len(r.unresolved_reasons) > 0
            for r in recs
        ),
        "avg_settlement_delay_ms": avg_delay_ms,
        "max_settlement_delay_ms": max_delay_ms,
        "total_cex_fee_quote_atomic": total_cex_fee,
        "total_dex_lp_fee_quote_atomic": total_dex_fee,
        "total_gas_quote_atomic": total_gas_quote,
        "total_explicit_costs_quote_atomic": total_cex_fee + total_dex_fee + total_gas_quote,
        "total_net_quote_pnl_atomic": total_net_quote_pnl,
        "total_net_execution_shortfall_quote_atomic": total_net_shortfall,
        "total_net_base_residual_atomic": total_base_residual,
        "unresolved_pending_settlements": unresolved_settlements,
        "inventory_exposure": exposure,
        "polars_available": _POLARS_AVAILABLE,
    }


def compare_simulation_runs(results: Sequence[SimulationResult]) -> Dict[str, Any]:
    """Compare timing, inventory exposure, and net execution shortfall across runs."""
    rows: List[Dict[str, Any]] = []
    for res in results:
        s = res.summary or summarize_run_metrics(res)
        exp = s["inventory_exposure"]
        rows.append(
            {
                "scenario_id": res.scenario_id,
                "run_id": res.run_id,
                "config_id": res.config_id,
                "total_intents": s["total_intents"],
                "reconciled_intents": s["reconciled_intents"],
                "unresolved_intents": s["unresolved_intents"],
                "avg_settlement_delay_ms": s["avg_settlement_delay_ms"],
                "max_settlement_delay_ms": s["max_settlement_delay_ms"],
                "peak_unhedged_abs_atomic": exp["peak_unhedged_abs_atomic"],
                "unhedged_duration_ms": exp["unhedged_duration_ms"],
                "total_cex_fee_quote_atomic": s["total_cex_fee_quote_atomic"],
                "total_dex_lp_fee_quote_atomic": s["total_dex_lp_fee_quote_atomic"],
                "total_gas_quote_atomic": s["total_gas_quote_atomic"],
                "total_net_quote_pnl_atomic": s["total_net_quote_pnl_atomic"],
                "total_net_execution_shortfall_quote_atomic": s["total_net_execution_shortfall_quote_atomic"],
                "chain_reorgs": res.counters.get("chain_reorgs", 0),
                "stale_quote_rejections": res.counters.get("stale_quote_rejections", 0),
                "inventory_rejections": res.counters.get("inventory_rejections", 0),
            }
        )
    return {
        "scenario_count": len(rows),
        "polars_available": _POLARS_AVAILABLE,
        "comparisons": rows,
    }


def to_polars_dataframe(comparison_payload: Dict[str, Any]) -> Any:
    """Optional Polars DataFrame exporter for comparison tables."""
    if not _POLARS_AVAILABLE:
        raise RuntimeError(
            "Polars is not installed. Install optional extra `pip install -e '.[polars]'` "
            "or consume the JSON/dict output directly."
        )
    return pl.DataFrame(comparison_payload["comparisons"])
