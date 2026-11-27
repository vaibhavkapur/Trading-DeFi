"""Alert backtest evaluator measuring precision, recall, and false-alert rate on labelled fixtures."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..config import EngineConfig
from ..models import (
    AlertRule,
    BacktestReport,
    BacktestWindowResult,
    RawPoolDepthObservation,
    RawPriceObservation,
    RawReserveAttestation,
    deterministic_id,
    parse_utc_timestamp,
)
from ..observability import DiagnosticCounters
from .alerts import AlertEvaluator
from .indicators import compute_risk_indicators
from .normalization import (
    normalize_attestations,
    normalize_pool_observations,
    normalize_price_observations,
)


def run_labelled_backtest(
    fixture: Dict[str, Any],
    config: EngineConfig,
    alert_rules: List[AlertRule],
    *,
    stablecoin: str = "USDC",
    counters: Optional[DiagnosticCounters] = None,
) -> BacktestReport:
    """Replay a labelled multi-window fixture and compute alert classification metrics."""
    fixture_id = str(fixture.get("fixture_id", "unknown_fixture"))
    raw_attestations = [
        RawReserveAttestation.from_dict(item) for item in fixture.get("attestations", [])
    ]
    evaluator = AlertEvaluator(alert_rules)

    tp = fp = tn = fn = 0
    suppressed_total = 0
    window_results: List[BacktestWindowResult] = []

    for win in fixture.get("windows", []):
        window_id = str(win["window_id"])
        eval_ts = parse_utc_timestamp(win["evaluation_timestamp"], "evaluation_timestamp")
        ground_truth = bool(win["ground_truth_depeg"])
        regime_note = str(win.get("regime_note", ""))

        raw_prices = [RawPriceObservation.from_dict(p) for p in win.get("prices", [])]
        raw_pools = [RawPoolDepthObservation.from_dict(p) for p in win.get("pools", [])]

        norm_prices = normalize_price_observations(raw_prices, eval_ts, config, counters)
        norm_pools = normalize_pool_observations(raw_pools, eval_ts, config, counters)
        norm_atts = normalize_attestations(raw_attestations, eval_ts, config, counters)

        snapshot = compute_risk_indicators(
            stablecoin=stablecoin,
            window_id=window_id,
            evaluation_timestamp=eval_ts,
            normalized_prices=norm_prices,
            normalized_pools=norm_pools,
            normalized_attestations=norm_atts,
            config=config,
            counters=counters,
        )
        alerts, suppressed = evaluator.evaluate(snapshot, counters)
        suppressed_total += len(suppressed)

        triggered = len(alerts) > 0
        if ground_truth and triggered:
            cls = "TP"
            tp += 1
        elif (not ground_truth) and triggered:
            cls = "FP"
            fp += 1
        elif (not ground_truth) and (not triggered):
            cls = "TN"
            tn += 1
        else:
            cls = "FN"
            fn += 1

        window_results.append(
            BacktestWindowResult(
                window_id=window_id,
                evaluation_timestamp=str(win["evaluation_timestamp"]),
                ground_truth_depeg=ground_truth,
                alert_triggered=triggered,
                triggered_rule_ids=[a.rule_id for a in alerts],
                abs_peg_deviation_bps=snapshot.abs_peg_deviation_bps,
                risk_regime=snapshot.risk_regime.value,
                classification=cls,
                regime_note=regime_note,
            )
        )

    precision = round(tp / (tp + fp), 6) if (tp + fp) > 0 else 1.0
    recall = round(tp / (tp + fn), 6) if (tp + fn) > 0 else 1.0
    f1_score = (
        round((2.0 * precision * recall) / (precision + recall), 6)
        if (precision + recall) > 0
        else 0.0
    )
    # False-alert rate (False Positive Rate = FP / (FP + TN))
    false_alert_rate = round(fp / (fp + tn), 6) if (fp + tn) > 0 else 0.0
    false_discovery_rate = round(fp / (tp + fp), 6) if (tp + fp) > 0 else 0.0

    report_id = deterministic_id(
        "bt",
        {
            "fixture_id": fixture_id,
            "tp": tp,
            "fp": fp,
            "tn": tn,
            "fn": fn,
            "total": len(window_results),
        },
    )

    return BacktestReport(
        report_id=report_id,
        fixture_id=fixture_id,
        total_windows=len(window_results),
        true_positives=tp,
        false_positives=fp,
        true_negatives=tn,
        false_negatives=fn,
        precision=precision,
        recall=recall,
        f1_score=f1_score,
        false_alert_rate=false_alert_rate,
        false_discovery_rate=false_discovery_rate,
        suppressed_transient_count=suppressed_total,
        window_results=window_results,
    )
