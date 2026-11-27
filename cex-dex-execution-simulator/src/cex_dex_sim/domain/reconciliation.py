"""Cross-venue leg reconciliation and net execution shortfall accounting.

Guarantees:
- Every execution intent reaches either RECONCILED, REJECTED_BOTH_LEGS, or an explicit
  UNRESOLVED_* state with concrete reasons. No leg is silently dropped.
- Reports net cost including CEX fees, DEX LP fees, gas, and settlement-window drift.
"""

from __future__ import annotations

from typing import List, Optional

from cex_dex_sim.domain.models import (
    FinalityState,
    LegExecution,
    LegStatus,
    ReconciliationRecord,
    ReconciliationStatus,
    Side,
)
from cex_dex_sim.domain.units import compute_quote_atomic


def _signed_base_delta(leg: LegExecution) -> int:
    """Positive for BUY (acquired base), negative for SELL (sold base)."""
    if leg.status not in (LegStatus.FILLED, LegStatus.PARTIAL_FILL):
        return 0
    if leg.venue_type.value == "dex" and leg.finality_state not in (
        FinalityState.CONFIRMED,
        FinalityState.FINALIZED,
    ):
        # Unfinalized or reorged DEX leg is NOT settled base inventory
        return 0
    return leg.filled_base_atomic if leg.side == Side.BUY else -leg.filled_base_atomic


def _signed_quote_cashflow(leg: LegExecution) -> int:
    """Net quote cashflow including fees and gas (positive = inflow, negative = outflow)."""
    if leg.status in (LegStatus.FILLED, LegStatus.PARTIAL_FILL):
        if leg.venue_type.value == "dex" and leg.finality_state not in (
            FinalityState.CONFIRMED,
            FinalityState.FINALIZED,
        ):
            # Reorged or still-unconfirmed DEX leg has no finalized quote swap cashflow
            return 0
        if leg.side == Side.BUY:
            return -leg.net_quote_atomic
        return leg.net_quote_atomic
    # Reverted on-chain transaction still incurs burned gas if gas_cost_quote_atomic > 0
    if leg.gas_cost_quote_atomic > 0 and leg.reject_reason == "SLIPPAGE_LIMIT_EXCEEDED":
        return -leg.gas_cost_quote_atomic
    return 0


def reconcile_intent(
    intent_id: str,
    cex_leg: LegExecution,
    dex_leg: LegExecution,
    *,
    base_decimals: int,
    quote_decimals: int,
    reference_mid_price_e8: Optional[int],
    mark_price_e8: Optional[int],
) -> ReconciliationRecord:
    """Reconcile paired CEX and DEX legs into a deterministic ReconciliationRecord."""
    unresolved_reasons: List[str] = []

    cex_filled = cex_leg.status in (LegStatus.FILLED, LegStatus.PARTIAL_FILL)
    dex_finalized = (
        dex_leg.status in (LegStatus.FILLED, LegStatus.PARTIAL_FILL)
        and dex_leg.finality_state in (FinalityState.CONFIRMED, FinalityState.FINALIZED)
    )

    if cex_leg.status == LegStatus.REJECTED and dex_leg.status == LegStatus.REJECTED:
        status = ReconciliationStatus.REJECTED_BOTH_LEGS
    elif dex_leg.finality_state == FinalityState.REORGED or dex_leg.status == LegStatus.REORGED:
        status = ReconciliationStatus.UNRESOLVED_REORGED
        unresolved_reasons.append(
            f"DEX leg {dex_leg.leg_id} ended in REORGED state (reorgs={dex_leg.reorg_count})"
        )
        if cex_filled:
            unresolved_reasons.append(
                f"CEX leg {cex_leg.leg_id} filled {cex_leg.filled_base_atomic} base leaving unhedged residual"
            )
    elif dex_leg.finality_state in (FinalityState.PENDING_MEMPOOL, FinalityState.INCLUDED_UNCONFIRMED) or (
        dex_leg.status == LegStatus.UNRESOLVED
    ):
        status = ReconciliationStatus.UNRESOLVED_PENDING_FINALITY
        unresolved_reasons.append(
            f"DEX leg {dex_leg.leg_id} did not reach finality "
            f"(state={dex_leg.finality_state.value}, confirmations={dex_leg.confirmations}/{dex_leg.required_confirmations})"
        )
    elif cex_filled and dex_finalized:
        net_base = _signed_base_delta(cex_leg) + _signed_base_delta(dex_leg)
        if net_base != 0:
            status = ReconciliationStatus.UNRESOLVED_ONE_LEG
            unresolved_reasons.append(
                f"Residual base imbalance of {net_base} atomic units between CEX and DEX fills"
            )
        else:
            status = ReconciliationStatus.RECONCILED
    else:
        status = ReconciliationStatus.UNRESOLVED_ONE_LEG
        if cex_filled and not dex_finalized:
            unresolved_reasons.append(
                f"CEX leg filled ({cex_leg.filled_base_atomic}) while DEX leg {dex_leg.status.value} "
                f"({dex_leg.reject_reason or dex_leg.finality_state.value})"
            )
        elif dex_finalized and not cex_filled:
            unresolved_reasons.append(
                f"DEX leg finalized ({dex_leg.filled_base_atomic}) while CEX leg {cex_leg.status.value} "
                f"({cex_leg.reject_reason})"
            )
        else:
            unresolved_reasons.append(
                f"Neither leg finalized cleanly: CEX={cex_leg.status.value}, DEX={dex_leg.status.value}"
            )

    net_base_residual = _signed_base_delta(cex_leg) + _signed_base_delta(dex_leg)
    realized_quote_pnl = _signed_quote_cashflow(cex_leg) + _signed_quote_cashflow(dex_leg)

    # Mark any unhedged residual base inventory at mark_price_e8 so net PnL / shortfall is transparent
    mtm_residual_quote = 0
    if net_base_residual != 0 and mark_price_e8 is not None:
        abs_val = compute_quote_atomic(
            abs(net_base_residual),
            mark_price_e8,
            base_decimals,
            quote_decimals,
            round_up=(net_base_residual < 0),
        )
        mtm_residual_quote = abs_val if net_base_residual > 0 else -abs_val

    net_quote_pnl = realized_quote_pnl + mtm_residual_quote
    # Net execution shortfall is defined as negative net_quote_pnl (positive = total cost/shortfall)
    net_shortfall = -net_quote_pnl

    total_fee_quote = cex_leg.fee_quote_atomic + dex_leg.fee_quote_atomic
    total_gas_quote = dex_leg.gas_cost_quote_atomic

    # Settlement delay: span from intent submission until latest leg settlement (or execution if unresolved)
    end_times = [
        ts
        for ts in (cex_leg.settled_at_ms, dex_leg.settled_at_ms, cex_leg.executed_at_ms, dex_leg.executed_at_ms)
        if ts is not None
    ]
    settlement_delay_ms = max(0, max(end_times) - cex_leg.submitted_at_ms) if end_times else 0

    return ReconciliationRecord(
        intent_id=intent_id,
        status=status,
        cex_leg=cex_leg,
        dex_leg=dex_leg,
        net_base_residual_atomic=net_base_residual,
        net_quote_pnl_atomic=net_quote_pnl,
        total_fee_quote_atomic=total_fee_quote,
        total_gas_quote_atomic=total_gas_quote,
        settlement_delay_ms=settlement_delay_ms,
        reference_mid_price_e8=reference_mid_price_e8,
        net_execution_shortfall_quote_atomic=net_shortfall,
        unresolved_reasons=unresolved_reasons,
    )
