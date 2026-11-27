"""Core discrete-event CEX-DEX execution simulator.

Orchestrates normalized venue clock events, quote staleness validation, decimal
consistency enforcement, CEX order book fills, DEX constant-product swaps,
confirmation delays, chain reorgs, pending settlements, inventory tracking,
and cross-venue reconciliation.
"""

from __future__ import annotations

import hashlib
import json
import platform
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from cex_dex_sim import __schema_version__, __version__
from cex_dex_sim.domain.cex_math import compute_book_mid_price_e8, simulate_cex_fill
from cex_dex_sim.domain.clock import ClockNormalizer, normalize_event_stream
from cex_dex_sim.domain.dex_math import compute_gas_cost, compute_pool_spot_price_e8, simulate_dex_swap
from cex_dex_sim.domain.inventory import InventoryExposurePoint, InventoryLedger
from cex_dex_sim.domain.models import (
    CexOrderBookSnapshot,
    DexPoolState,
    ExecutionIntent,
    FinalityState,
    GasSnapshot,
    LegExecution,
    LegStatus,
    NormalizedEvent,
    OrderBookLevel,
    OrderTimeInForce,
    PendingSettlement,
    ReconciliationRecord,
    ReconciliationStatus,
    Side,
    SimulationConfig,
    VenueQuote,
    VenueType,
)
from cex_dex_sim.domain.reconciliation import reconcile_intent
from cex_dex_sim.domain.units import TokenRegistry, bps_fee_ceil, compute_quote_atomic, parse_price_scaled
from cex_dex_sim.engine.scheduler import create_scheduler, is_simpy_available
from cex_dex_sim.errors import (
    InsufficientInventoryError,
    SchemaValidationError,
    UnsupportedInputError,
)


def _stable_hash(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass
class SimulationResult:
    """Complete deterministic output contract for a simulation run."""

    schema_version: str
    run_id: str
    scenario_id: str
    config_id: str
    seed: int
    scheduler_backend: str
    input_sha256: str
    config_sha256: str
    reconciliations: List[ReconciliationRecord]
    pending_settlements: List[PendingSettlement]
    inventory_initial: Dict[str, Dict[str, Dict[str, int]]]
    inventory_final: Dict[str, Dict[str, Dict[str, int]]]
    exposure_history: List[InventoryExposurePoint]
    counters: Dict[str, int]
    structured_logs: List[Dict[str, Any]]
    venue_quotes: List[VenueQuote]
    runtime_metadata: Dict[str, Any]
    summary: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "config_id": self.config_id,
            "seed": self.seed,
            "scheduler_backend": self.scheduler_backend,
            "input_sha256": self.input_sha256,
            "config_sha256": self.config_sha256,
            "summary": self.summary,
            "counters": dict(sorted(self.counters.items())),
            "inventory_initial": self.inventory_initial,
            "inventory_final": self.inventory_final,
            "reconciliations": [
                {
                    "intent_id": r.intent_id,
                    "status": r.status.value,
                    "net_base_residual_atomic": r.net_base_residual_atomic,
                    "net_quote_pnl_atomic": r.net_quote_pnl_atomic,
                    "total_fee_quote_atomic": r.total_fee_quote_atomic,
                    "total_gas_quote_atomic": r.total_gas_quote_atomic,
                    "settlement_delay_ms": r.settlement_delay_ms,
                    "reference_mid_price_e8": r.reference_mid_price_e8,
                    "net_execution_shortfall_quote_atomic": r.net_execution_shortfall_quote_atomic,
                    "unresolved_reasons": list(r.unresolved_reasons),
                    "cex_leg": _leg_to_dict(r.cex_leg),
                    "dex_leg": _leg_to_dict(r.dex_leg),
                }
                for r in self.reconciliations
            ],
            "pending_settlements": [
                {
                    "settlement_id": s.settlement_id,
                    "intent_id": s.intent_id,
                    "leg_id": s.leg_id,
                    "venue": s.venue,
                    "asset_symbol": s.asset_symbol,
                    "direction": s.direction,
                    "amount_atomic": s.amount_atomic,
                    "created_at_ms": s.created_at_ms,
                    "expected_finality_ms": s.expected_finality_ms,
                    "settled_at_ms": s.settled_at_ms,
                    "finality_state": s.finality_state.value,
                    "resolved": s.resolved,
                    "resolution_note": s.resolution_note,
                }
                for s in self.pending_settlements
            ],
            "exposure_history": [
                {
                    "timestamp_ms": pt.timestamp_ms,
                    "asset_symbol": pt.asset_symbol,
                    "net_delta_atomic": pt.net_delta_atomic,
                    "unhedged_abs_atomic": pt.unhedged_abs_atomic,
                    "pending_in_atomic": pt.pending_in_atomic,
                    "pending_out_atomic": pt.pending_out_atomic,
                    "reason": pt.reason,
                }
                for pt in self.exposure_history
            ],
            "venue_quotes": [
                {
                    "venue": q.venue,
                    "venue_type": q.venue_type.value,
                    "base_symbol": q.base_symbol,
                    "quote_symbol": q.quote_symbol,
                    "side": q.side.value,
                    "base_qty_atomic": q.base_qty_atomic,
                    "estimated_quote_atomic": q.estimated_quote_atomic,
                    "effective_price_e8": q.effective_price_e8,
                    "quote_timestamp_ms": q.quote_timestamp_ms,
                    "evaluated_at_ms": q.evaluated_at_ms,
                    "age_ms": q.age_ms,
                    "fee_quote_atomic": q.fee_quote_atomic,
                    "gas_quote_atomic": q.gas_quote_atomic,
                }
                for q in self.venue_quotes
            ],
            "structured_logs": self.structured_logs,
            "runtime_metadata": self.runtime_metadata,
        }
        # Logical output hash excludes runtime_metadata so reruns on different hosts match logically
        logical_view = {k: v for k, v in payload.items() if k != "runtime_metadata"}
        payload["logical_output_sha256"] = _stable_hash(logical_view)
        return payload


def _leg_to_dict(leg: LegExecution) -> Dict[str, Any]:
    return {
        "leg_id": leg.leg_id,
        "intent_id": leg.intent_id,
        "venue": leg.venue,
        "venue_type": leg.venue_type.value,
        "side": leg.side.value,
        "base_symbol": leg.base_symbol,
        "quote_symbol": leg.quote_symbol,
        "requested_base_atomic": leg.requested_base_atomic,
        "filled_base_atomic": leg.filled_base_atomic,
        "gross_quote_atomic": leg.gross_quote_atomic,
        "fee_quote_atomic": leg.fee_quote_atomic,
        "gas_cost_native_atomic": leg.gas_cost_native_atomic,
        "gas_cost_quote_atomic": leg.gas_cost_quote_atomic,
        "net_quote_atomic": leg.net_quote_atomic,
        "effective_price_e8": leg.effective_price_e8,
        "submitted_at_ms": leg.submitted_at_ms,
        "executed_at_ms": leg.executed_at_ms,
        "settled_at_ms": leg.settled_at_ms,
        "status": leg.status.value,
        "finality_state": leg.finality_state.value,
        "confirmations": leg.confirmations,
        "required_confirmations": leg.required_confirmations,
        "reject_reason": leg.reject_reason,
        "reorg_count": leg.reorg_count,
        "quote_age_ms": leg.quote_age_ms,
    }


@dataclass
class _InFlightDexContext:
    intent: ExecutionIntent
    dex_leg: LegExecution
    pre_swap_pool: DexPoolState
    outbound_asset: str
    outbound_amount: int
    inbound_asset: str
    inbound_amount: int
    gas_native_symbol: str
    gas_native_amount: int
    out_settlement: PendingSettlement
    in_settlement: PendingSettlement
    reorged: bool = False
    finalized: bool = False


class ExecutionSimulator:
    """Deterministic discrete-event CEX-DEX execution and settlement simulator."""

    def __init__(
        self,
        config: SimulationConfig,
        registry: TokenRegistry,
        *,
        config_sha256: str = "",
    ) -> None:
        self._config = config
        self._registry = registry
        self._config_sha256 = config_sha256 or _stable_hash(
            {
                "config_id": config.config_id,
                "seed": config.seed,
                "quote_max_age_ms": config.quote_max_age_ms,
                "confirmation_blocks_required": config.confirmation_blocks_required,
                "block_time_ms": config.block_time_ms,
                "settlement_timeout_ms": config.settlement_timeout_ms,
                "clock_offsets_ms": config.clock_offsets_ms,
            }
        )

    def run_scenario(
        self,
        *,
        scenario_id: str,
        initial_balances: Mapping[str, Mapping[str, int]],
        raw_events: List[Mapping[str, Any]],
        simulation_end_ms: Optional[int] = None,
        input_sha256: str = "",
    ) -> SimulationResult:
        """Execute a full scenario replay deterministically from canonical inputs."""
        if not scenario_id:
            raise SchemaValidationError("scenario_id must be non-empty")

        normalizer = ClockNormalizer(self._config.clock_offsets_ms)
        events = normalize_event_stream(raw_events, normalizer)
        ledger = InventoryLedger(initial_balances)
        initial_snapshot = ledger.snapshot()

        scheduler = create_scheduler(self._config.scheduler_backend)

        cex_books: Dict[str, CexOrderBookSnapshot] = {}
        dex_pools: Dict[str, DexPoolState] = {}
        gas_by_chain: Dict[int, GasSnapshot] = {}

        intents_in_order: List[Tuple[ExecutionIntent, LegExecution, LegExecution, Optional[int]]] = []
        pending_settlements: List[PendingSettlement] = []
        in_flight_dex: Dict[str, _InFlightDexContext] = {}
        venue_quotes: List[VenueQuote] = []
        structured_logs: List[Dict[str, Any]] = []
        counters: Dict[str, int] = {
            "events_processed": 0,
            "cex_book_updates": 0,
            "dex_pool_updates": 0,
            "gas_updates": 0,
            "intents_received": 0,
            "cex_fills": 0,
            "cex_partial_fills": 0,
            "cex_rejections": 0,
            "dex_swaps_included": 0,
            "dex_swaps_finalized": 0,
            "dex_rejections": 0,
            "dex_drops": 0,
            "chain_reorgs": 0,
            "stale_quote_rejections": 0,
            "inventory_rejections": 0,
            "settlement_timeouts": 0,
        }

        def log_event(level: str, event_name: str, **fields: Any) -> None:
            entry: Dict[str, Any] = {
                "timestamp_ms": scheduler.now_ms,
                "level": level,
                "event": event_name,
            }
            entry.update(fields)
            structured_logs.append(entry)

        def parse_cex_book(ev: NormalizedEvent) -> CexOrderBookSnapshot:
            p = ev.payload
            venue = ev.venue
            if venue not in self._config.venues or self._config.venues[venue].venue_type != VenueType.CEX:
                raise UnsupportedInputError(
                    f"Unsupported or unconfigured CEX venue: {venue!r}",
                    details={"venue": venue, "event_id": ev.event_id},
                )
            base_sym = str(p["base_symbol"])
            quote_sym = str(p["quote_symbol"])
            base_dec = int(p["base_decimals"])
            quote_dec = int(p["quote_decimals"])
            self._registry.validate_decimals(
                base_sym, base_dec, context=f"cex_book:{venue}:{ev.event_id}", strict=self._config.enforce_strict_decimals
            )
            self._registry.validate_decimals(
                quote_sym, quote_dec, context=f"cex_book:{venue}:{ev.event_id}", strict=self._config.enforce_strict_decimals
            )
            bids = tuple(
                sorted(
                    (
                        OrderBookLevel(
                            price_e8=parse_price_scaled(lvl["price"]),
                            size_base_atomic=int(lvl["size_base_atomic"]),
                        )
                        for lvl in p.get("bids", [])
                    ),
                    key=lambda x: x.price_e8,
                    reverse=True,
                )
            )
            asks = tuple(
                sorted(
                    (
                        OrderBookLevel(
                            price_e8=parse_price_scaled(lvl["price"]),
                            size_base_atomic=int(lvl["size_base_atomic"]),
                        )
                        for lvl in p.get("asks", [])
                    ),
                    key=lambda x: x.price_e8,
                )
            )
            return CexOrderBookSnapshot(
                event_id=ev.event_id,
                venue=venue,
                base_symbol=base_sym,
                quote_symbol=quote_sym,
                base_decimals=base_dec,
                quote_decimals=quote_dec,
                venue_timestamp_ms=ev.venue_timestamp_ms,
                canonical_timestamp_ms=ev.canonical_timestamp_ms,
                bids=bids,
                asks=asks,
            )

        def parse_dex_pool(ev: NormalizedEvent) -> DexPoolState:
            p = ev.payload
            venue = ev.venue
            if venue not in self._config.venues or self._config.venues[venue].venue_type != VenueType.DEX:
                raise UnsupportedInputError(
                    f"Unsupported or unconfigured DEX venue: {venue!r}",
                    details={"venue": venue, "event_id": ev.event_id},
                )
            base_sym = str(p["base_symbol"])
            quote_sym = str(p["quote_symbol"])
            base_dec = int(p["base_decimals"])
            quote_dec = int(p["quote_decimals"])
            self._registry.validate_decimals(
                base_sym, base_dec, context=f"dex_pool:{venue}:{ev.event_id}", strict=self._config.enforce_strict_decimals
            )
            self._registry.validate_decimals(
                quote_sym, quote_dec, context=f"dex_pool:{venue}:{ev.event_id}", strict=self._config.enforce_strict_decimals
            )
            res_base = int(p["reserve_base_atomic"])
            res_quote = int(p["reserve_quote_atomic"])
            if res_base <= 0 or res_quote <= 0:
                raise SchemaValidationError(
                    f"DEX pool reserves must be positive in event {ev.event_id}",
                    details={"reserve_base_atomic": res_base, "reserve_quote_atomic": res_quote},
                )
            vcfg = self._config.venues[venue]
            return DexPoolState(
                event_id=ev.event_id,
                venue=venue,
                pool_id=str(p["pool_id"]),
                chain_id=int(p.get("chain_id", vcfg.chain_id or 1)),
                block_number=int(p.get("block_number", 0)),
                base_symbol=base_sym,
                quote_symbol=quote_sym,
                base_decimals=base_dec,
                quote_decimals=quote_dec,
                reserve_base_atomic=res_base,
                reserve_quote_atomic=res_quote,
                lp_fee_bps=int(p.get("lp_fee_bps", vcfg.lp_fee_bps)),
                venue_timestamp_ms=ev.venue_timestamp_ms,
                canonical_timestamp_ms=ev.canonical_timestamp_ms,
            )

        def parse_gas(ev: NormalizedEvent) -> GasSnapshot:
            p = ev.payload
            native_sym = str(p["native_symbol"])
            native_dec = int(p["native_decimals"])
            quote_sym = str(p["quote_symbol"])
            quote_dec = int(p["quote_decimals"])
            self._registry.validate_decimals(
                native_sym, native_dec, context=f"gas_update:{ev.event_id}", strict=self._config.enforce_strict_decimals
            )
            self._registry.validate_decimals(
                quote_sym, quote_dec, context=f"gas_update:{ev.event_id}", strict=self._config.enforce_strict_decimals
            )
            return GasSnapshot(
                event_id=ev.event_id,
                chain_id=int(p["chain_id"]),
                native_symbol=native_sym,
                native_decimals=native_dec,
                quote_symbol=quote_sym,
                quote_decimals=quote_dec,
                gas_price_wei=int(p["gas_price_wei"]),
                native_price_quote_e8=parse_price_scaled(p["native_price_quote"]),
                venue_timestamp_ms=ev.venue_timestamp_ms,
                canonical_timestamp_ms=ev.canonical_timestamp_ms,
            )

        def parse_intent(ev: NormalizedEvent) -> ExecutionIntent:
            p = ev.payload
            cex_venue = str(p["cex_venue"])
            dex_venue = str(p["dex_venue"])
            if cex_venue not in self._config.venues or self._config.venues[cex_venue].venue_type != VenueType.CEX:
                raise UnsupportedInputError(f"Unsupported CEX venue in intent: {cex_venue!r}")
            if dex_venue not in self._config.venues or self._config.venues[dex_venue].venue_type != VenueType.DEX:
                raise UnsupportedInputError(f"Unsupported DEX venue in intent: {dex_venue!r}")

            try:
                cex_side = Side(str(p["cex_side"]).upper())
                dex_side = Side(str(p["dex_side"]).upper())
            except ValueError as exc:
                raise UnsupportedInputError(f"Unsupported side in intent {p.get('intent_id')}: {exc}") from exc

            tif_str = str(p.get("cex_time_in_force", "IOC" if self._config.allow_partial_cex_fills else "FOK")).upper()
            try:
                tif = OrderTimeInForce(tif_str)
            except ValueError as exc:
                raise UnsupportedInputError(f"Unsupported time_in_force {tif_str!r}") from exc

            base_qty = int(p["base_qty_atomic"])
            if base_qty <= 0:
                raise SchemaValidationError(f"Intent base_qty_atomic must be positive, got {base_qty}")

            limit_raw = p.get("cex_limit_price")
            limit_e8 = parse_price_scaled(limit_raw) if limit_raw is not None else None
            dex_vcfg = self._config.venues[dex_venue]
            return ExecutionIntent(
                intent_id=str(p["intent_id"]),
                submitted_at_ms=ev.canonical_timestamp_ms,
                base_symbol=str(p["base_symbol"]),
                quote_symbol=str(p["quote_symbol"]),
                base_qty_atomic=base_qty,
                cex_venue=cex_venue,
                cex_side=cex_side,
                dex_venue=dex_venue,
                dex_side=dex_side,
                cex_time_in_force=tif,
                cex_limit_price_e8=limit_e8,
                dex_max_slippage_bps=int(p["dex_max_slippage_bps"]) if p.get("dex_max_slippage_bps") is not None else None,
                dex_gas_units=int(p.get("dex_gas_units", dex_vcfg.default_gas_units)),
                cex_latency_ms=int(p.get("cex_latency_ms", 20)),
                dex_inclusion_delay_blocks=int(p.get("dex_inclusion_delay_blocks", 1)),
                dex_confirmation_blocks=int(p["dex_confirmation_blocks"])
                if p.get("dex_confirmation_blocks") is not None
                else None,
                force_cex_reject=bool(p.get("force_cex_reject", False)),
                force_dex_reorg=bool(p.get("force_dex_reorg", False)),
                reorg_recovery_blocks=int(p["reorg_recovery_blocks"])
                if p.get("reorg_recovery_blocks") is not None
                else None,
                force_dex_drop=bool(p.get("force_dex_drop", False)),
            )

        def _estimate_dex_required_outbound(
            pool: DexPoolState,
            gas: GasSnapshot,
            intent: ExecutionIntent,
        ) -> Tuple[str, int, str, int]:
            """Return (outbound_asset, outbound_amount, gas_native_symbol, gas_native_amount)."""
            preview = simulate_dex_swap(
                pool,
                gas,
                intent.dex_side,
                intent.base_qty_atomic,
                gas_units=intent.dex_gas_units,
                max_slippage_bps=None,
            )
            gas_native, _ = compute_gas_cost(intent.dex_gas_units, gas)
            if intent.dex_side == Side.BUY:
                return intent.quote_symbol, preview.gross_quote_atomic, gas.native_symbol, gas_native
            return intent.base_symbol, intent.base_qty_atomic, gas.native_symbol, gas_native

        def _estimate_cex_required_outbound(
            book: CexOrderBookSnapshot,
            intent: ExecutionIntent,
        ) -> Tuple[str, int]:
            vcfg = self._config.venues[intent.cex_venue]
            preview = simulate_cex_fill(
                book,
                intent.cex_side,
                intent.base_qty_atomic,
                taker_fee_bps=vcfg.taker_fee_bps,
                time_in_force=OrderTimeInForce.IOC,
                limit_price_e8=intent.cex_limit_price_e8,
            )
            if intent.cex_side == Side.BUY:
                if preview.filled_base_atomic > 0:
                    return intent.quote_symbol, preview.net_quote_atomic
                # Fallback estimate using best ask if limit prevented preview
                if book.asks:
                    est_gross = compute_quote_atomic(
                        intent.base_qty_atomic,
                        book.asks[0].price_e8,
                        book.base_decimals,
                        book.quote_decimals,
                        round_up=True,
                    )
                    return intent.quote_symbol, est_gross + bps_fee_ceil(est_gross, vcfg.taker_fee_bps)
                return intent.quote_symbol, 0
            return intent.base_symbol, intent.base_qty_atomic

        def _record_normalized_quotes(
            now_ms: int,
            book: CexOrderBookSnapshot,
            pool: DexPoolState,
            gas: GasSnapshot,
            intent: ExecutionIntent,
        ) -> None:
            vcfg = self._config.venues[intent.cex_venue]
            cex_preview = simulate_cex_fill(
                book,
                intent.cex_side,
                intent.base_qty_atomic,
                taker_fee_bps=vcfg.taker_fee_bps,
                time_in_force=OrderTimeInForce.IOC,
            )
            if cex_preview.vwap_price_e8 is not None:
                venue_quotes.append(
                    VenueQuote(
                        venue=book.venue,
                        venue_type=VenueType.CEX,
                        base_symbol=intent.base_symbol,
                        quote_symbol=intent.quote_symbol,
                        side=intent.cex_side,
                        base_qty_atomic=cex_preview.filled_base_atomic,
                        estimated_quote_atomic=cex_preview.net_quote_atomic,
                        effective_price_e8=cex_preview.vwap_price_e8,
                        quote_timestamp_ms=book.canonical_timestamp_ms,
                        evaluated_at_ms=now_ms,
                        age_ms=now_ms - book.canonical_timestamp_ms,
                        fee_quote_atomic=cex_preview.fee_quote_atomic,
                        gas_quote_atomic=0,
                    )
                )
            dex_preview = simulate_dex_swap(
                pool,
                gas,
                intent.dex_side,
                intent.base_qty_atomic,
                gas_units=intent.dex_gas_units,
            )
            if dex_preview.effective_price_e8 is not None:
                venue_quotes.append(
                    VenueQuote(
                        venue=pool.venue,
                        venue_type=VenueType.DEX,
                        base_symbol=intent.base_symbol,
                        quote_symbol=intent.quote_symbol,
                        side=intent.dex_side,
                        base_qty_atomic=dex_preview.executed_base_atomic,
                        estimated_quote_atomic=dex_preview.net_quote_atomic,
                        effective_price_e8=dex_preview.effective_price_e8,
                        quote_timestamp_ms=pool.canonical_timestamp_ms,
                        evaluated_at_ms=now_ms,
                        age_ms=now_ms - pool.canonical_timestamp_ms,
                        fee_quote_atomic=dex_preview.lp_fee_quote_atomic,
                        gas_quote_atomic=dex_preview.gas_cost_quote_atomic,
                    )
                )

        def trigger_dex_reorg(intent_id: str, reason: str) -> None:
            ctx = in_flight_dex.get(intent_id)
            if ctx is None or ctx.finalized or ctx.reorged:
                return
            ctx.reorged = True
            counters["chain_reorgs"] += 1
            ctx.dex_leg.reorg_count += 1
            ctx.dex_leg.finality_state = FinalityState.REORGED
            ctx.dex_leg.status = LegStatus.REORGED
            ctx.dex_leg.confirmations = 0

            # Restore pool state prior to the reorged swap
            dex_pools[ctx.intent.dex_venue] = ctx.pre_swap_pool

            will_retry = ctx.intent.reorg_recovery_blocks is not None
            # Roll back pending inventory cleanly (never leaving negative available!)
            ledger.rollback_pending_out(
                ctx.intent.dex_venue,
                ctx.outbound_asset,
                ctx.outbound_amount,
                return_to_reserved=will_retry,
            )
            ledger.rollback_pending_in(
                ctx.intent.dex_venue,
                ctx.inbound_asset,
                ctx.inbound_amount,
            )
            if not will_retry:
                # Also release gas native reservation if tx is abandoned after reorg
                ledger.rollback_pending_out(
                    ctx.intent.dex_venue,
                    ctx.gas_native_symbol,
                    ctx.gas_native_amount,
                    return_to_reserved=False,
                )
            else:
                ledger.rollback_pending_out(
                    ctx.intent.dex_venue,
                    ctx.gas_native_symbol,
                    ctx.gas_native_amount,
                    return_to_reserved=True,
                )

            ctx.out_settlement.finality_state = FinalityState.REORGED
            ctx.out_settlement.resolution_note = reason
            ctx.in_settlement.finality_state = FinalityState.REORGED
            ctx.in_settlement.resolution_note = reason

            ledger.record_exposure(scheduler.now_ms, ctx.intent.base_symbol, f"dex_reorg:{intent_id}")
            log_event(
                "WARNING",
                "dex_chain_reorg",
                intent_id=intent_id,
                leg_id=ctx.dex_leg.leg_id,
                reason=reason,
                will_retry=will_retry,
            )

            if will_retry and ctx.intent.reorg_recovery_blocks is not None:
                retry_delay_ms = ctx.intent.reorg_recovery_blocks * self._config.block_time_ms
                retry_ts = scheduler.now_ms + retry_delay_ms
                if retry_ts > ctx.intent.submitted_at_ms + self._config.settlement_timeout_ms:
                    counters["settlement_timeouts"] += 1
                    # Release reservations on timeout
                    ledger.release_reservation(ctx.intent.dex_venue, ctx.outbound_asset, ctx.outbound_amount)
                    ledger.release_reservation(ctx.intent.dex_venue, ctx.gas_native_symbol, ctx.gas_native_amount)
                    ctx.dex_leg.status = LegStatus.UNRESOLVED
                    ctx.dex_leg.reject_reason = "REORG_RECOVERY_TIMEOUT"
                    return
                ctx.dex_leg.finality_state = FinalityState.PENDING_MEMPOOL
                ctx.dex_leg.status = LegStatus.PENDING
                scheduler.schedule_at(
                    retry_ts,
                    lambda: _execute_dex_inclusion(
                        ctx.intent,
                        ctx.dex_leg,
                        reserved_outbound=(ctx.outbound_asset, ctx.outbound_amount),
                        reserved_gas=(ctx.gas_native_symbol, ctx.gas_native_amount),
                        is_retry=True,
                    ),
                    priority=40,
                    label=f"dex_retry_inclusion:{intent_id}",
                )

        def _execute_dex_inclusion(
            intent: ExecutionIntent,
            dex_leg: LegExecution,
            *,
            reserved_outbound: Tuple[str, int],
            reserved_gas: Tuple[str, int],
            is_retry: bool = False,
        ) -> None:
            now_ms = scheduler.now_ms
            if intent.force_dex_drop and not is_retry:
                counters["dex_drops"] += 1
                counters["dex_rejections"] += 1
                dex_leg.status = LegStatus.REJECTED
                dex_leg.finality_state = FinalityState.DROPPED
                dex_leg.reject_reason = "MEMPOOL_DROPPED"
                dex_leg.executed_at_ms = now_ms
                ledger.release_reservation(intent.dex_venue, reserved_outbound[0], reserved_outbound[1])
                ledger.release_reservation(intent.dex_venue, reserved_gas[0], reserved_gas[1])
                ledger.record_exposure(now_ms, intent.base_symbol, f"dex_dropped:{intent.intent_id}")
                log_event("WARNING", "dex_tx_dropped", intent_id=intent.intent_id, leg_id=dex_leg.leg_id)
                return

            pool = dex_pools.get(intent.dex_venue)
            if pool is None:
                raise SchemaValidationError(f"Missing DEX pool state for venue {intent.dex_venue!r}")
            gas = gas_by_chain.get(pool.chain_id)
            if gas is None:
                raise SchemaValidationError(f"Missing gas snapshot for chain_id {pool.chain_id}")

            swap_res = simulate_dex_swap(
                pool,
                gas,
                intent.dex_side,
                intent.base_qty_atomic,
                gas_units=intent.dex_gas_units,
                max_slippage_bps=intent.dex_max_slippage_bps,
            )

            if swap_res.status != LegStatus.FILLED:
                counters["dex_rejections"] += 1
                dex_leg.status = LegStatus.REJECTED
                dex_leg.finality_state = FinalityState.FAILED
                dex_leg.reject_reason = swap_res.reject_reason
                dex_leg.executed_at_ms = now_ms
                dex_leg.gas_cost_native_atomic = swap_res.gas_cost_native_atomic
                dex_leg.gas_cost_quote_atomic = swap_res.gas_cost_quote_atomic
                ledger.release_reservation(intent.dex_venue, reserved_outbound[0], reserved_outbound[1])
                if swap_res.gas_cost_native_atomic > 0:
                    # On-chain revert burns gas from reserved gas
                    burn = min(swap_res.gas_cost_native_atomic, reserved_gas[1])
                    ledger.commit_reserved_immediate(intent.dex_venue, reserved_gas[0], burn)
                    if reserved_gas[1] > burn:
                        ledger.release_reservation(intent.dex_venue, reserved_gas[0], reserved_gas[1] - burn)
                else:
                    ledger.release_reservation(intent.dex_venue, reserved_gas[0], reserved_gas[1])
                ledger.record_exposure(now_ms, intent.base_symbol, f"dex_rejected:{intent.intent_id}")
                log_event(
                    "WARNING",
                    "dex_swap_rejected",
                    intent_id=intent.intent_id,
                    leg_id=dex_leg.leg_id,
                    reason=swap_res.reject_reason,
                )
                return

            # Adjust reservation if quote required shifted between submission and inclusion
            req_out_asset = intent.quote_symbol if intent.dex_side == Side.BUY else intent.base_symbol
            req_out_amt = swap_res.gross_quote_atomic if intent.dex_side == Side.BUY else swap_res.executed_base_atomic
            in_asset = intent.base_symbol if intent.dex_side == Side.BUY else intent.quote_symbol
            in_amt = swap_res.executed_base_atomic if intent.dex_side == Side.BUY else swap_res.gross_quote_atomic

            if req_out_amt > reserved_outbound[1]:
                delta = req_out_amt - reserved_outbound[1]
                try:
                    ledger.reserve(intent.dex_venue, req_out_asset, delta)
                except InsufficientInventoryError:
                    counters["inventory_rejections"] += 1
                    counters["dex_rejections"] += 1
                    dex_leg.status = LegStatus.REJECTED
                    dex_leg.finality_state = FinalityState.FAILED
                    dex_leg.reject_reason = "INSUFFICIENT_INVENTORY_AT_INCLUSION"
                    dex_leg.executed_at_ms = now_ms
                    ledger.release_reservation(intent.dex_venue, reserved_outbound[0], reserved_outbound[1])
                    ledger.release_reservation(intent.dex_venue, reserved_gas[0], reserved_gas[1])
                    return
            elif req_out_amt < reserved_outbound[1]:
                ledger.release_reservation(intent.dex_venue, req_out_asset, reserved_outbound[1] - req_out_amt)

            req_gas_native = swap_res.gas_cost_native_atomic
            if req_gas_native > reserved_gas[1]:
                try:
                    ledger.reserve(intent.dex_venue, gas.native_symbol, req_gas_native - reserved_gas[1])
                except InsufficientInventoryError:
                    counters["inventory_rejections"] += 1
                    counters["dex_rejections"] += 1
                    dex_leg.status = LegStatus.REJECTED
                    dex_leg.finality_state = FinalityState.FAILED
                    dex_leg.reject_reason = "INSUFFICIENT_GAS_INVENTORY"
                    dex_leg.executed_at_ms = now_ms
                    ledger.release_reservation(intent.dex_venue, req_out_asset, req_out_amt)
                    ledger.release_reservation(intent.dex_venue, reserved_gas[0], reserved_gas[1])
                    return
            elif req_gas_native < reserved_gas[1]:
                ledger.release_reservation(intent.dex_venue, gas.native_symbol, reserved_gas[1] - req_gas_native)

            # Update pool reserves to reflect included swap
            pre_pool = pool
            dex_pools[intent.dex_venue] = DexPoolState(
                event_id=f"{pool.event_id}:after:{intent.intent_id}",
                venue=pool.venue,
                pool_id=pool.pool_id,
                chain_id=pool.chain_id,
                block_number=pool.block_number + intent.dex_inclusion_delay_blocks,
                base_symbol=pool.base_symbol,
                quote_symbol=pool.quote_symbol,
                base_decimals=pool.base_decimals,
                quote_decimals=pool.quote_decimals,
                reserve_base_atomic=swap_res.new_reserve_base_atomic,
                reserve_quote_atomic=swap_res.new_reserve_quote_atomic,
                lp_fee_bps=pool.lp_fee_bps,
                venue_timestamp_ms=now_ms,
                canonical_timestamp_ms=now_ms,
            )

            counters["dex_swaps_included"] += 1
            dex_leg.filled_base_atomic = swap_res.executed_base_atomic
            dex_leg.gross_quote_atomic = swap_res.gross_quote_atomic
            dex_leg.fee_quote_atomic = swap_res.lp_fee_quote_atomic
            dex_leg.gas_cost_native_atomic = swap_res.gas_cost_native_atomic
            dex_leg.gas_cost_quote_atomic = swap_res.gas_cost_quote_atomic
            dex_leg.net_quote_atomic = swap_res.net_quote_atomic
            dex_leg.effective_price_e8 = swap_res.effective_price_e8
            dex_leg.executed_at_ms = now_ms
            dex_leg.status = LegStatus.FILLED
            dex_leg.finality_state = FinalityState.INCLUDED_UNCONFIRMED
            dex_leg.confirmations = 1

            ledger.move_reserved_to_pending_out(intent.dex_venue, req_out_asset, req_out_amt)
            ledger.move_reserved_to_pending_out(intent.dex_venue, gas.native_symbol, req_gas_native)
            ledger.record_pending_in(intent.dex_venue, in_asset, in_amt)

            req_confs = dex_leg.required_confirmations
            remaining_confs = max(0, req_confs - 1)
            expected_final_ms = now_ms + remaining_confs * self._config.block_time_ms

            suffix = f":retry{dex_leg.reorg_count}" if is_retry else ""
            out_sett = PendingSettlement(
                settlement_id=f"sett:{intent.intent_id}:dex:out{suffix}",
                intent_id=intent.intent_id,
                leg_id=dex_leg.leg_id,
                venue=intent.dex_venue,
                asset_symbol=req_out_asset,
                direction="OUT",
                amount_atomic=req_out_amt,
                created_at_ms=now_ms,
                expected_finality_ms=expected_final_ms,
                finality_state=FinalityState.INCLUDED_UNCONFIRMED,
            )
            in_sett = PendingSettlement(
                settlement_id=f"sett:{intent.intent_id}:dex:in{suffix}",
                intent_id=intent.intent_id,
                leg_id=dex_leg.leg_id,
                venue=intent.dex_venue,
                asset_symbol=in_asset,
                direction="IN",
                amount_atomic=in_amt,
                created_at_ms=now_ms,
                expected_finality_ms=expected_final_ms,
                finality_state=FinalityState.INCLUDED_UNCONFIRMED,
            )
            pending_settlements.extend([out_sett, in_sett])

            ctx = _InFlightDexContext(
                intent=intent,
                dex_leg=dex_leg,
                pre_swap_pool=pre_pool,
                outbound_asset=req_out_asset,
                outbound_amount=req_out_amt,
                inbound_asset=in_asset,
                inbound_amount=in_amt,
                gas_native_symbol=gas.native_symbol,
                gas_native_amount=req_gas_native,
                out_settlement=out_sett,
                in_settlement=in_sett,
            )
            in_flight_dex[intent.intent_id] = ctx

            log_event(
                "INFO",
                "dex_swap_included",
                intent_id=intent.intent_id,
                leg_id=dex_leg.leg_id,
                confirmations=1,
                required_confirmations=req_confs,
                effective_price_e8=swap_res.effective_price_e8,
                gas_cost_quote_atomic=swap_res.gas_cost_quote_atomic,
            )

            def _finalize_ctx(c: _InFlightDexContext) -> None:
                if c.reorged or c.finalized:
                    return
                c.finalized = True
                counters["dex_swaps_finalized"] += 1
                c.dex_leg.confirmations = c.dex_leg.required_confirmations
                c.dex_leg.finality_state = FinalityState.FINALIZED
                c.dex_leg.settled_at_ms = scheduler.now_ms

                ledger.finalize_pending_out(c.intent.dex_venue, c.outbound_asset, c.outbound_amount)
                ledger.finalize_pending_out(c.intent.dex_venue, c.gas_native_symbol, c.gas_native_amount)
                ledger.finalize_pending_in(c.intent.dex_venue, c.inbound_asset, c.inbound_amount)

                c.out_settlement.finality_state = FinalityState.FINALIZED
                c.out_settlement.settled_at_ms = scheduler.now_ms
                c.out_settlement.resolved = True
                c.in_settlement.finality_state = FinalityState.FINALIZED
                c.in_settlement.settled_at_ms = scheduler.now_ms
                c.in_settlement.resolved = True

                ledger.record_exposure(scheduler.now_ms, c.intent.base_symbol, f"dex_finalized:{c.intent.intent_id}")
                log_event(
                    "INFO",
                    "dex_swap_finalized",
                    intent_id=c.intent.intent_id,
                    leg_id=c.dex_leg.leg_id,
                    settled_at_ms=scheduler.now_ms,
                )

            if remaining_confs == 0:
                _finalize_ctx(ctx)
                return

            if intent.force_dex_reorg and not is_retry:
                # Schedule reorg after 1 block before finality is reached
                scheduler.schedule_in(
                    self._config.block_time_ms,
                    lambda: trigger_dex_reorg(intent.intent_id, "FORCED_CHAIN_REORG"),
                    priority=25,
                    label=f"forced_reorg:{intent.intent_id}",
                )

            # Schedule confirmation block progression
            for conf_idx in range(2, req_confs + 1):
                delay = (conf_idx - 1) * self._config.block_time_ms
                conf_ts = now_ms + delay
                if conf_ts > intent.submitted_at_ms + self._config.settlement_timeout_ms:
                    # Timeout before reaching finality -> leave explicitly unresolved
                    timeout_ts = intent.submitted_at_ms + self._config.settlement_timeout_ms

                    def _on_timeout(c: _InFlightDexContext = ctx) -> None:
                        if c.reorged or c.finalized:
                            return
                        counters["settlement_timeouts"] += 1
                        c.dex_leg.status = LegStatus.UNRESOLVED
                        c.dex_leg.reject_reason = "SETTLEMENT_TIMEOUT"
                        c.out_settlement.resolution_note = "SETTLEMENT_TIMEOUT"
                        c.in_settlement.resolution_note = "SETTLEMENT_TIMEOUT"
                        log_event(
                            "WARNING",
                            "dex_settlement_timeout",
                            intent_id=c.intent.intent_id,
                            leg_id=c.dex_leg.leg_id,
                            confirmations=c.dex_leg.confirmations,
                        )

                    scheduler.schedule_at(timeout_ts, _on_timeout, priority=60, label=f"dex_timeout:{intent.intent_id}")
                    break

                def _on_conf_block(c: _InFlightDexContext = ctx, conf_num: int = conf_idx) -> None:
                    if c.reorged or c.finalized:
                        return
                    c.dex_leg.confirmations = conf_num
                    if conf_num >= c.dex_leg.required_confirmations:
                        _finalize_ctx(c)
                    else:
                        c.dex_leg.finality_state = FinalityState.CONFIRMED if conf_num >= 2 else FinalityState.INCLUDED_UNCONFIRMED
                        c.out_settlement.finality_state = c.dex_leg.finality_state
                        c.in_settlement.finality_state = c.dex_leg.finality_state

                scheduler.schedule_at(conf_ts, _on_conf_block, priority=45, label=f"dex_conf:{intent.intent_id}:{conf_idx}")

        def handle_intent(ev: NormalizedEvent) -> None:
            intent = parse_intent(ev)
            counters["intents_received"] += 1
            now_ms = scheduler.now_ms

            book = cex_books.get(intent.cex_venue)
            pool = dex_pools.get(intent.dex_venue)
            if book is None:
                raise SchemaValidationError(f"No CEX book snapshot available for {intent.cex_venue!r} at {now_ms}ms")
            if pool is None:
                raise SchemaValidationError(f"No DEX pool state available for {intent.dex_venue!r} at {now_ms}ms")
            gas = gas_by_chain.get(pool.chain_id)
            if gas is None:
                raise SchemaValidationError(f"No gas snapshot available for chain {pool.chain_id} at {now_ms}ms")

            req_confs = (
                intent.dex_confirmation_blocks
                if intent.dex_confirmation_blocks is not None
                else self._config.confirmation_blocks_required
            )

            cex_age_ms = now_ms - book.canonical_timestamp_ms
            dex_age_ms = now_ms - pool.canonical_timestamp_ms
            ref_mid_e8 = compute_book_mid_price_e8(book) or compute_pool_spot_price_e8(pool)

            cex_leg = LegExecution(
                leg_id=f"{intent.intent_id}:cex",
                intent_id=intent.intent_id,
                venue=intent.cex_venue,
                venue_type=VenueType.CEX,
                side=intent.cex_side,
                base_symbol=intent.base_symbol,
                quote_symbol=intent.quote_symbol,
                requested_base_atomic=intent.base_qty_atomic,
                submitted_at_ms=now_ms,
                finality_state=FinalityState.NOT_APPLICABLE,
                quote_age_ms=cex_age_ms,
            )
            dex_leg = LegExecution(
                leg_id=f"{intent.intent_id}:dex",
                intent_id=intent.intent_id,
                venue=intent.dex_venue,
                venue_type=VenueType.DEX,
                side=intent.dex_side,
                base_symbol=intent.base_symbol,
                quote_symbol=intent.quote_symbol,
                requested_base_atomic=intent.base_qty_atomic,
                submitted_at_ms=now_ms,
                finality_state=FinalityState.PENDING_MEMPOOL,
                required_confirmations=req_confs,
                quote_age_ms=dex_age_ms,
            )
            intents_in_order.append((intent, cex_leg, dex_leg, ref_mid_e8))

            _record_normalized_quotes(now_ms, book, pool, gas, intent)

            # 1. Stale quote check
            if cex_age_ms > self._config.quote_max_age_ms or dex_age_ms > self._config.quote_max_age_ms:
                counters["stale_quote_rejections"] += 1
                counters["cex_rejections"] += 1
                counters["dex_rejections"] += 1
                stale_sources = []
                if cex_age_ms > self._config.quote_max_age_ms:
                    stale_sources.append(f"cex({cex_age_ms}ms>{self._config.quote_max_age_ms}ms)")
                if dex_age_ms > self._config.quote_max_age_ms:
                    stale_sources.append(f"dex({dex_age_ms}ms>{self._config.quote_max_age_ms}ms)")
                reason = f"STALE_QUOTE:{','.join(stale_sources)}"
                cex_leg.status = LegStatus.REJECTED
                cex_leg.reject_reason = reason
                cex_leg.executed_at_ms = now_ms
                dex_leg.status = LegStatus.REJECTED
                dex_leg.finality_state = FinalityState.FAILED
                dex_leg.reject_reason = reason
                dex_leg.executed_at_ms = now_ms
                log_event("WARNING", "intent_rejected_stale_quote", intent_id=intent.intent_id, reason=reason)
                return

            # 2. Pre-flight inventory reservation (enforces available >= 0 invariant!)
            cex_out_asset, cex_out_amt = _estimate_cex_required_outbound(book, intent)
            dex_out_asset, dex_out_amt, gas_sym, gas_amt = _estimate_dex_required_outbound(pool, gas, intent)

            cex_reserved = False
            dex_reserved = False
            gas_reserved = False
            try:
                ledger.reserve(intent.cex_venue, cex_out_asset, cex_out_amt)
                cex_reserved = True
                ledger.reserve(intent.dex_venue, dex_out_asset, dex_out_amt)
                dex_reserved = True
                ledger.reserve(intent.dex_venue, gas_sym, gas_amt)
                gas_reserved = True
            except InsufficientInventoryError as exc:
                # Roll back any partial reservation cleanly so available inventory stays exact and >= 0
                if gas_reserved:
                    ledger.release_reservation(intent.dex_venue, gas_sym, gas_amt)
                if dex_reserved:
                    ledger.release_reservation(intent.dex_venue, dex_out_asset, dex_out_amt)
                if cex_reserved:
                    ledger.release_reservation(intent.cex_venue, cex_out_asset, cex_out_amt)
                counters["inventory_rejections"] += 1
                counters["cex_rejections"] += 1
                counters["dex_rejections"] += 1
                cex_leg.status = LegStatus.REJECTED
                cex_leg.reject_reason = "INSUFFICIENT_INVENTORY"
                cex_leg.executed_at_ms = now_ms
                dex_leg.status = LegStatus.REJECTED
                dex_leg.finality_state = FinalityState.FAILED
                dex_leg.reject_reason = "INSUFFICIENT_INVENTORY"
                dex_leg.executed_at_ms = now_ms
                log_event(
                    "WARNING",
                    "intent_rejected_insufficient_inventory",
                    intent_id=intent.intent_id,
                    details=exc.details,
                )
                return

            # 3. Schedule CEX execution leg after CEX network/matching latency
            def _execute_cex() -> None:
                cur_book = cex_books[intent.cex_venue]
                vcfg = self._config.venues[intent.cex_venue]
                fill = simulate_cex_fill(
                    cur_book,
                    intent.cex_side,
                    intent.base_qty_atomic,
                    taker_fee_bps=vcfg.taker_fee_bps,
                    time_in_force=intent.cex_time_in_force,
                    limit_price_e8=intent.cex_limit_price_e8,
                    force_reject=intent.force_cex_reject,
                )
                cex_leg.executed_at_ms = scheduler.now_ms
                cex_leg.status = fill.status
                cex_leg.reject_reason = fill.reject_reason

                if fill.status not in (LegStatus.FILLED, LegStatus.PARTIAL_FILL):
                    counters["cex_rejections"] += 1
                    ledger.release_reservation(intent.cex_venue, cex_out_asset, cex_out_amt)
                    ledger.record_exposure(scheduler.now_ms, intent.base_symbol, f"cex_rejected:{intent.intent_id}")
                    log_event(
                        "WARNING",
                        "cex_leg_rejected",
                        intent_id=intent.intent_id,
                        leg_id=cex_leg.leg_id,
                        reason=fill.reject_reason,
                    )
                    return

                if fill.status == LegStatus.PARTIAL_FILL:
                    counters["cex_partial_fills"] += 1
                else:
                    counters["cex_fills"] += 1

                cex_leg.filled_base_atomic = fill.filled_base_atomic
                cex_leg.gross_quote_atomic = fill.gross_quote_atomic
                cex_leg.fee_quote_atomic = fill.fee_quote_atomic
                cex_leg.net_quote_atomic = fill.net_quote_atomic
                cex_leg.effective_price_e8 = fill.vwap_price_e8
                cex_leg.settled_at_ms = scheduler.now_ms

                actual_out = fill.net_quote_atomic if intent.cex_side == Side.BUY else fill.filled_base_atomic
                in_asset = intent.base_symbol if intent.cex_side == Side.BUY else intent.quote_symbol
                in_amt = fill.filled_base_atomic if intent.cex_side == Side.BUY else fill.net_quote_atomic

                # Reconcile reserved vs actual CEX outbound
                if actual_out > cex_out_amt:
                    ledger.reserve(intent.cex_venue, cex_out_asset, actual_out - cex_out_amt)
                elif actual_out < cex_out_amt:
                    ledger.release_reservation(intent.cex_venue, cex_out_asset, cex_out_amt - actual_out)
                ledger.commit_reserved_immediate(intent.cex_venue, cex_out_asset, actual_out)
                ledger.credit_available(intent.cex_venue, in_asset, in_amt)

                ledger.record_exposure(scheduler.now_ms, intent.base_symbol, f"cex_filled:{intent.intent_id}")
                log_event(
                    "INFO",
                    "cex_leg_filled",
                    intent_id=intent.intent_id,
                    leg_id=cex_leg.leg_id,
                    status=fill.status.value,
                    filled_base_atomic=fill.filled_base_atomic,
                    net_quote_atomic=fill.net_quote_atomic,
                    fee_quote_atomic=fill.fee_quote_atomic,
                )

            scheduler.schedule_in(
                intent.cex_latency_ms,
                _execute_cex,
                priority=30,
                label=f"cex_exec:{intent.intent_id}",
            )

            # 4. Schedule DEX mempool inclusion after block inclusion delay
            inclusion_delay_ms = intent.dex_inclusion_delay_blocks * self._config.block_time_ms
            scheduler.schedule_in(
                inclusion_delay_ms,
                lambda: _execute_dex_inclusion(
                    intent,
                    dex_leg,
                    reserved_outbound=(dex_out_asset, dex_out_amt),
                    reserved_gas=(gas_sym, gas_amt),
                    is_retry=False,
                ),
                priority=35,
                label=f"dex_inclusion:{intent.intent_id}",
            )

        def handle_event(ev: NormalizedEvent) -> None:
            counters["events_processed"] += 1
            if ev.event_type == "cex_book":
                book = parse_cex_book(ev)
                cex_books[book.venue] = book
                counters["cex_book_updates"] += 1
            elif ev.event_type == "dex_pool":
                pool = parse_dex_pool(ev)
                dex_pools[pool.venue] = pool
                counters["dex_pool_updates"] += 1
            elif ev.event_type == "gas_update":
                gas = parse_gas(ev)
                gas_by_chain[gas.chain_id] = gas
                counters["gas_updates"] += 1
            elif ev.event_type == "intent":
                handle_intent(ev)
            elif ev.event_type == "chain_reorg":
                target_ids = ev.payload.get("target_intent_ids") or list(in_flight_dex.keys())
                reason = str(ev.payload.get("reason", "EXTERNAL_CHAIN_REORG"))
                for tid in target_ids:
                    trigger_dex_reorg(str(tid), reason)
            elif ev.event_type == "block_tick":
                log_event("DEBUG", "block_tick", block_number=ev.payload.get("block_number"))

        # Schedule all normalized fixture events onto the discrete-event clock
        for ev in events:
            scheduler.schedule_at(
                ev.canonical_timestamp_ms,
                lambda e=ev: handle_event(e),
                priority=10 if ev.event_type in ("cex_book", "dex_pool", "gas_update") else 20,
                label=f"{ev.event_type}:{ev.event_id}",
            )

        scheduler.run(until_ms=simulation_end_ms)
        ledger.assert_invariants()

        # Reconcile all intents using final available mark prices
        reconciliations: List[ReconciliationRecord] = []
        for intent, cex_leg, dex_leg, ref_mid_e8 in intents_in_order:
            base_spec = self._registry.get(intent.base_symbol)
            quote_spec = self._registry.get(intent.quote_symbol)
            latest_book = cex_books.get(intent.cex_venue)
            latest_pool = dex_pools.get(intent.dex_venue)
            mark_price_e8 = (
                (compute_book_mid_price_e8(latest_book) if latest_book is not None else None)
                or (compute_pool_spot_price_e8(latest_pool) if latest_pool is not None else None)
                or ref_mid_e8
            )
            rec = reconcile_intent(
                intent.intent_id,
                cex_leg,
                dex_leg,
                base_decimals=base_spec.decimals,
                quote_decimals=quote_spec.decimals,
                reference_mid_price_e8=ref_mid_e8,
                mark_price_e8=mark_price_e8,
            )
            reconciliations.append(rec)

        in_hash = input_sha256 or _stable_hash(
            {
                "scenario_id": scenario_id,
                "initial_balances": initial_balances,
                "events": raw_events,
                "simulation_end_ms": simulation_end_ms,
            }
        )
        run_id = f"run-{_stable_hash({'scenario': scenario_id, 'in': in_hash, 'cfg': self._config_sha256, 'seed': self._config.seed})[:12]}"

        result = SimulationResult(
            schema_version=__schema_version__,
            run_id=run_id,
            scenario_id=scenario_id,
            config_id=self._config.config_id,
            seed=self._config.seed,
            scheduler_backend=scheduler.backend_name,
            input_sha256=in_hash,
            config_sha256=self._config_sha256,
            reconciliations=reconciliations,
            pending_settlements=pending_settlements,
            inventory_initial=initial_snapshot,
            inventory_final=ledger.snapshot(),
            exposure_history=ledger.exposure_history,
            counters=counters,
            structured_logs=structured_logs,
            venue_quotes=venue_quotes,
            runtime_metadata={
                "package_version": __version__,
                "python_version": sys.version.split()[0],
                "platform": platform.platform(),
                "simpy_available": is_simpy_available(),
            },
        )
        from cex_dex_sim.engine.analytics import summarize_run_metrics

        result.summary = summarize_run_metrics(result)
        return result
