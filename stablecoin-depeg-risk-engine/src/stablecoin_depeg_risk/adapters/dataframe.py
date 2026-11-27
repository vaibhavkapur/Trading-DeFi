"""Tabular export adapter supporting optional Polars acceleration with deterministic stdlib fallback."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List

from ..models import RiskIndicatorSnapshot

try:
    import polars as pl  # type: ignore

    POLARS_AVAILABLE = True
except ImportError:
    pl = None
    POLARS_AVAILABLE = False


TABULAR_COLUMNS = [
    "snapshot_id",
    "window_id",
    "stablecoin",
    "evaluation_timestamp",
    "latest_source_timestamp",
    "quorum_met",
    "consensus_price_usd",
    "median_price_usd",
    "peg_deviation_bps",
    "abs_peg_deviation_bps",
    "venue_spread_bps",
    "venue_mad_bps",
    "fresh_venue_count",
    "expected_venue_count",
    "venue_coverage_ratio",
    "aggregate_depth_usd",
    "depth_drawdown_pct",
    "max_pool_imbalance_ratio",
    "slippage_proxy_bps",
    "backing_ratio",
    "liquid_reserve_ratio",
    "attestation_age_days",
    "composite_risk_score",
    "risk_regime",
]


def active_tabular_backend() -> str:
    return f"polars-{pl.__version__}" if POLARS_AVAILABLE and pl is not None else "stdlib-csv"


def snapshots_to_flat_rows(snapshots: List[RiskIndicatorSnapshot]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for snap in snapshots:
        raw = snap.to_dict()
        rows.append({col: raw.get(col) for col in TABULAR_COLUMNS})
    return rows


def export_snapshots_csv(snapshots: List[RiskIndicatorSnapshot], output_path: Path) -> str:
    """Export risk snapshots to CSV using Polars if installed, otherwise deterministic stdlib csv."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rows = snapshots_to_flat_rows(snapshots)
    if POLARS_AVAILABLE and pl is not None and rows:
        df = pl.DataFrame(rows)
        df.write_csv(str(output_path))
        return active_tabular_backend()

    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=TABULAR_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return active_tabular_backend()
