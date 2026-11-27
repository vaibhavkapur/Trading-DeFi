"""High-level RiskEngineService orchestrating pure domain logic, observability, and SQLite replay."""

from __future__ import annotations

import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .adapters.dataframe import active_tabular_backend
from .adapters.fixtures import parse_observation_bundle, parse_stress_fixture
from .adapters.storage import RiskStorage
from .config import EngineConfig
from .domain.alerts import AlertEvaluator
from .domain.backtest import run_labelled_backtest
from .domain.indicators import compute_risk_indicators
from .domain.normalization import (
    normalize_attestations,
    normalize_pool_observations,
    normalize_price_observations,
)
from .domain.stress import run_redemption_stress
from .models import (
    SCHEMA_VERSION,
    AlertRule,
    BacktestReport,
    ContractValidationError,
    RawReserveAttestation,
    RedemptionStressResult,
    RiskAlert,
    RiskIndicatorSnapshot,
    SuppressedAlertEvent,
    deterministic_id,
    parse_utc_timestamp,
)
from .observability import DiagnosticCounters, StructuredLogger


def capture_runtime_metadata(config: EngineConfig) -> Dict[str, Any]:
    return {
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "tabular_backend": active_tabular_backend(),
        "config": config.to_metadata_dict(),
    }


class RiskEngineService:
    """Typed service boundary connecting I/O adapters with pure domain risk calculations."""

    def __init__(
        self,
        config: EngineConfig,
        alert_rules: List[AlertRule],
        storage: Optional[RiskStorage] = None,
        emit_logs: bool = False,
    ) -> None:
        self.config = config
        self.alert_rules = list(alert_rules)
        self.storage = storage
        self.counters = DiagnosticCounters()
        self.logger = StructuredLogger(emit_to_stdlib=emit_logs)

    def evaluate_single_window(
        self,
        payload: Dict[str, Any],
        *,
        stablecoin: str = "USDC",
        window_id: str = "w00",
        persist: bool = True,
    ) -> Tuple[str, RiskIndicatorSnapshot, List[RiskAlert], List[SuppressedAlertEvent]]:
        eval_ts = parse_utc_timestamp(payload.get("evaluation_timestamp"), "evaluation_timestamp")
        raw_prices, raw_pools, raw_atts = parse_observation_bundle(payload)

        norm_prices = normalize_price_observations(raw_prices, eval_ts, self.config, self.counters)
        norm_pools = normalize_pool_observations(raw_pools, eval_ts, self.config, self.counters)
        norm_atts = normalize_attestations(raw_atts, eval_ts, self.config, self.counters)

        snapshot = compute_risk_indicators(
            stablecoin=stablecoin,
            window_id=window_id,
            evaluation_timestamp=eval_ts,
            normalized_prices=norm_prices,
            normalized_pools=norm_pools,
            normalized_attestations=norm_atts,
            config=self.config,
            counters=self.counters,
        )
        evaluator = AlertEvaluator(self.alert_rules)
        alerts, suppressed = evaluator.evaluate(snapshot, self.counters)

        run_id = deterministic_id(
            "run",
            {
                "fixture_id": payload.get("fixture_id", window_id),
                "stablecoin": stablecoin.upper(),
                "config_version": self.config.config_version,
                "snapshot_id": snapshot.snapshot_id,
            },
        )
        self.logger.log(
            "INFO",
            "window_evaluated",
            run_id=run_id,
            stablecoin=snapshot.stablecoin,
            window_id=window_id,
            risk_regime=snapshot.risk_regime.value,
            composite_risk_score=snapshot.composite_risk_score,
            alerts_emitted=len(alerts),
        )

        if persist and self.storage is not None:
            now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.storage.save_run(
                run_id=run_id,
                created_at=now_utc,
                fixture_id=str(payload.get("fixture_id", window_id)),
                config_version=self.config.config_version,
                schema_version=SCHEMA_VERSION,
                metadata={
                    "mode": "single_window",
                    "stablecoin": stablecoin.upper(),
                    "runtime": capture_runtime_metadata(self.config),
                    "counters": self.counters.to_dict(),
                },
                raw_payload=payload,
            )
            self.storage.save_snapshots(run_id, [snapshot])
            self.storage.save_alerts(run_id, alerts)

        return run_id, snapshot, alerts, suppressed

    def evaluate_timeline(
        self,
        timeline_payload: Dict[str, Any],
        *,
        stablecoin: str = "USDC",
        persist: bool = True,
    ) -> Tuple[str, List[RiskIndicatorSnapshot], List[RiskAlert], List[SuppressedAlertEvent]]:
        windows = timeline_payload.get("windows")
        if not isinstance(windows, list) or not windows:
            raise ContractValidationError(
                "ERR_MISSING_FIELD", "windows", "Timeline payload requires a non-empty 'windows' list."
            )

        raw_atts = [
            RawReserveAttestation.from_dict(a) for a in timeline_payload.get("attestations", [])
        ]
        evaluator = AlertEvaluator(self.alert_rules)
        snapshots: List[RiskIndicatorSnapshot] = []
        all_alerts: List[RiskAlert] = []
        all_suppressed: List[SuppressedAlertEvent] = []

        for win in windows:
            window_id = str(win.get("window_id", f"w_{len(snapshots)+1:02d}"))
            eval_ts = parse_utc_timestamp(win.get("evaluation_timestamp"), "evaluation_timestamp")
            raw_prices, raw_pools, win_atts = parse_observation_bundle(win)
            effective_atts = win_atts if win_atts else raw_atts

            norm_prices = normalize_price_observations(raw_prices, eval_ts, self.config, self.counters)
            norm_pools = normalize_pool_observations(raw_pools, eval_ts, self.config, self.counters)
            norm_atts = normalize_attestations(effective_atts, eval_ts, self.config, self.counters)

            snap = compute_risk_indicators(
                stablecoin=stablecoin,
                window_id=window_id,
                evaluation_timestamp=eval_ts,
                normalized_prices=norm_prices,
                normalized_pools=norm_pools,
                normalized_attestations=norm_atts,
                config=self.config,
                counters=self.counters,
            )
            alerts, suppressed = evaluator.evaluate(snap, self.counters)
            snapshots.append(snap)
            all_alerts.extend(alerts)
            all_suppressed.extend(suppressed)

        run_id = deterministic_id(
            "run",
            {
                "fixture_id": timeline_payload.get("fixture_id", "timeline"),
                "stablecoin": stablecoin.upper(),
                "config_version": self.config.config_version,
                "snapshot_ids": [s.snapshot_id for s in snapshots],
            },
        )
        self.logger.log(
            "INFO",
            "timeline_evaluated",
            run_id=run_id,
            windows=len(snapshots),
            alerts=len(all_alerts),
            suppressed=len(all_suppressed),
        )

        if persist and self.storage is not None:
            now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.storage.save_run(
                run_id=run_id,
                created_at=now_utc,
                fixture_id=str(timeline_payload.get("fixture_id", "timeline")),
                config_version=self.config.config_version,
                schema_version=SCHEMA_VERSION,
                metadata={
                    "mode": "timeline",
                    "stablecoin": stablecoin.upper(),
                    "runtime": capture_runtime_metadata(self.config),
                    "counters": self.counters.to_dict(),
                },
                raw_payload=timeline_payload,
            )
            self.storage.save_snapshots(run_id, snapshots)
            self.storage.save_alerts(run_id, all_alerts)

        return run_id, snapshots, all_alerts, all_suppressed

    def run_stress_suite(
        self,
        stress_payload: Dict[str, Any],
        *,
        run_id: Optional[str] = None,
        persist: bool = True,
    ) -> List[RedemptionStressResult]:
        profiles, contagion_matrix, requests = parse_stress_fixture(stress_payload)
        results: List[RedemptionStressResult] = []
        for req in requests:
            if req.stablecoin not in profiles:
                raise ContractValidationError(
                    "ERR_UNSUPPORTED_ASSET",
                    "redemption_profiles",
                    f"No redemption profile configured for '{req.stablecoin}'.",
                )
            res = run_redemption_stress(
                req,
                profiles[req.stablecoin],
                contagion_matrix,
                volatility_scale=self.config.volatility_scale,
                counters=self.counters,
            )
            results.append(res)
            self.logger.log(
                "INFO",
                "stress_scenario_completed",
                scenario_id=req.scenario_id,
                stablecoin=req.stablecoin,
                deterministic_depeg_bps=res.deterministic_depeg_bps,
                mc_p99_depeg_bps=res.mc_p99_depeg_bps,
                boundary_flags=res.boundary_flags,
            )

        if persist and self.storage is not None:
            effective_run_id = run_id or deterministic_id(
                "run",
                {
                    "fixture_id": stress_payload.get("fixture_id", "stress"),
                    "result_ids": [r.result_id for r in results],
                },
            )
            if self.storage.get_run(effective_run_id) is None:
                now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                self.storage.save_run(
                    run_id=effective_run_id,
                    created_at=now_utc,
                    fixture_id=str(stress_payload.get("fixture_id", "stress")),
                    config_version=self.config.config_version,
                    schema_version=SCHEMA_VERSION,
                    metadata={"mode": "stress_suite", "runtime": capture_runtime_metadata(self.config)},
                    raw_payload=stress_payload,
                )
            self.storage.save_stress_results(effective_run_id, results)
        return results

    def run_backtest(
        self,
        labelled_fixture: Dict[str, Any],
        *,
        stablecoin: str = "USDC",
        run_id: Optional[str] = None,
        persist: bool = True,
    ) -> BacktestReport:
        report = run_labelled_backtest(
            labelled_fixture,
            self.config,
            self.alert_rules,
            stablecoin=stablecoin,
            counters=self.counters,
        )
        self.logger.log(
            "INFO",
            "backtest_completed",
            fixture_id=report.fixture_id,
            false_alert_rate=report.false_alert_rate,
            precision=report.precision,
            recall=report.recall,
        )
        if persist and self.storage is not None:
            effective_run_id = run_id or deterministic_id(
                "run",
                {
                    "fixture_id": report.fixture_id,
                    "report_id": report.report_id,
                },
            )
            if self.storage.get_run(effective_run_id) is None:
                now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                self.storage.save_run(
                    run_id=effective_run_id,
                    created_at=now_utc,
                    fixture_id=report.fixture_id,
                    config_version=self.config.config_version,
                    schema_version=SCHEMA_VERSION,
                    metadata={"mode": "backtest", "runtime": capture_runtime_metadata(self.config)},
                    raw_payload=labelled_fixture,
                )
            self.storage.save_backtest_report(effective_run_id, report)
        return report

    def replay_run(self, run_id: str) -> Dict[str, Any]:
        """Deterministically replay a persisted run from SQLite and verify exact logical match."""
        if self.storage is None:
            raise ContractValidationError(
                "ERR_MISSING_CONFIG", "storage", "Replay requires an attached RiskStorage instance."
            )
        stored = self.storage.get_run(run_id)
        if stored is None:
            raise ContractValidationError(
                "ERR_MISSING_FIELD", "run_id", f"Stored run '{run_id}' not found in SQLite."
            )
        mode = stored["metadata"].get("mode")
        stablecoin = stored["metadata"].get("stablecoin", "USDC")
        orig_snapshots = self.storage.get_snapshots(run_id=run_id)
        orig_alerts = self.storage.get_alerts(run_id=run_id)

        if mode == "timeline":
            replay_run_id, re_snaps, re_alerts, _ = self.evaluate_timeline(
                stored["raw_payload"], stablecoin=stablecoin, persist=False
            )
        elif mode == "single_window":
            replay_run_id, re_snap, re_alerts, _ = self.evaluate_single_window(
                stored["raw_payload"], stablecoin=stablecoin, persist=False
            )
            re_snaps = [re_snap]
        else:
            raise ContractValidationError(
                "ERR_INVALID_ENUM", "mode", f"Run mode '{mode}' is not replayable as an indicator timeline."
            )

        self.counters.replays_executed += 1
        re_snap_dicts = sorted(
            [s.to_dict() for s in re_snaps],
            key=lambda s: (s["evaluation_timestamp"], s["window_id"]),
        )
        re_alert_dicts = sorted(
            [a.to_dict() for a in re_alerts],
            key=lambda a: (a["evaluation_timestamp"], a["alert_id"]),
        )

        exact_match = (
            replay_run_id == run_id
            and re_snap_dicts == orig_snapshots
            and re_alert_dicts == orig_alerts
        )
        return {
            "original_run_id": run_id,
            "replayed_run_id": replay_run_id,
            "exact_match": exact_match,
            "snapshots_checked": len(re_snap_dicts),
            "alerts_checked": len(re_alert_dicts),
        }
