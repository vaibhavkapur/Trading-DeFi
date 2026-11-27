"""Canonical domain data contracts for CEX-DEX execution simulation."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from cex_dex_sim.domain.units import TokenSpec


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class VenueType(str, Enum):
    CEX = "cex"
    DEX = "dex"


class OrderTimeInForce(str, Enum):
    FOK = "FOK"  # Fill-or-Kill: reject if liquidity cannot satisfy full quantity
    IOC = "IOC"  # Immediate-or-Cancel: allow partial fill up to available liquidity


class FinalityState(str, Enum):
    NOT_APPLICABLE = "NOT_APPLICABLE"  # Off-chain CEX match
    PENDING_MEMPOOL = "PENDING_MEMPOOL"
    INCLUDED_UNCONFIRMED = "INCLUDED_UNCONFIRMED"
    CONFIRMED = "CONFIRMED"
    FINALIZED = "FINALIZED"
    REORGED = "REORGED"
    DROPPED = "DROPPED"
    FAILED = "FAILED"


class LegStatus(str, Enum):
    PENDING = "PENDING"
    FILLED = "FILLED"
    PARTIAL_FILL = "PARTIAL_FILL"
    REJECTED = "REJECTED"
    REORGED = "REORGED"
    UNRESOLVED = "UNRESOLVED"


class ReconciliationStatus(str, Enum):
    RECONCILED = "RECONCILED"
    UNRESOLVED_ONE_LEG = "UNRESOLVED_ONE_LEG"
    UNRESOLVED_PENDING_FINALITY = "UNRESOLVED_PENDING_FINALITY"
    UNRESOLVED_REORGED = "UNRESOLVED_REORGED"
    REJECTED_BOTH_LEGS = "REJECTED_BOTH_LEGS"


@dataclass(frozen=True)
class OrderBookLevel:
    """Single L2 order book price level using exact integer units."""

    price_e8: int
    size_base_atomic: int


@dataclass(frozen=True)
class CexOrderBookSnapshot:
    """Normalized CEX L2 order book snapshot."""

    event_id: str
    venue: str
    base_symbol: str
    quote_symbol: str
    base_decimals: int
    quote_decimals: int
    venue_timestamp_ms: int
    canonical_timestamp_ms: int
    bids: Tuple[OrderBookLevel, ...]  # sorted descending by price_e8
    asks: Tuple[OrderBookLevel, ...]  # sorted ascending by price_e8


@dataclass(frozen=True)
class DexPoolState:
    """Normalized constant-product AMM pool state using exact atomic reserves."""

    event_id: str
    venue: str
    pool_id: str
    chain_id: int
    block_number: int
    base_symbol: str
    quote_symbol: str
    base_decimals: int
    quote_decimals: int
    reserve_base_atomic: int
    reserve_quote_atomic: int
    lp_fee_bps: int
    venue_timestamp_ms: int
    canonical_timestamp_ms: int


@dataclass(frozen=True)
class GasSnapshot:
    """On-chain gas price and native-to-quote conversion snapshot."""

    event_id: str
    chain_id: int
    native_symbol: str
    native_decimals: int
    quote_symbol: str
    quote_decimals: int
    gas_price_wei: int
    native_price_quote_e8: int
    venue_timestamp_ms: int
    canonical_timestamp_ms: int


@dataclass(frozen=True)
class NormalizedEvent:
    """Clock-normalized discrete event for deterministic replay."""

    canonical_timestamp_ms: int
    sequence_no: int
    event_id: str
    event_type: str  # cex_book | dex_pool | gas_update | intent | chain_reorg | block_tick | settle_cex
    venue: str
    venue_timestamp_ms: int
    payload: Dict[str, Any]


@dataclass(frozen=True)
class VenueQuote:
    """Normalized quote contract across CEX and DEX venues."""

    venue: str
    venue_type: VenueType
    base_symbol: str
    quote_symbol: str
    side: Side
    base_qty_atomic: int
    estimated_quote_atomic: int
    effective_price_e8: int
    quote_timestamp_ms: int
    evaluated_at_ms: int
    age_ms: int
    fee_quote_atomic: int
    gas_quote_atomic: int


@dataclass(frozen=True)
class ExecutionIntent:
    """Cross-venue execution intent pairing a CEX leg and a DEX leg."""

    intent_id: str
    submitted_at_ms: int
    base_symbol: str
    quote_symbol: str
    base_qty_atomic: int
    cex_venue: str
    cex_side: Side
    dex_venue: str
    dex_side: Side
    cex_time_in_force: OrderTimeInForce = OrderTimeInForce.FOK
    cex_limit_price_e8: Optional[int] = None
    dex_max_slippage_bps: Optional[int] = None
    dex_gas_units: int = 150_000
    cex_latency_ms: int = 20
    dex_inclusion_delay_blocks: int = 1
    dex_confirmation_blocks: Optional[int] = None
    force_cex_reject: bool = False
    force_dex_reorg: bool = False
    reorg_recovery_blocks: Optional[int] = None
    force_dex_drop: bool = False


@dataclass(frozen=True)
class CexFillResult:
    """Pure output of simulating a CEX order book fill."""

    venue: str
    side: Side
    requested_base_atomic: int
    filled_base_atomic: int
    unfilled_base_atomic: int
    gross_quote_atomic: int
    fee_quote_atomic: int
    net_quote_atomic: int  # BUY: total paid (gross + fee); SELL: net received (gross - fee)
    vwap_price_e8: Optional[int]
    levels_consumed: int
    status: LegStatus
    reject_reason: Optional[str] = None


@dataclass(frozen=True)
class DexSwapResult:
    """Pure output of simulating a constant-product DEX swap."""

    venue: str
    pool_id: str
    side: Side
    requested_base_atomic: int
    executed_base_atomic: int
    gross_quote_atomic: int
    lp_fee_quote_atomic: int
    gas_units: int
    gas_cost_native_atomic: int
    gas_cost_quote_atomic: int
    net_quote_atomic: int  # BUY: quote spent + gas; SELL: quote received - gas
    effective_price_e8: Optional[int]
    spot_price_before_e8: int
    spot_price_after_e8: int
    new_reserve_base_atomic: int
    new_reserve_quote_atomic: int
    status: LegStatus
    reject_reason: Optional[str] = None


@dataclass
class LegExecution:
    """Mutable lifecycle record of one execution leg (CEX or DEX)."""

    leg_id: str
    intent_id: str
    venue: str
    venue_type: VenueType
    side: Side
    base_symbol: str
    quote_symbol: str
    requested_base_atomic: int
    filled_base_atomic: int = 0
    gross_quote_atomic: int = 0
    fee_quote_atomic: int = 0
    gas_cost_native_atomic: int = 0
    gas_cost_quote_atomic: int = 0
    net_quote_atomic: int = 0
    effective_price_e8: Optional[int] = None
    submitted_at_ms: int = 0
    executed_at_ms: Optional[int] = None
    settled_at_ms: Optional[int] = None
    status: LegStatus = LegStatus.PENDING
    finality_state: FinalityState = FinalityState.NOT_APPLICABLE
    confirmations: int = 0
    required_confirmations: int = 0
    reject_reason: Optional[str] = None
    reorg_count: int = 0
    quote_age_ms: Optional[int] = None


@dataclass
class PendingSettlement:
    """In-flight settlement obligation tracked until confirmed/finalized or expired."""

    settlement_id: str
    intent_id: str
    leg_id: str
    venue: str
    asset_symbol: str
    direction: str  # "IN" or "OUT"
    amount_atomic: int
    created_at_ms: int
    expected_finality_ms: int
    finality_state: FinalityState
    settled_at_ms: Optional[int] = None
    resolved: bool = False
    resolution_note: Optional[str] = None


@dataclass
class ReconciliationRecord:
    """Cross-venue reconciliation summary for one ExecutionIntent."""

    intent_id: str
    status: ReconciliationStatus
    cex_leg: LegExecution
    dex_leg: LegExecution
    net_base_residual_atomic: int
    net_quote_pnl_atomic: int  # positive means quote surplus, negative means net shortfall/cost
    total_fee_quote_atomic: int
    total_gas_quote_atomic: int
    settlement_delay_ms: int
    reference_mid_price_e8: Optional[int]
    net_execution_shortfall_quote_atomic: int
    unresolved_reasons: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class VenueConfig:
    """Per-venue fee and settlement configuration."""

    venue: str
    venue_type: VenueType
    taker_fee_bps: int = 0
    maker_fee_bps: int = 0
    lp_fee_bps: int = 0
    chain_id: Optional[int] = None
    default_gas_units: int = 150_000
    withdrawal_settlement_ms: int = 0


@dataclass(frozen=True)
class SimulationConfig:
    """Versioned simulation configuration."""

    schema_version: str
    config_id: str
    seed: int
    scheduler_backend: str
    quote_max_age_ms: int
    confirmation_blocks_required: int
    block_time_ms: int
    settlement_timeout_ms: int
    allow_partial_cex_fills: bool
    enforce_strict_decimals: bool
    clock_offsets_ms: Dict[str, int]
    venues: Dict[str, VenueConfig]
    stochastic: Optional[Dict[str, Any]] = None
    description: str = ""
