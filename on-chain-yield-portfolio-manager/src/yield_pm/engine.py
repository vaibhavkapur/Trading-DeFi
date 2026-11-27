"""High-level orchestration service with structured diagnostics, replay, and baseline verification."""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from yield_pm.adapters import TabularExportAdapter
from yield_pm.allocator import compute_allocation
from yield_pm.models import (
    SCHEMA_VERSION,
    AllocationPlan,
    LendingMarketSnapshot,
    PaperProposal,
    PortfolioBalance,
    RiskScenario,
    RunConfig,
    StressWithdrawalReport,
)
from yield_pm.proposal import build_paper_proposal, canonical_digest
from yield_pm.stress import evaluate_stress_withdrawal, portfolio_from_allocation_plan
from yield_pm.validation import validate_run_config

PACKAGE_VERSION = "0.1.0"


def collect_runtime_metadata(
    *,
    config: Optional[RunConfig] = None,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """Record reproducible runtime environment and configuration metadata."""
    return {
        "package_name": "on-chain-yield-portfolio-manager",
        "package_version": PACKAGE_VERSION,
        "schema_version": SCHEMA_VERSION,
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "polars_available": TabularExportAdapter.polars_available(),
        "seed": seed if seed is not None else (config.seed if config is not None else None),
        "config_id": config.config_id if config is not None else None,
        "config_digest": canonical_digest(config.to_dict()) if config is not None else None,
    }


@dataclass
class DiagnosticLog:
    """Structured event log and diagnostic counters for auditability and replay."""

    counters: Dict[str, int] = field(default_factory=dict)
    events: List[Dict[str, Any]] = field(default_factory=list)

    def inc(self, name: str, delta: int = 1) -> None:
        self.counters[name] = self.counters.get(name, 0) + delta

    def record(self, event: str, **fields: Any) -> None:
        self.events.append({"event": event, **fields})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "counters": dict(self.counters),
            "events": list(self.events),
        }


@dataclass(frozen=True)
class RunResult:
    """Complete deterministic run bundle suitable for machine-readable reporting and replay."""

    run_id: str
    runtime_metadata: Dict[str, Any]
    allocation_plan: AllocationPlan
    stress_reports: Sequence[StressWithdrawalReport]
    proposal: PaperProposal
    diagnostics: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "runtime_metadata": dict(self.runtime_metadata),
            "allocation_plan": self.allocation_plan.to_dict(),
            "stress_reports": [sr.to_dict() for sr in self.stress_reports],
            "proposal": self.proposal.to_dict(),
            "diagnostics": dict(self.diagnostics),
        }


class YieldPortfolioEngine:
    """Orchestrates allocation, stress withdrawal evaluation, and paper proposal generation."""

    def __init__(self, config: RunConfig) -> None:
        validate_run_config(config)
        self.config = config

    def run(
        self,
        *,
        portfolio: PortfolioBalance,
        markets: Sequence[LendingMarketSnapshot],
        scenarios: Sequence[RiskScenario] = (),
        strict_oracle: bool = True,
        stress_target_portfolio: bool = True,
    ) -> RunResult:
        """Execute end-to-end allocation, stress evaluation, and paper proposal generation."""
        diag = DiagnosticLog()
        diag.inc("markets_received", len(markets))
        diag.record(
            "run_started",
            portfolio_id=portfolio.portfolio_id,
            config_id=self.config.config_id,
            total_portfolio_units=portfolio.total_units,
            market_count=len(markets),
            scenario_count=len(scenarios),
        )

        plan = compute_allocation(
            portfolio=portfolio,
            markets=markets,
            constraints=self.config.constraints,
            horizon_days=self.config.horizon_days,
            compounding_periods_per_year=self.config.compounding_periods_per_year,
            strict_oracle=strict_oracle,
        )
        diag.inc("allocations_computed", 1)
        diag.inc("markets_allocated", sum(1 for e in plan.entries if e.target_units > 0))
        diag.inc("markets_excluded", len(plan.diagnostics.get("excluded_markets", {})))
        diag.record(
            "allocation_completed",
            deployed_units=plan.deployed_units,
            target_idle_units=plan.target_idle_units,
            portfolio_net_apy_bps=plan.portfolio_net_apy_bps,
            conservation_delta_units=plan.conservation_delta_units,
        )

        # Evaluate stress withdrawals on the proposed target portfolio (default) or current portfolio
        stress_subject = portfolio_from_allocation_plan(plan) if stress_target_portfolio else portfolio
        stress_reports: List[StressWithdrawalReport] = []
        for scenario in scenarios:
            sr = evaluate_stress_withdrawal(
                portfolio=stress_subject,
                markets=markets,
                scenario=scenario,
                max_oracle_staleness_sec=self.config.constraints.max_oracle_staleness_sec,
            )
            stress_reports.append(sr)
            diag.inc("stress_scenarios_evaluated", 1)
            if sr.total_unredeemable_units > 0:
                diag.inc("stress_scenarios_with_unredeemable_balances", 1)
            diag.record(
                "stress_evaluated",
                scenario_id=sr.scenario_id,
                requested_redemption_units=sr.requested_redemption_units,
                total_net_redeemed_units=sr.total_net_redeemed_units,
                total_unredeemable_units=sr.total_unredeemable_units,
                liquidity_coverage_bps=sr.liquidity_coverage_bps,
            )

        proposal = build_paper_proposal(
            plan=plan,
            markets=markets,
            config=self.config,
            stress_reports=stress_reports,
        )
        diag.inc("proposals_generated", 1)
        diag.inc("paper_actions_generated", len(proposal.actions))
        diag.record("proposal_generated", proposal_id=proposal.proposal_id, status=proposal.status)

        run_id = "run-" + canonical_digest(
            {
                "proposal_id": proposal.proposal_id,
                "stress_ids": [sr.scenario_id for sr in stress_reports],
                "stress_unredeemable": [sr.total_unredeemable_units for sr in stress_reports],
            }
        )[:16]

        return RunResult(
            run_id=run_id,
            runtime_metadata=collect_runtime_metadata(config=self.config),
            allocation_plan=plan,
            stress_reports=tuple(stress_reports),
            proposal=proposal,
            diagnostics=diag.to_dict(),
        )


def compare_against_reference_oracle(
    plan: AllocationPlan,
    expected_oracle: Dict[str, Any],
    *,
    unit_tolerance: int = 0,
    bps_tolerance: int = 0,
) -> Dict[str, Any]:
    """Compare an AllocationPlan against a hand-calculated reference oracle with explicit tolerances."""
    discrepancies: List[Dict[str, Any]] = []
    entry_map = {e.market_id: e for e in plan.entries}

    for market_id, exp_units in expected_oracle.get("allocations", {}).items():
        actual = entry_map[market_id].target_units if market_id in entry_map else 0
        diff = actual - int(exp_units)
        if abs(diff) > unit_tolerance:
            discrepancies.append(
                {"metric": f"allocations.{market_id}", "expected": int(exp_units), "actual": actual, "diff": diff}
            )

    for market_id, exp_net in expected_oracle.get("per_market_net_yield_units", {}).items():
        actual = entry_map[market_id].net_yield_units if market_id in entry_map else 0
        diff = actual - int(exp_net)
        if abs(diff) > unit_tolerance:
            discrepancies.append(
                {
                    "metric": f"per_market_net_yield_units.{market_id}",
                    "expected": int(exp_net),
                    "actual": actual,
                    "diff": diff,
                }
            )

    scalar_checks = [
        ("target_idle_units", plan.target_idle_units, unit_tolerance),
        ("total_portfolio_units", plan.total_portfolio_units, unit_tolerance),
        ("total_gross_yield_units", plan.total_gross_yield_units, unit_tolerance),
        ("total_protocol_fee_units", plan.total_protocol_fee_units, unit_tolerance),
        ("total_gas_cost_units", plan.total_gas_cost_units, unit_tolerance),
        ("total_net_yield_units", plan.total_net_yield_units, unit_tolerance),
        ("portfolio_net_apy_bps", plan.portfolio_net_apy_bps, bps_tolerance),
    ]
    for name, actual, tol in scalar_checks:
        if name in expected_oracle:
            exp = int(expected_oracle[name])
            diff = actual - exp
            if abs(diff) > tol:
                discrepancies.append({"metric": name, "expected": exp, "actual": actual, "diff": diff})

    return {
        "passed": len(discrepancies) == 0,
        "unit_tolerance": unit_tolerance,
        "bps_tolerance": bps_tolerance,
        "discrepancies": discrepancies,
    }
