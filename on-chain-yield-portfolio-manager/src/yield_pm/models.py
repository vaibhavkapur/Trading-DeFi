"""Canonical immutable domain models using exact integer token units and explicit finality."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = "1.0.0"
BPS_DENOMINATOR = 10_000
USD_PRICE_SCALE = 100_000_000  # 1e8 integer fixed-point USD price


class FinalityState(str, Enum):
    """Explicit chain finality state carried at adapter and core boundaries."""

    FINALIZED = "finalized"
    SAFE = "safe"
    PENDING = "pending"


@dataclass(frozen=True)
class ChainContext:
    chain_id: int
    chain_name: str
    block_number: int
    block_timestamp_utc: str
    finality: FinalityState

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chain_id": self.chain_id,
            "chain_name": self.chain_name,
            "block_number": self.block_number,
            "block_timestamp_utc": self.block_timestamp_utc,
            "finality": self.finality.value,
        }


@dataclass(frozen=True)
class AssetSpec:
    symbol: str
    decimals: int
    contract_address: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class OracleQuote:
    asset_symbol: str
    price_usd_e8: int
    timestamp_utc: str
    source: str
    max_staleness_sec: int = 3600
    is_available: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WithdrawalRestrictions:
    paused: bool
    available_liquidity_units: int
    max_withdrawal_per_tx_units: Optional[int] = None
    max_withdrawal_per_epoch_units: Optional[int] = None
    epoch_duration_sec: int = 86_400
    cooldown_sec: int = 0
    exit_fee_bps: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ProtocolRiskProfile:
    protocol_id: str
    risk_tier: int  # 1 (lowest risk) to 5 (highest risk)
    risk_score_bps: int  # Annualized risk haircut in bps
    audit_status: str
    smart_contract_haircut_bps: int = 0
    depeg_sensitivity_bps: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LendingMarketSnapshot:
    market_id: str
    protocol_id: str
    venue_type: str
    asset: AssetSpec
    chain: ChainContext
    supply_apr_bps: int
    reward_apr_bps: int
    protocol_fee_bps: int
    utilization_bps: int
    kink_utilization_bps: int
    slope1_bps: int
    slope2_bps: int
    total_supply_units: int
    total_borrow_units: int
    reserve_units: int
    supply_cap_units: Optional[int]
    entry_gas_units_quote: int
    exit_gas_units_quote: int
    rebalance_gas_units_quote: int
    compound_gas_units_quote: int
    withdrawal: WithdrawalRestrictions
    risk: ProtocolRiskProfile
    oracle: Optional[OracleQuote]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "market_id": self.market_id,
            "protocol_id": self.protocol_id,
            "venue_type": self.venue_type,
            "asset": self.asset.to_dict(),
            "chain": self.chain.to_dict(),
            "supply_apr_bps": self.supply_apr_bps,
            "reward_apr_bps": self.reward_apr_bps,
            "protocol_fee_bps": self.protocol_fee_bps,
            "utilization_bps": self.utilization_bps,
            "kink_utilization_bps": self.kink_utilization_bps,
            "slope1_bps": self.slope1_bps,
            "slope2_bps": self.slope2_bps,
            "total_supply_units": self.total_supply_units,
            "total_borrow_units": self.total_borrow_units,
            "reserve_units": self.reserve_units,
            "supply_cap_units": self.supply_cap_units,
            "entry_gas_units_quote": self.entry_gas_units_quote,
            "exit_gas_units_quote": self.exit_gas_units_quote,
            "rebalance_gas_units_quote": self.rebalance_gas_units_quote,
            "compound_gas_units_quote": self.compound_gas_units_quote,
            "withdrawal": self.withdrawal.to_dict(),
            "risk": self.risk.to_dict(),
            "oracle": self.oracle.to_dict() if self.oracle is not None else None,
        }


@dataclass(frozen=True)
class PortfolioPosition:
    market_id: str
    principal_units: int
    accrued_yield_units: int = 0
    locked_until_utc: Optional[str] = None

    @property
    def total_units(self) -> int:
        return self.principal_units + self.accrued_yield_units

    def to_dict(self) -> Dict[str, Any]:
        return {
            "market_id": self.market_id,
            "principal_units": self.principal_units,
            "accrued_yield_units": self.accrued_yield_units,
            "total_units": self.total_units,
            "locked_until_utc": self.locked_until_utc,
        }


@dataclass(frozen=True)
class PortfolioBalance:
    portfolio_id: str
    base_asset: AssetSpec
    idle_units: int
    positions: Tuple[PortfolioPosition, ...]
    as_of_utc: str

    @property
    def deployed_units(self) -> int:
        return sum(pos.total_units for pos in self.positions)

    @property
    def total_units(self) -> int:
        return self.idle_units + self.deployed_units

    def position_map(self) -> Dict[str, PortfolioPosition]:
        return {pos.market_id: pos for pos in self.positions}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "portfolio_id": self.portfolio_id,
            "base_asset": self.base_asset.to_dict(),
            "idle_units": self.idle_units,
            "deployed_units": self.deployed_units,
            "total_units": self.total_units,
            "as_of_utc": self.as_of_utc,
            "positions": [p.to_dict() for p in self.positions],
        }


@dataclass(frozen=True)
class AllocationConstraints:
    max_protocol_weight_bps: int = 4500
    max_market_weight_bps: int = 3500
    min_idle_reserve_bps: int = 1000
    max_idle_reserve_bps: int = 5000
    max_pool_share_bps: int = 1000
    max_utilization_bps: int = 9000
    max_risk_tier: int = 3
    min_allocation_units: int = 0
    require_finalized: bool = True
    allow_paused_markets: bool = False
    max_oracle_staleness_sec: int = 3600
    min_net_apy_bps: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RiskScenario:
    scenario_id: str
    name: str
    description: str
    seed: int = 20260401
    horizon_days: int = 30
    compounding_periods_per_year: int = 365
    redemption_demand_bps: int = 5000
    rate_shocks_bps: Dict[str, int] = field(default_factory=dict)
    utilization_shocks_bps: Dict[str, int] = field(default_factory=dict)
    liquidity_haircuts_bps: Dict[str, int] = field(default_factory=dict)
    paused_markets: Tuple[str, ...] = field(default_factory=tuple)
    missing_oracle_markets: Tuple[str, ...] = field(default_factory=tuple)
    gas_multiplier_bps: int = 10_000
    principal_loss_bps: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "name": self.name,
            "description": self.description,
            "seed": self.seed,
            "horizon_days": self.horizon_days,
            "compounding_periods_per_year": self.compounding_periods_per_year,
            "redemption_demand_bps": self.redemption_demand_bps,
            "rate_shocks_bps": dict(self.rate_shocks_bps),
            "utilization_shocks_bps": dict(self.utilization_shocks_bps),
            "liquidity_haircuts_bps": dict(self.liquidity_haircuts_bps),
            "paused_markets": list(self.paused_markets),
            "missing_oracle_markets": list(self.missing_oracle_markets),
            "gas_multiplier_bps": self.gas_multiplier_bps,
            "principal_loss_bps": dict(self.principal_loss_bps),
        }


@dataclass(frozen=True)
class MarketYieldBreakdown:
    market_id: str
    protocol_id: str
    principal_units: int
    horizon_days: int
    compounding_periods_per_year: int
    effective_compounding_events: int
    effective_supply_apr_bps: int
    effective_reward_apr_bps: int
    gross_apy_bps: int
    gross_yield_units: int
    protocol_fee_units: int
    action_gas_units: int
    compound_gas_units: int
    total_gas_units: int
    net_yield_units: int
    net_apy_bps: int
    risk_haircut_bps: int
    risk_adjusted_net_apy_bps: int

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AllocationEntry:
    market_id: str
    protocol_id: str
    current_units: int
    target_units: int
    delta_units: int
    weight_bps: int
    pool_share_bps: int
    gross_yield_units: int
    protocol_fee_units: int
    gas_cost_units: int
    net_yield_units: int
    net_apy_bps: int
    risk_adjusted_net_apy_bps: int
    binding_constraints: Tuple[str, ...]
    eligible: bool = True
    exclusion_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["binding_constraints"] = list(self.binding_constraints)
        return data


@dataclass(frozen=True)
class AllocationPlan:
    schema_version: str
    portfolio_id: str
    base_asset: AssetSpec
    as_of_utc: str
    horizon_days: int
    compounding_periods_per_year: int
    total_portfolio_units: int
    current_idle_units: int
    target_idle_units: int
    deployed_units: int
    idle_weight_bps: int
    rounding_residual_units: int
    conservation_delta_units: int
    total_gross_yield_units: int
    total_protocol_fee_units: int
    total_gas_cost_units: int
    total_net_yield_units: int
    portfolio_gross_apy_bps: int
    portfolio_net_apy_bps: int
    portfolio_risk_adjusted_apy_bps: int
    entries: Tuple[AllocationEntry, ...]
    protocol_weights_bps: Dict[str, int]
    diagnostics: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "portfolio_id": self.portfolio_id,
            "base_asset": self.base_asset.to_dict(),
            "as_of_utc": self.as_of_utc,
            "horizon_days": self.horizon_days,
            "compounding_periods_per_year": self.compounding_periods_per_year,
            "total_portfolio_units": self.total_portfolio_units,
            "current_idle_units": self.current_idle_units,
            "target_idle_units": self.target_idle_units,
            "deployed_units": self.deployed_units,
            "idle_weight_bps": self.idle_weight_bps,
            "rounding_residual_units": self.rounding_residual_units,
            "conservation_delta_units": self.conservation_delta_units,
            "total_gross_yield_units": self.total_gross_yield_units,
            "total_protocol_fee_units": self.total_protocol_fee_units,
            "total_gas_cost_units": self.total_gas_cost_units,
            "total_net_yield_units": self.total_net_yield_units,
            "portfolio_gross_apy_bps": self.portfolio_gross_apy_bps,
            "portfolio_net_apy_bps": self.portfolio_net_apy_bps,
            "portfolio_risk_adjusted_apy_bps": self.portfolio_risk_adjusted_apy_bps,
            "entries": [e.to_dict() for e in self.entries],
            "protocol_weights_bps": dict(self.protocol_weights_bps),
            "diagnostics": dict(self.diagnostics),
        }


@dataclass(frozen=True)
class StressWithdrawalEntry:
    market_id: str
    protocol_id: str
    position_units: int
    principal_loss_units: int
    post_loss_position_units: int
    requested_units: int
    gross_redeemed_units: int
    exit_fee_units: int
    gas_cost_units: int
    net_redeemed_units: int
    unredeemable_units: int
    stressed_available_liquidity_units: int
    stressed_supply_apr_bps: int
    stressed_utilization_bps: int
    reason_codes: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["reason_codes"] = list(self.reason_codes)
        return data


@dataclass(frozen=True)
class StressWithdrawalReport:
    schema_version: str
    scenario_id: str
    scenario_name: str
    portfolio_id: str
    as_of_utc: str
    total_portfolio_units: int
    requested_redemption_units: int
    redeemed_from_idle_units: int
    redeemed_from_markets_gross_units: int
    redeemed_from_markets_net_units: int
    total_net_redeemed_units: int
    total_exit_fee_units: int
    total_gas_cost_units: int
    total_principal_loss_units: int
    total_unredeemable_units: int
    redemption_shortfall_units: int
    liquidity_coverage_bps: int
    unredeemable_share_bps: int
    stressed_portfolio_net_apy_bps: int
    market_results: Tuple[StressWithdrawalEntry, ...]
    diagnostics: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "scenario_id": self.scenario_id,
            "scenario_name": self.scenario_name,
            "portfolio_id": self.portfolio_id,
            "as_of_utc": self.as_of_utc,
            "total_portfolio_units": self.total_portfolio_units,
            "requested_redemption_units": self.requested_redemption_units,
            "redeemed_from_idle_units": self.redeemed_from_idle_units,
            "redeemed_from_markets_gross_units": self.redeemed_from_markets_gross_units,
            "redeemed_from_markets_net_units": self.redeemed_from_markets_net_units,
            "total_net_redeemed_units": self.total_net_redeemed_units,
            "total_exit_fee_units": self.total_exit_fee_units,
            "total_gas_cost_units": self.total_gas_cost_units,
            "total_principal_loss_units": self.total_principal_loss_units,
            "total_unredeemable_units": self.total_unredeemable_units,
            "redemption_shortfall_units": self.redemption_shortfall_units,
            "liquidity_coverage_bps": self.liquidity_coverage_bps,
            "unredeemable_share_bps": self.unredeemable_share_bps,
            "stressed_portfolio_net_apy_bps": self.stressed_portfolio_net_apy_bps,
            "market_results": [m.to_dict() for m in self.market_results],
            "diagnostics": dict(self.diagnostics),
        }


@dataclass(frozen=True)
class PaperAction:
    sequence: int
    action_type: str  # WITHDRAW | DEPOSIT | HOLD
    market_id: str
    protocol_id: str
    asset_symbol: str
    amount_units: int
    estimated_gas_units_quote: int
    max_exit_fee_bps: int
    rationale: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PaperProposal:
    schema_version: str
    proposal_id: str
    status: str  # Always "PENDING_APPROVAL"
    execution_mode: str  # Always "PAPER_ONLY"
    live_execution_disabled: bool
    approval_required: bool
    approver_signoffs_required: int
    created_at_utc: str
    portfolio_id: str
    config_id: str
    input_digest: str
    config_digest: str
    chain_contexts: Tuple[ChainContext, ...]
    actions: Tuple[PaperAction, ...]
    allocation_summary: Dict[str, Any]
    stress_summaries: Tuple[Dict[str, Any], ...]
    policy_checks: Tuple[Dict[str, Any], ...]
    warnings: Tuple[str, ...]
    disclaimer: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "status": self.status,
            "execution_mode": self.execution_mode,
            "live_execution_disabled": self.live_execution_disabled,
            "approval_required": self.approval_required,
            "approver_signoffs_required": self.approver_signoffs_required,
            "created_at_utc": self.created_at_utc,
            "portfolio_id": self.portfolio_id,
            "config_id": self.config_id,
            "input_digest": self.input_digest,
            "config_digest": self.config_digest,
            "chain_contexts": [c.to_dict() for c in self.chain_contexts],
            "actions": [a.to_dict() for a in self.actions],
            "allocation_summary": dict(self.allocation_summary),
            "stress_summaries": [dict(s) for s in self.stress_summaries],
            "policy_checks": [dict(p) for p in self.policy_checks],
            "warnings": list(self.warnings),
            "disclaimer": self.disclaimer,
        }


@dataclass(frozen=True)
class RunConfig:
    schema_version: str
    config_id: str
    description: str
    horizon_days: int
    compounding_periods_per_year: int
    seed: int
    execution_mode: str
    approver_signoffs_required: int
    constraints: AllocationConstraints

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "config_id": self.config_id,
            "description": self.description,
            "horizon_days": self.horizon_days,
            "compounding_periods_per_year": self.compounding_periods_per_year,
            "seed": self.seed,
            "execution_mode": self.execution_mode,
            "approver_signoffs_required": self.approver_signoffs_required,
            "constraints": self.constraints.to_dict(),
        }
