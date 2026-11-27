"""Approval-bound paper proposal generator with deterministic content-addressed IDs.

Never signs, broadcasts, or executes live on-chain transactions.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Sequence

from yield_pm.models import (
    SCHEMA_VERSION,
    AllocationPlan,
    ChainContext,
    LendingMarketSnapshot,
    PaperAction,
    PaperProposal,
    RunConfig,
    StressWithdrawalReport,
)

PAPER_ONLY_DISCLAIMER = (
    "PAPER RESEARCH PROPOSAL ONLY. Live execution, funded wallets, and transaction signing "
    "are permanently disabled in this prototype. Yield is variable and protocol losses are possible; "
    "human approval and independent security/risk review are required before any operational action."
)


def canonical_digest(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over canonical JSON."""
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def build_paper_proposal(
    *,
    plan: AllocationPlan,
    markets: Sequence[LendingMarketSnapshot],
    config: RunConfig,
    stress_reports: Sequence[StressWithdrawalReport] = (),
) -> PaperProposal:
    """Generate an approval-bound paper rebalancing proposal from an AllocationPlan and stress results."""
    market_map = {m.market_id: m for m in markets}

    # Build ordered actions: WITHDRAW first to free liquidity, then DEPOSIT, then HOLD for transparency
    withdraw_actions: List[PaperAction] = []
    deposit_actions: List[PaperAction] = []
    hold_actions: List[PaperAction] = []

    for entry in sorted(plan.entries, key=lambda e: e.market_id):
        market = market_map[entry.market_id]
        if entry.delta_units < 0:
            withdraw_actions.append(
                PaperAction(
                    sequence=0,
                    action_type="WITHDRAW",
                    market_id=entry.market_id,
                    protocol_id=entry.protocol_id,
                    asset_symbol=plan.base_asset.symbol,
                    amount_units=abs(entry.delta_units),
                    estimated_gas_units_quote=(
                        market.exit_gas_units_quote if entry.target_units == 0 else market.rebalance_gas_units_quote
                    ),
                    max_exit_fee_bps=market.withdrawal.exit_fee_bps,
                    rationale=(
                        f"Reduce exposure from {entry.current_units} to {entry.target_units} base units "
                        f"(reason: {entry.exclusion_reason or ','.join(entry.binding_constraints) or 'rebalance'})"
                    ),
                )
            )
        elif entry.delta_units > 0:
            deposit_actions.append(
                PaperAction(
                    sequence=0,
                    action_type="DEPOSIT",
                    market_id=entry.market_id,
                    protocol_id=entry.protocol_id,
                    asset_symbol=plan.base_asset.symbol,
                    amount_units=entry.delta_units,
                    estimated_gas_units_quote=(
                        market.entry_gas_units_quote if entry.current_units == 0 else market.rebalance_gas_units_quote
                    ),
                    max_exit_fee_bps=market.withdrawal.exit_fee_bps,
                    rationale=(
                        f"Increase exposure from {entry.current_units} to {entry.target_units} base units "
                        f"(expected net APY {entry.net_apy_bps} bps, risk-adj {entry.risk_adjusted_net_apy_bps} bps)"
                    ),
                )
            )
        elif entry.target_units > 0:
            hold_actions.append(
                PaperAction(
                    sequence=0,
                    action_type="HOLD",
                    market_id=entry.market_id,
                    protocol_id=entry.protocol_id,
                    asset_symbol=plan.base_asset.symbol,
                    amount_units=entry.target_units,
                    estimated_gas_units_quote=0,
                    max_exit_fee_bps=market.withdrawal.exit_fee_bps,
                    rationale=f"Maintain existing position of {entry.target_units} base units",
                )
            )

    ordered: List[PaperAction] = []
    for idx, act in enumerate(withdraw_actions + deposit_actions + hold_actions, start=1):
        ordered.append(
            PaperAction(
                sequence=idx,
                action_type=act.action_type,
                market_id=act.market_id,
                protocol_id=act.protocol_id,
                asset_symbol=act.asset_symbol,
                amount_units=act.amount_units,
                estimated_gas_units_quote=act.estimated_gas_units_quote,
                max_exit_fee_bps=act.max_exit_fee_bps,
                rationale=act.rationale,
            )
        )

    # Deduplicate chain contexts stably
    seen_chains: Dict[str, ChainContext] = {}
    for m in markets:
        key = f"{m.chain.chain_id}:{m.chain.block_number}:{m.chain.finality.value}"
        seen_chains[key] = m.chain
    chain_contexts = tuple(seen_chains[k] for k in sorted(seen_chains))

    stress_summaries = tuple(
        {
            "scenario_id": sr.scenario_id,
            "scenario_name": sr.scenario_name,
            "requested_redemption_units": sr.requested_redemption_units,
            "total_net_redeemed_units": sr.total_net_redeemed_units,
            "total_unredeemable_units": sr.total_unredeemable_units,
            "redemption_shortfall_units": sr.redemption_shortfall_units,
            "liquidity_coverage_bps": sr.liquidity_coverage_bps,
            "unredeemable_share_bps": sr.unredeemable_share_bps,
            "stressed_portfolio_net_apy_bps": sr.stressed_portfolio_net_apy_bps,
        }
        for sr in stress_reports
    )

    warnings: List[str] = []
    for sr in stress_reports:
        if sr.total_unredeemable_units > 0:
            warnings.append(
                f"Stress scenario '{sr.scenario_id}' leaves {sr.total_unredeemable_units} base units "
                f"({sr.unredeemable_share_bps} bps) unredeemable (coverage {sr.liquidity_coverage_bps} bps)."
            )
        if sr.total_principal_loss_units > 0:
            warnings.append(
                f"Stress scenario '{sr.scenario_id}' incurs {sr.total_principal_loss_units} base units "
                f"of simulated principal loss."
            )

    policy_checks = (
        {
            "check": "portfolio_conservation",
            "passed": plan.conservation_delta_units == 0,
            "detail": f"conservation_delta_units={plan.conservation_delta_units}",
        },
        {
            "check": "idle_reserve_within_bounds",
            "passed": config.constraints.min_idle_reserve_bps <= plan.idle_weight_bps <= config.constraints.max_idle_reserve_bps
            or plan.target_idle_units >= (plan.total_portfolio_units * config.constraints.min_idle_reserve_bps + 9999) // 10000,
            "detail": f"idle_weight_bps={plan.idle_weight_bps}",
        },
        {
            "check": "protocol_concentration_within_cap",
            "passed": all(w <= config.constraints.max_protocol_weight_bps for w in plan.protocol_weights_bps.values()),
            "detail": f"max_observed_protocol_weight_bps={max(plan.protocol_weights_bps.values(), default=0)}",
        },
        {
            "check": "paper_only_execution_guard",
            "passed": config.execution_mode == "PAPER_ONLY",
            "detail": f"execution_mode={config.execution_mode}",
        },
    )

    input_digest = canonical_digest(
        {
            "portfolio_id": plan.portfolio_id,
            "as_of_utc": plan.as_of_utc,
            "total_portfolio_units": plan.total_portfolio_units,
            "markets": [m.to_dict() for m in sorted(markets, key=lambda x: x.market_id)],
        }
    )
    config_digest = canonical_digest(config.to_dict())
    proposal_id = "prop-" + canonical_digest(
        {
            "schema_version": SCHEMA_VERSION,
            "input_digest": input_digest,
            "config_digest": config_digest,
            "actions": [a.to_dict() for a in ordered],
        }
    )[:16]

    allocation_summary = {
        "total_portfolio_units": plan.total_portfolio_units,
        "deployed_units": plan.deployed_units,
        "target_idle_units": plan.target_idle_units,
        "idle_weight_bps": plan.idle_weight_bps,
        "total_gross_yield_units": plan.total_gross_yield_units,
        "total_protocol_fee_units": plan.total_protocol_fee_units,
        "total_gas_cost_units": plan.total_gas_cost_units,
        "total_net_yield_units": plan.total_net_yield_units,
        "portfolio_gross_apy_bps": plan.portfolio_gross_apy_bps,
        "portfolio_net_apy_bps": plan.portfolio_net_apy_bps,
        "portfolio_risk_adjusted_apy_bps": plan.portfolio_risk_adjusted_apy_bps,
        "protocol_weights_bps": dict(plan.protocol_weights_bps),
    }

    return PaperProposal(
        schema_version=SCHEMA_VERSION,
        proposal_id=proposal_id,
        status="PENDING_APPROVAL",
        execution_mode="PAPER_ONLY",
        live_execution_disabled=True,
        approval_required=True,
        approver_signoffs_required=config.approver_signoffs_required,
        created_at_utc=plan.as_of_utc,
        portfolio_id=plan.portfolio_id,
        config_id=config.config_id,
        input_digest=input_digest,
        config_digest=config_digest,
        chain_contexts=chain_contexts,
        actions=tuple(ordered),
        allocation_summary=allocation_summary,
        stress_summaries=stress_summaries,
        policy_checks=policy_checks,
        warnings=tuple(warnings),
        disclaimer=PAPER_ONLY_DISCLAIMER,
    )
