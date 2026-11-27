"""Canonical data models for the AMM Liquidity Management Engine.

All token quantities at pool/position boundaries are exact integer base units
(e.g., wei for 18-decimal tokens, micro-units for 6-decimal stablecoins).
Prices inside the core engine use exact Q64.96 fixed-point integers (`sqrt_price_x96`),
and fee accumulators use exact Q128.128 fixed-point integers (`fee_growth_*_x128`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = "1.0.0"


class ChainFinality(str, Enum):
    """Explicit chain finality state attached to on-chain / simulated events."""

    FINALIZED = "finalized"
    SAFE = "safe"
    CONFIRMED = "confirmed"
    PENDING = "pending"


class PolicyType(str, Enum):
    """Supported concentrated-liquidity range management policies."""

    PASSIVE = "passive"
    PERIODIC = "periodic"
    THRESHOLD = "threshold"


@dataclass(frozen=True)
class TokenSpec:
    """Canonical token metadata with explicit decimal scaling."""

    symbol: str
    decimals: int
    address: str = "0x0000000000000000000000000000000000000000"

    def to_human(self, raw_amount: int) -> Decimal:
        """Convert exact integer base units to human-readable Decimal units."""
        return Decimal(raw_amount) / (Decimal(10) ** self.decimals)

    def to_raw(self, human_amount: Decimal) -> int:
        """Convert human Decimal units to exact integer base units (floor)."""
        return int(human_amount * (Decimal(10) ** self.decimals))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "decimals": self.decimals,
            "address": self.address,
        }


@dataclass(frozen=True)
class PoolConfig:
    """Immutable configuration of a simulated concentrated-liquidity pool."""

    pool_id: str
    chain_id: int
    venue: str
    token0: TokenSpec
    token1: TokenSpec
    fee_pips: int  # Fee rate in hundredths of a bip (1e-6), e.g. 500=0.05%, 3000=0.30%, 0=0%
    tick_spacing: int
    initial_sqrt_price_x96: int
    background_liquidity: int = 0  # External active L across the simulated range
    require_finalized: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pool_id": self.pool_id,
            "chain_id": self.chain_id,
            "venue": self.venue,
            "token0": self.token0.to_dict(),
            "token1": self.token1.to_dict(),
            "fee_pips": self.fee_pips,
            "tick_spacing": self.tick_spacing,
            "initial_sqrt_price_x96": str(self.initial_sqrt_price_x96),
            "background_liquidity": str(self.background_liquidity),
            "require_finalized": self.require_finalized,
        }


@dataclass(frozen=True)
class TickRange:
    """Concentrated-liquidity tick interval [tick_lower, tick_upper)."""

    tick_lower: int
    tick_upper: int

    @property
    def width_ticks(self) -> int:
        return self.tick_upper - self.tick_lower

    def contains_tick(self, tick: int) -> bool:
        return self.tick_lower <= tick < self.tick_upper

    def to_dict(self) -> Dict[str, int]:
        return {"tick_lower": self.tick_lower, "tick_upper": self.tick_upper}


@dataclass(frozen=True)
class SwapEvent:
    """Canonical swap event replayed against the pool.

    `zero_for_one=True` swaps token0 in for token1 out (price moves down).
    `zero_for_one=False` swaps token1 in for token0 out (price moves up).
    `amount_in` is strictly positive exact base units of the input token.
    Optional `sqrt_price_limit_x96` caps price impact (0 means unconstrained).
    """

    event_id: str
    timestamp_s: int
    block_number: int
    zero_for_one: bool
    amount_in: int
    sqrt_price_limit_x96: int = 0
    finality: ChainFinality = ChainFinality.FINALIZED
    venue: str = "uniswap_v3_sim"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "timestamp_s": self.timestamp_s,
            "block_number": self.block_number,
            "zero_for_one": self.zero_for_one,
            "amount_in": str(self.amount_in),
            "sqrt_price_limit_x96": str(self.sqrt_price_limit_x96),
            "finality": self.finality.value,
            "venue": self.venue,
        }


@dataclass(frozen=True)
class SwapExecutionResult:
    """Exact outcome of replaying one SwapEvent through the pool."""

    event_id: str
    zero_for_one: bool
    amount_in_consumed: int
    amount_out: int
    fee_amount: int
    sqrt_price_before_x96: int
    sqrt_price_after_x96: int
    tick_before: int
    tick_after: int
    ticks_crossed: Tuple[int, ...]
    steps_executed: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "zero_for_one": self.zero_for_one,
            "amount_in_consumed": str(self.amount_in_consumed),
            "amount_out": str(self.amount_out),
            "fee_amount": str(self.fee_amount),
            "sqrt_price_before_x96": str(self.sqrt_price_before_x96),
            "sqrt_price_after_x96": str(self.sqrt_price_after_x96),
            "tick_before": self.tick_before,
            "tick_after": self.tick_after,
            "ticks_crossed": list(self.ticks_crossed),
            "steps_executed": self.steps_executed,
        }


@dataclass
class TickInfo:
    """Per-initialized-tick accounting for liquidity net and fee growth outside."""

    liquidity_gross: int = 0
    liquidity_net: int = 0
    fee_growth_outside_0_x128: int = 0
    fee_growth_outside_1_x128: int = 0
    initialized: bool = False


@dataclass
class PositionState:
    """Mutable state of a single LP concentrated-liquidity position."""

    position_id: str
    tick_range: TickRange
    liquidity: int
    fee_growth_inside_0_last_x128: int = 0
    fee_growth_inside_1_last_x128: int = 0
    tokens_owed_0: int = 0
    tokens_owed_1: int = 0
    collected_fees_0: int = 0
    collected_fees_1: int = 0
    deposited_0: int = 0
    deposited_1: int = 0
    active: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "position_id": self.position_id,
            "tick_range": self.tick_range.to_dict(),
            "liquidity": str(self.liquidity),
            "tokens_owed_0": str(self.tokens_owed_0),
            "tokens_owed_1": str(self.tokens_owed_1),
            "collected_fees_0": str(self.collected_fees_0),
            "collected_fees_1": str(self.collected_fees_1),
            "deposited_0": str(self.deposited_0),
            "deposited_1": str(self.deposited_1),
            "active": self.active,
        }


@dataclass(frozen=True)
class RebalanceCostModel:
    """Explicit transaction gas and realignment swap cost model for rebalances.

    All quote-denominated outputs are reported in human units of token1 (numeraire)
    and exact integer base units of token1 where needed.
    """

    gas_units_burn_mint: int = 280_000
    gas_units_swap: int = 120_000
    gas_price_gwei: Decimal = Decimal("25")
    native_token_price_in_token1: Decimal = Decimal("2000")
    rebalance_swap_fee_pips: int = 500  # 0.05% external/internal swap fee for inventory realignment
    rebalance_slippage_bps: Decimal = Decimal("2")  # 2 bps execution slippage on realignment swap

    def gas_cost_in_token1(self, include_swap: bool) -> Decimal:
        """Compute gas cost denominated in human units of token1."""
        total_gas = self.gas_units_burn_mint + (self.gas_units_swap if include_swap else 0)
        eth_cost = (Decimal(total_gas) * self.gas_price_gwei) / Decimal("1000000000")
        return eth_cost * self.native_token_price_in_token1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gas_units_burn_mint": self.gas_units_burn_mint,
            "gas_units_swap": self.gas_units_swap,
            "gas_price_gwei": str(self.gas_price_gwei),
            "native_token_price_in_token1": str(self.native_token_price_in_token1),
            "rebalance_swap_fee_pips": self.rebalance_swap_fee_pips,
            "rebalance_slippage_bps": str(self.rebalance_slippage_bps),
        }


@dataclass(frozen=True)
class PolicyConfig:
    """Configuration for a range management policy."""

    name: str
    policy_type: PolicyType
    half_width_ticks: int  # Half-width in ticks (must be positive multiple of tick_spacing)
    rebalance_interval_steps: Optional[int] = None  # For PERIODIC policy
    threshold_ratio: Optional[Decimal] = None  # For THRESHOLD policy: e.g., 1.0 = out of range, 0.8 = 80% toward edge
    min_cooldown_steps: int = 0
    compound_fees: bool = False  # Whether collected fees are reinvested into liquidity on rebalance

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "policy_type": self.policy_type.value,
            "half_width_ticks": self.half_width_ticks,
            "rebalance_interval_steps": self.rebalance_interval_steps,
            "threshold_ratio": str(self.threshold_ratio) if self.threshold_ratio is not None else None,
            "min_cooldown_steps": self.min_cooldown_steps,
            "compound_fees": self.compound_fees,
        }


@dataclass(frozen=True)
class RebalanceEvent:
    """Recorded rebalance execution with modeled gas and inventory swap costs."""

    step_index: int
    timestamp_s: int
    reason: str
    old_range: TickRange
    new_range: TickRange
    current_tick: int
    price_token1_per_token0: Decimal
    amount0_before: int
    amount1_before: int
    amount0_after: int
    amount1_after: int
    unallocated_0: int
    unallocated_1: int
    fees_collected_0: int
    fees_collected_1: int
    swap_performed: bool
    gas_cost_token1: Decimal
    swap_cost_token1: Decimal
    total_cost_token1: Decimal
    new_liquidity: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_index": self.step_index,
            "timestamp_s": self.timestamp_s,
            "reason": self.reason,
            "old_range": self.old_range.to_dict(),
            "new_range": self.new_range.to_dict(),
            "current_tick": self.current_tick,
            "price_token1_per_token0": str(self.price_token1_per_token0),
            "amount0_before": str(self.amount0_before),
            "amount1_before": str(self.amount1_before),
            "amount0_after": str(self.amount0_after),
            "amount1_after": str(self.amount1_after),
            "unallocated_0": str(self.unallocated_0),
            "unallocated_1": str(self.unallocated_1),
            "fees_collected_0": str(self.fees_collected_0),
            "fees_collected_1": str(self.fees_collected_1),
            "swap_performed": self.swap_performed,
            "gas_cost_token1": str(self.gas_cost_token1),
            "swap_cost_token1": str(self.swap_cost_token1),
            "total_cost_token1": str(self.total_cost_token1),
            "new_liquidity": str(self.new_liquidity),
        }


@dataclass(frozen=True)
class PositionSnapshot:
    """Point-in-time valuation, inventory, fee, IL, and P&L snapshot."""

    step_index: int
    timestamp_s: int
    event_id: str
    sqrt_price_x96: int
    tick: int
    price_token1_per_token0: Decimal
    tick_lower: int
    tick_upper: int
    in_range: bool
    liquidity: int
    amount0: int
    amount1: int
    unallocated_0: int
    unallocated_1: int
    uncollected_fees_0: int
    uncollected_fees_1: int
    collected_fees_0: int
    collected_fees_1: int
    inventory_value_token1: Decimal
    fee_income_token1: Decimal
    cumulative_rebalance_cost_token1: Decimal
    hodl_value_token1: Decimal
    impermanent_loss_token1: Decimal  # Inventory value vs HODL (excludes fees & gas; <=0 for static range)
    net_value_token1: Decimal  # Inventory + unallocated + fees - cumulative rebalance costs
    net_pnl_token1: Decimal  # net_value - initial_value
    pnl_vs_hodl_token1: Decimal  # net_value - hodl_value

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_index": self.step_index,
            "timestamp_s": self.timestamp_s,
            "event_id": self.event_id,
            "sqrt_price_x96": str(self.sqrt_price_x96),
            "tick": self.tick,
            "price_token1_per_token0": str(self.price_token1_per_token0),
            "tick_lower": self.tick_lower,
            "tick_upper": self.tick_upper,
            "in_range": self.in_range,
            "liquidity": str(self.liquidity),
            "amount0": str(self.amount0),
            "amount1": str(self.amount1),
            "unallocated_0": str(self.unallocated_0),
            "unallocated_1": str(self.unallocated_1),
            "uncollected_fees_0": str(self.uncollected_fees_0),
            "uncollected_fees_1": str(self.uncollected_fees_1),
            "collected_fees_0": str(self.collected_fees_0),
            "collected_fees_1": str(self.collected_fees_1),
            "inventory_value_token1": str(self.inventory_value_token1),
            "fee_income_token1": str(self.fee_income_token1),
            "cumulative_rebalance_cost_token1": str(self.cumulative_rebalance_cost_token1),
            "hodl_value_token1": str(self.hodl_value_token1),
            "impermanent_loss_token1": str(self.impermanent_loss_token1),
            "net_value_token1": str(self.net_value_token1),
            "net_pnl_token1": str(self.net_pnl_token1),
            "pnl_vs_hodl_token1": str(self.pnl_vs_hodl_token1),
        }


@dataclass(frozen=True)
class DiagnosticCounters:
    """Operational diagnostic counters emitted by every simulation run."""

    swaps_processed: int = 0
    tick_boundary_crossings: int = 0
    steps_in_range: int = 0
    steps_out_of_range: int = 0
    rebalances_executed: int = 0
    rebalances_skipped_cooldown: int = 0
    zero_fee_swaps: int = 0
    warnings: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "swaps_processed": self.swaps_processed,
            "tick_boundary_crossings": self.tick_boundary_crossings,
            "steps_in_range": self.steps_in_range,
            "steps_out_of_range": self.steps_out_of_range,
            "rebalances_executed": self.rebalances_executed,
            "rebalances_skipped_cooldown": self.rebalances_skipped_cooldown,
            "zero_fee_swaps": self.zero_fee_swaps,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class EvaluationMetrics:
    """Summary P&L, fee yield, IL, and cost attribution for a policy run."""

    policy_name: str
    policy_type: PolicyType
    initial_value_token1: Decimal
    final_inventory_value_token1: Decimal
    total_fee_income_token1: Decimal
    total_rebalance_gas_cost_token1: Decimal
    total_rebalance_swap_cost_token1: Decimal
    total_rebalance_cost_token1: Decimal
    final_hodl_value_token1: Decimal
    final_impermanent_loss_token1: Decimal
    final_net_value_token1: Decimal
    net_pnl_token1: Decimal
    net_return_pct: Decimal
    hodl_return_pct: Decimal
    pnl_vs_hodl_token1: Decimal
    excess_return_vs_hodl_pct: Decimal
    time_in_range_pct: Decimal
    rebalance_count: int
    max_drawdown_pct: Decimal

    def to_dict(self) -> Dict[str, Any]:
        return {
            "policy_name": self.policy_name,
            "policy_type": self.policy_type.value,
            "initial_value_token1": str(self.initial_value_token1),
            "final_inventory_value_token1": str(self.final_inventory_value_token1),
            "total_fee_income_token1": str(self.total_fee_income_token1),
            "total_rebalance_gas_cost_token1": str(self.total_rebalance_gas_cost_token1),
            "total_rebalance_swap_cost_token1": str(self.total_rebalance_swap_cost_token1),
            "total_rebalance_cost_token1": str(self.total_rebalance_cost_token1),
            "final_hodl_value_token1": str(self.final_hodl_value_token1),
            "final_impermanent_loss_token1": str(self.final_impermanent_loss_token1),
            "final_net_value_token1": str(self.final_net_value_token1),
            "net_pnl_token1": str(self.net_pnl_token1),
            "net_return_pct": str(self.net_return_pct),
            "hodl_return_pct": str(self.hodl_return_pct),
            "pnl_vs_hodl_token1": str(self.pnl_vs_hodl_token1),
            "excess_return_vs_hodl_pct": str(self.excess_return_vs_hodl_pct),
            "time_in_range_pct": str(self.time_in_range_pct),
            "rebalance_count": self.rebalance_count,
            "max_drawdown_pct": str(self.max_drawdown_pct),
        }


@dataclass(frozen=True)
class SimulationResult:
    """Complete deterministic output of running a policy against a swap sequence."""

    schema_version: str
    run_id: str
    input_hash: str
    pool_config: PoolConfig
    policy_config: PolicyConfig
    cost_model: RebalanceCostModel
    initial_amount0: int
    initial_amount1: int
    metrics: EvaluationMetrics
    diagnostics: DiagnosticCounters
    rebalances: Tuple[RebalanceEvent, ...]
    snapshots: Tuple[PositionSnapshot, ...]
    swap_results: Tuple[SwapExecutionResult, ...] = field(default_factory=tuple)

    def to_dict(self, include_snapshots: bool = True) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "input_hash": self.input_hash,
            "pool_config": self.pool_config.to_dict(),
            "policy_config": self.policy_config.to_dict(),
            "cost_model": self.cost_model.to_dict(),
            "initial_amount0": str(self.initial_amount0),
            "initial_amount1": str(self.initial_amount1),
            "metrics": self.metrics.to_dict(),
            "diagnostics": self.diagnostics.to_dict(),
            "rebalances": [r.to_dict() for r in self.rebalances],
        }
        if include_snapshots:
            payload["snapshots"] = [s.to_dict() for s in self.snapshots]
            payload["swap_results"] = [sr.to_dict() for sr in self.swap_results]
        return payload
