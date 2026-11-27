"""Configurable alert engine with persistence/hysteresis and evidence-linked payloads."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..models import (
    AlertRule,
    RiskAlert,
    RiskIndicatorSnapshot,
    SuppressedAlertEvent,
    deterministic_id,
    format_utc_timestamp,
)
from ..observability import DiagnosticCounters


def _compare(value: float, operator: str, threshold: float) -> bool:
    if operator == ">=":
        return value >= threshold
    if operator == ">":
        return value > threshold
    if operator == "<=":
        return value <= threshold
    if operator == "<":
        return value < threshold
    if operator == "==":
        return value == threshold
    return False


def _resolve_source_timestamp(snapshot: RiskIndicatorSnapshot) -> str:
    """Resolve the authoritative source timestamp for alert evidence.

    Prefers the latest fresh observation timestamp; when fresh quorum fails,
    references the latest observed stale/unfinalized source timestamp and falls
    back to evaluation_timestamp only when zero observations were supplied.
    """
    if snapshot.latest_source_timestamp is not None:
        return format_utc_timestamp(snapshot.latest_source_timestamp)
    stale_obs = snapshot.evidence_refs.get("stale_observations", [])
    unfin_obs = snapshot.evidence_refs.get("unfinalized_observations", [])
    candidates = [o["source_timestamp"] for o in stale_obs + unfin_obs if o.get("source_timestamp")]
    if candidates:
        return max(candidates)
    return format_utc_timestamp(snapshot.evaluation_timestamp)


class AlertEvaluator:
    """Stateful rule evaluator separating transient spikes from sustained deviations."""

    def __init__(self, rules: List[AlertRule]) -> None:
        self._rules = list(rules)
        self._breach_streaks: Dict[Tuple[str, str], int] = {}
        self._cooldowns: Dict[Tuple[str, str], int] = {}

    def reset(self) -> None:
        self._breach_streaks.clear()
        self._cooldowns.clear()

    def evaluate(
        self,
        snapshot: RiskIndicatorSnapshot,
        counters: Optional[DiagnosticCounters] = None,
    ) -> Tuple[List[RiskAlert], List[SuppressedAlertEvent]]:
        emitted: List[RiskAlert] = []
        suppressed: List[SuppressedAlertEvent] = []
        eval_ts = format_utc_timestamp(snapshot.evaluation_timestamp)
        src_ts = _resolve_source_timestamp(snapshot)

        for rule in self._rules:
            key = (snapshot.stablecoin, rule.rule_id)
            raw_val = getattr(snapshot, rule.metric, None)

            if raw_val is None:
                # Missing metric due to no fresh quorum does not silently coerce to 0.
                self._breach_streaks[key] = 0
                continue

            observed = float(raw_val)
            breached = _compare(observed, rule.operator, rule.threshold)

            if not breached:
                self._breach_streaks[key] = 0
                if self._cooldowns.get(key, 0) > 0:
                    self._cooldowns[key] -= 1
                continue

            streak = self._breach_streaks.get(key, 0) + 1
            self._breach_streaks[key] = streak

            if streak < rule.min_consecutive_windows:
                suppressed.append(
                    SuppressedAlertEvent(
                        rule_id=rule.rule_id,
                        stablecoin=snapshot.stablecoin,
                        window_id=snapshot.window_id,
                        evaluation_timestamp=eval_ts,
                        observed_value=round(observed, 6),
                        threshold=rule.threshold,
                        consecutive_windows=streak,
                        required_windows=rule.min_consecutive_windows,
                        reason=(
                            f"Transient breach ({streak}/{rule.min_consecutive_windows} windows); "
                            "suppressed pending persistence confirmation."
                        ),
                    )
                )
                if counters is not None:
                    counters.transient_spikes_suppressed += 1
                continue

            if self._cooldowns.get(key, 0) > 0:
                self._cooldowns[key] -= 1
                continue

            evidence: Dict[str, Any] = {
                "snapshot_id": snapshot.snapshot_id,
                "window_id": snapshot.window_id,
                "source_timestamp": src_ts,
                "evaluation_timestamp": eval_ts,
                "quorum_met": snapshot.quorum_met,
                "consensus_price_usd": snapshot.consensus_price_usd,
                "abs_peg_deviation_bps": snapshot.abs_peg_deviation_bps,
                "venue_spread_bps": snapshot.venue_spread_bps,
                "max_pool_imbalance_ratio": snapshot.max_pool_imbalance_ratio,
                "depth_drawdown_pct": snapshot.depth_drawdown_pct,
                "composite_risk_score": snapshot.composite_risk_score,
                "risk_regime": snapshot.risk_regime.value,
                "missing_venues": snapshot.missing_venues,
                "stale_venues": snapshot.stale_venues,
                "quarantined_venues": snapshot.quarantined_venues,
                "unfinalized_venues": snapshot.unfinalized_venues,
                "fresh_observations": snapshot.evidence_refs.get("fresh_observations", []),
                "stale_observations": snapshot.evidence_refs.get("stale_observations", []),
                "fresh_pools": snapshot.evidence_refs.get("fresh_pools", []),
                "attestation_ref": snapshot.evidence_refs.get("attestation_ref"),
            }

            alert_id = deterministic_id(
                "alt",
                {
                    "rule_id": rule.rule_id,
                    "stablecoin": snapshot.stablecoin,
                    "window_id": snapshot.window_id,
                    "evaluation_timestamp": eval_ts,
                    "source_timestamp": src_ts,
                    "observed_value": round(observed, 6),
                },
            )
            message = (
                f"{rule.rule_id} [{rule.severity.value}] on {snapshot.stablecoin}: "
                f"{rule.metric}={observed:.4f} {rule.operator} {rule.threshold:.4f} "
                f"for {streak} consecutive window(s) (source_ts={src_ts})."
            )
            emitted.append(
                RiskAlert(
                    alert_id=alert_id,
                    rule_id=rule.rule_id,
                    severity=rule.severity,
                    stablecoin=snapshot.stablecoin,
                    window_id=snapshot.window_id,
                    source_timestamp=src_ts,
                    evaluation_timestamp=eval_ts,
                    metric=rule.metric,
                    observed_value=round(observed, 6),
                    threshold=rule.threshold,
                    consecutive_windows=streak,
                    message=message,
                    evidence=evidence,
                )
            )
            if counters is not None:
                counters.alerts_emitted += 1
            if rule.cooldown_windows > 0:
                self._cooldowns[key] = rule.cooldown_windows

        return emitted, suppressed
