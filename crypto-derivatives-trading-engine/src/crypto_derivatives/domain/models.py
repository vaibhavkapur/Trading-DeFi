"""Immutable domain data contracts, state models, ledger records, and telemetry counters."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional

from .errors import ContractError, SchemaValidationError, UnsupportedFeatureError
from .precision import ONE, ZERO, TokenAmount, dec_to_str, parse_decimal

SUPPORTED_CONTRACT_TYPES = {"linear_perpetual"}


class FinalityState(str, Enum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    FINALIZED = "FINALIZED"
    REORGED = "REORGED"


class AccountStatus(str, Enum):
    HEALTHY = "HEALTHY"
    MARGIN_WARNING = "MARGIN_WARNING"
    LIQUIDATING = "LIQUIDATING"
    LIQUIDATED = "LIQUIDATED"
    INSOLVENT_SHORTFALL = "INSOLVENT_SHORTFALL"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class TransferDirection(str, Enum):
    DEPOSIT = "DEPOSIT"
    WITHDRAWAL = "WITHDRAWAL"


class LedgerEntryType(str, Enum):
    COLLATERAL_DEPOSIT = "COLLATERAL_DEPOSIT"
    COLLATERAL_WITHDRAWAL = "COLLATERAL_WITHDRAWAL"
    TRADE_FEE = "TRADE_FEE"
    REALIZED_PNL = "REALIZED_PNL"
    FUNDING_PAYMENT = "FUNDING_PAYMENT"
    LIQUIDATION_PNL = "LIQUIDATION_PNL"
    LIQUIDATION_FEE = "LIQUIDATION_FEE"
    INSURANCE_FUND_ABSORPTION = "INSURANCE_FUND_ABSORPTION"


def _validate_timestamp_ms(ts: Any, field_name: str = "timestamp_ms") -> int:
    if isinstance(ts, bool) or not isinstance(ts, int) or ts < 0:
        raise SchemaValidationError(
            f"{field_name} must be a non-negative integer epoch milliseconds, got {ts!r}",
            code="ERR_INVALID_TIMESTAMP",
            context={"field": field_name, "value": repr(ts)},
        )
    return ts


@dataclass(frozen=True)
class ContractSpec:
    """Canonical specification for a linear perpetual futures contract."""

    symbol: str
    base_asset: str
    quote_asset: str
    settlement_asset: str
    settlement_decimals: int
    contract_multiplier: Decimal
    tick_size: Decimal
    lot_size: Decimal
    initial_margin_rate: Decimal
    maintenance_margin_rate: Decimal
    maker_fee_rate: Decimal
    taker_fee_rate: Decimal
    liquidation_fee_rate: Decimal
    funding_interval_ms: int
    max_funding_rate: Decimal = Decimal("0.01")
    contract_type: str = "linear_perpetual"

    def __post_init__(self) -> None:
        if self.contract_type not in SUPPORTED_CONTRACT_TYPES:
            raise UnsupportedFeatureError(
                f"Unsupported contract_type '{self.contract_type}'; only linear_perpetual is supported",
                code="ERR_UNSUPPORTED_CONTRACT_TYPE",
                context={"contract_type": self.contract_type, "symbol": self.symbol},
            )
        if not self.symbol or not self.base_asset or not self.quote_asset or not self.settlement_asset:
            raise ContractError("Contract identifiers must be non-empty strings", code="ERR_INVALID_CONTRACT")
        if isinstance(self.settlement_decimals, bool) or not isinstance(self.settlement_decimals, int) or not (
            0 <= self.settlement_decimals <= 18
        ):
            raise ContractError("settlement_decimals must be in [0, 18]", code="ERR_INVALID_CONTRACT")
        if self.contract_multiplier <= ZERO:
            raise ContractError(
                "contract_multiplier must be strictly positive",
                code="ERR_INVALID_MULTIPLIER",
                context={"symbol": self.symbol, "contract_multiplier": str(self.contract_multiplier)},
            )
        if self.tick_size <= ZERO or self.lot_size <= ZERO:
            raise ContractError("tick_size and lot_size must be strictly positive", code="ERR_INVALID_CONTRACT")
        if not (ZERO < self.maintenance_margin_rate < self.initial_margin_rate <= ONE):
            raise ContractError(
                "Margin rates must satisfy 0 < maintenance_margin_rate < initial_margin_rate <= 1",
                code="ERR_INVALID_MARGIN_RATES",
                context={
                    "symbol": self.symbol,
                    "mmr": str(self.maintenance_margin_rate),
                    "imr": str(self.initial_margin_rate),
                },
            )
        for fee_name, fee_val in (
            ("maker_fee_rate", self.maker_fee_rate),
            ("taker_fee_rate", self.taker_fee_rate),
            ("liquidation_fee_rate", self.liquidation_fee_rate),
        ):
            if fee_val < ZERO or fee_val >= ONE:
                raise ContractError(
                    f"{fee_name} must be in [0, 1), got {fee_val}",
                    code="ERR_INVALID_FEE_RATE",
                )
        if isinstance(self.funding_interval_ms, bool) or not isinstance(self.funding_interval_ms, int) or self.funding_interval_ms <= 0:
            raise ContractError("funding_interval_ms must be a positive integer", code="ERR_INVALID_CONTRACT")
        if self.max_funding_rate <= ZERO or self.max_funding_rate >= ONE:
            raise ContractError("max_funding_rate must be in (0, 1)", code="ERR_INVALID_CONTRACT")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "contract_type": self.contract_type,
            "base_asset": self.base_asset,
            "quote_asset": self.quote_asset,
            "settlement_asset": self.settlement_asset,
            "settlement_decimals": self.settlement_decimals,
            "contract_multiplier": str(self.contract_multiplier),
            "tick_size": str(self.tick_size),
            "lot_size": str(self.lot_size),
            "initial_margin_rate": str(self.initial_margin_rate),
            "maintenance_margin_rate": str(self.maintenance_margin_rate),
            "maker_fee_rate": str(self.maker_fee_rate),
            "taker_fee_rate": str(self.taker_fee_rate),
            "liquidation_fee_rate": str(self.liquidation_fee_rate),
            "funding_interval_ms": self.funding_interval_ms,
            "max_funding_rate": str(self.max_funding_rate),
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "ContractSpec":
        try:
            return cls(
                symbol=str(raw["symbol"]),
                contract_type=str(raw.get("contract_type", "linear_perpetual")),
                base_asset=str(raw["base_asset"]),
                quote_asset=str(raw["quote_asset"]),
                settlement_asset=str(raw["settlement_asset"]),
                settlement_decimals=int(raw["settlement_decimals"]),
                contract_multiplier=parse_decimal(raw["contract_multiplier"], "contract_multiplier"),
                tick_size=parse_decimal(raw["tick_size"], "tick_size"),
                lot_size=parse_decimal(raw["lot_size"], "lot_size"),
                initial_margin_rate=parse_decimal(raw["initial_margin_rate"], "initial_margin_rate"),
                maintenance_margin_rate=parse_decimal(raw["maintenance_margin_rate"], "maintenance_margin_rate"),
                maker_fee_rate=parse_decimal(raw["maker_fee_rate"], "maker_fee_rate"),
                taker_fee_rate=parse_decimal(raw["taker_fee_rate"], "taker_fee_rate"),
                liquidation_fee_rate=parse_decimal(raw["liquidation_fee_rate"], "liquidation_fee_rate"),
                funding_interval_ms=int(raw["funding_interval_ms"]),
                max_funding_rate=parse_decimal(raw.get("max_funding_rate", "0.01"), "max_funding_rate"),
            )
        except KeyError as exc:
            raise SchemaValidationError(
                f"Missing required ContractSpec field: {exc.args[0]}",
                code="ERR_MISSING_FIELD",
                context={"field": exc.args[0]},
            ) from exc


@dataclass(frozen=True)
class CollateralTransfer:
    """Collateral deposit or withdrawal event with explicit chain and finality state."""

    event_id: str
    timestamp_ms: int
    account_id: str
    direction: TransferDirection
    token_amount: TokenAmount
    finality: FinalityState = FinalityState.FINALIZED
    chain_id: str = "sim-chain-1"
    block_number: int = 0
    tx_hash: str = ""

    def __post_init__(self) -> None:
        if not self.event_id:
            raise SchemaValidationError("CollateralTransfer.event_id is required", code="ERR_MISSING_FIELD")
        _validate_timestamp_ms(self.timestamp_ms)
        if not self.account_id:
            raise SchemaValidationError("CollateralTransfer.account_id is required", code="ERR_MISSING_FIELD")
        if self.token_amount.raw_units <= 0:
            raise SchemaValidationError(
                "CollateralTransfer raw_units must be strictly positive",
                code="ERR_INVALID_AMOUNT",
                context={"raw_units": self.token_amount.raw_units},
            )
        if self.block_number < 0:
            raise SchemaValidationError("block_number must be >= 0", code="ERR_INVALID_BLOCK")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "collateral_transfer",
            "event_id": self.event_id,
            "timestamp_ms": self.timestamp_ms,
            "account_id": self.account_id,
            "direction": self.direction.value,
            "asset": self.token_amount.asset,
            "raw_units": self.token_amount.raw_units,
            "decimals": self.token_amount.decimals,
            "finality": self.finality.value,
            "chain_id": self.chain_id,
            "block_number": self.block_number,
            "tx_hash": self.tx_hash,
        }


@dataclass(frozen=True)
class PriceTick:
    """Mark and index price update for a perpetual contract."""

    event_id: str
    timestamp_ms: int
    symbol: str
    mark_price: Decimal
    index_price: Decimal

    def __post_init__(self) -> None:
        if not self.event_id:
            raise SchemaValidationError("PriceTick.event_id is required", code="ERR_MISSING_FIELD")
        _validate_timestamp_ms(self.timestamp_ms)
        if not self.symbol:
            raise SchemaValidationError("PriceTick.symbol is required", code="ERR_MISSING_FIELD")
        if self.mark_price <= ZERO or self.index_price <= ZERO:
            raise SchemaValidationError(
                "mark_price and index_price must be strictly positive",
                code="ERR_INVALID_PRICE",
                context={"mark_price": str(self.mark_price), "index_price": str(self.index_price)},
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "price_tick",
            "event_id": self.event_id,
            "timestamp_ms": self.timestamp_ms,
            "symbol": self.symbol,
            "mark_price": str(self.mark_price),
            "index_price": str(self.index_price),
        }


@dataclass(frozen=True)
class TradeFill:
    """Executed linear perpetual trade fill."""

    event_id: str
    timestamp_ms: int
    account_id: str
    symbol: str
    side: Side
    quantity: Decimal
    price: Decimal
    is_maker: bool = False

    def __post_init__(self) -> None:
        if not self.event_id:
            raise SchemaValidationError("TradeFill.event_id is required", code="ERR_MISSING_FIELD")
        _validate_timestamp_ms(self.timestamp_ms)
        if not self.account_id or not self.symbol:
            raise SchemaValidationError("TradeFill.account_id and symbol are required", code="ERR_MISSING_FIELD")
        if self.quantity <= ZERO:
            raise SchemaValidationError(
                "TradeFill.quantity must be strictly positive",
                code="ERR_INVALID_QUANTITY",
                context={"quantity": str(self.quantity)},
            )
        if self.price <= ZERO:
            raise SchemaValidationError(
                "TradeFill.price must be strictly positive",
                code="ERR_INVALID_PRICE",
                context={"price": str(self.price)},
            )

    @property
    def signed_quantity(self) -> Decimal:
        return self.quantity if self.side == Side.BUY else -self.quantity

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "trade_fill",
            "event_id": self.event_id,
            "timestamp_ms": self.timestamp_ms,
            "account_id": self.account_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "quantity": str(self.quantity),
            "price": str(self.price),
            "is_maker": self.is_maker,
        }


@dataclass(frozen=True)
class FundingRateEvent:
    """Scheduled funding rate accrual event."""

    event_id: str
    timestamp_ms: int
    symbol: str
    funding_rate: Decimal
    mark_price: Optional[Decimal] = None
    index_price: Optional[Decimal] = None

    def __post_init__(self) -> None:
        if not self.event_id:
            raise SchemaValidationError("FundingRateEvent.event_id is required", code="ERR_MISSING_FIELD")
        _validate_timestamp_ms(self.timestamp_ms)
        if not self.symbol:
            raise SchemaValidationError("FundingRateEvent.symbol is required", code="ERR_MISSING_FIELD")
        if self.mark_price is not None and self.mark_price <= ZERO:
            raise SchemaValidationError("FundingRateEvent.mark_price must be > 0", code="ERR_INVALID_PRICE")
        if self.index_price is not None and self.index_price <= ZERO:
            raise SchemaValidationError("FundingRateEvent.index_price must be > 0", code="ERR_INVALID_PRICE")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "funding_rate",
            "event_id": self.event_id,
            "timestamp_ms": self.timestamp_ms,
            "symbol": self.symbol,
            "funding_rate": str(self.funding_rate),
            "mark_price": str(self.mark_price) if self.mark_price is not None else None,
            "index_price": str(self.index_price) if self.index_price is not None else None,
        }


@dataclass
class Position:
    """Mutable open perpetual position state for a single (account_id, symbol)."""

    symbol: str
    size: Decimal = ZERO
    entry_price: Decimal = ZERO
    cumulative_realized_pnl: Decimal = ZERO
    cumulative_funding: Decimal = ZERO
    cumulative_fees: Decimal = ZERO

    def is_open(self) -> bool:
        return self.size != ZERO

    def notional(self, mark_price: Decimal, multiplier: Decimal) -> Decimal:
        return abs(self.size) * multiplier * mark_price

    def unrealized_pnl(self, mark_price: Decimal, multiplier: Decimal) -> Decimal:
        if self.size == ZERO:
            return ZERO
        return self.size * multiplier * (mark_price - self.entry_price)

    def to_dict(self, quote_decimals: int = 8) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "size": str(self.size),
            "entry_price": dec_to_str(self.entry_price, quote_decimals),
            "cumulative_realized_pnl": dec_to_str(self.cumulative_realized_pnl, quote_decimals),
            "cumulative_funding": dec_to_str(self.cumulative_funding, quote_decimals),
            "cumulative_fees": dec_to_str(self.cumulative_fees, quote_decimals),
        }


@dataclass
class AccountState:
    """Mutable account accounting and margin state."""

    account_id: str
    wallet_balance: Decimal = ZERO
    total_deposits: Decimal = ZERO
    total_withdrawals: Decimal = ZERO
    cumulative_realized_pnl: Decimal = ZERO
    cumulative_funding: Decimal = ZERO
    cumulative_fees: Decimal = ZERO
    cumulative_liquidation_fees: Decimal = ZERO
    cumulative_insurance_absorption: Decimal = ZERO
    status: AccountStatus = AccountStatus.HEALTHY
    positions: Dict[str, Position] = field(default_factory=dict)

    def get_position(self, symbol: str) -> Position:
        if symbol not in self.positions:
            self.positions[symbol] = Position(symbol=symbol)
        return self.positions[symbol]


@dataclass(frozen=True)
class LedgerEntry:
    """Immutable double-entry auditable ledger record."""

    entry_id: str
    sequence_no: int
    timestamp_ms: int
    account_id: str
    symbol: Optional[str]
    entry_type: LedgerEntryType
    amount: Decimal
    balance_after: Decimal
    event_id: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self, quote_decimals: int = 8) -> Dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "sequence_no": self.sequence_no,
            "timestamp_ms": self.timestamp_ms,
            "account_id": self.account_id,
            "symbol": self.symbol,
            "entry_type": self.entry_type.value,
            "amount": dec_to_str(self.amount, quote_decimals),
            "balance_after": dec_to_str(self.balance_after, quote_decimals),
            "event_id": self.event_id,
            "metadata": self.metadata,
        }


@dataclass(frozen=True)
class LiquidationRecord:
    """Record of a simulated liquidation transition."""

    liquidation_id: str
    timestamp_ms: int
    event_id: str
    account_id: str
    status_before: AccountStatus
    status_after: AccountStatus
    equity_before: Decimal
    maintenance_margin_before: Decimal
    margin_deficit: Decimal
    closed_positions: List[Dict[str, Any]]
    liquidation_fee: Decimal
    bad_debt_shortfall: Decimal
    wallet_balance_after: Decimal

    def to_dict(self, quote_decimals: int = 8) -> Dict[str, Any]:
        return {
            "liquidation_id": self.liquidation_id,
            "timestamp_ms": self.timestamp_ms,
            "event_id": self.event_id,
            "account_id": self.account_id,
            "status_before": self.status_before.value,
            "status_after": self.status_after.value,
            "equity_before": dec_to_str(self.equity_before, quote_decimals),
            "maintenance_margin_before": dec_to_str(self.maintenance_margin_before, quote_decimals),
            "margin_deficit": dec_to_str(self.margin_deficit, quote_decimals),
            "closed_positions": self.closed_positions,
            "liquidation_fee": dec_to_str(self.liquidation_fee, quote_decimals),
            "bad_debt_shortfall": dec_to_str(self.bad_debt_shortfall, quote_decimals),
            "wallet_balance_after": dec_to_str(self.wallet_balance_after, quote_decimals),
        }


@dataclass(frozen=True)
class AccountSnapshot:
    """Point-in-time margin and valuation snapshot of an account."""

    account_id: str
    status: AccountStatus
    wallet_balance: Decimal
    unrealized_pnl: Decimal
    equity: Decimal
    total_notional: Decimal
    initial_margin_required: Decimal
    maintenance_margin_required: Decimal
    free_margin: Decimal
    margin_ratio: Optional[Decimal]
    positions: Dict[str, Dict[str, Any]]

    def to_dict(self, quote_decimals: int = 8) -> Dict[str, Any]:
        return {
            "account_id": self.account_id,
            "status": self.status.value,
            "wallet_balance": dec_to_str(self.wallet_balance, quote_decimals),
            "unrealized_pnl": dec_to_str(self.unrealized_pnl, quote_decimals),
            "equity": dec_to_str(self.equity, quote_decimals),
            "total_notional": dec_to_str(self.total_notional, quote_decimals),
            "initial_margin_required": dec_to_str(self.initial_margin_required, quote_decimals),
            "maintenance_margin_required": dec_to_str(self.maintenance_margin_required, quote_decimals),
            "free_margin": dec_to_str(self.free_margin, quote_decimals),
            "margin_ratio": dec_to_str(self.margin_ratio, 6) if self.margin_ratio is not None else None,
            "positions": self.positions,
        }


@dataclass
class DiagnosticCounters:
    """Structured diagnostic counters for observability and auditing."""

    events_processed: int = 0
    collateral_settled: int = 0
    collateral_pending_finality: int = 0
    collateral_reorged: int = 0
    price_ticks_processed: int = 0
    trades_executed: int = 0
    funding_events_applied: int = 0
    duplicate_funding_ignored: int = 0
    duplicate_events_ignored: int = 0
    margin_warnings_triggered: int = 0
    liquidations_triggered: int = 0
    margin_shortfalls_recorded: int = 0
    validation_errors: int = 0

    def to_dict(self) -> Dict[str, int]:
        return {
            "events_processed": self.events_processed,
            "collateral_settled": self.collateral_settled,
            "collateral_pending_finality": self.collateral_pending_finality,
            "collateral_reorged": self.collateral_reorged,
            "price_ticks_processed": self.price_ticks_processed,
            "trades_executed": self.trades_executed,
            "funding_events_applied": self.funding_events_applied,
            "duplicate_funding_ignored": self.duplicate_funding_ignored,
            "duplicate_events_ignored": self.duplicate_events_ignored,
            "margin_warnings_triggered": self.margin_warnings_triggered,
            "liquidations_triggered": self.liquidations_triggered,
            "margin_shortfalls_recorded": self.margin_shortfalls_recorded,
            "validation_errors": self.validation_errors,
        }


@dataclass(frozen=True)
class AccountReconciliation:
    account_id: str
    wallet_balance: Decimal
    expected_wallet_from_components: Decimal
    ledger_sum: Decimal
    wallet_component_discrepancy: Decimal
    wallet_ledger_discrepancy: Decimal
    unrealized_pnl: Decimal
    equity: Decimal
    expected_equity: Decimal
    equity_discrepancy: Decimal
    passed: bool

    def to_dict(self, quote_decimals: int = 8) -> Dict[str, Any]:
        return {
            "account_id": self.account_id,
            "wallet_balance": dec_to_str(self.wallet_balance, quote_decimals),
            "expected_wallet_from_components": dec_to_str(self.expected_wallet_from_components, quote_decimals),
            "ledger_sum": dec_to_str(self.ledger_sum, quote_decimals),
            "wallet_component_discrepancy": dec_to_str(self.wallet_component_discrepancy, quote_decimals),
            "wallet_ledger_discrepancy": dec_to_str(self.wallet_ledger_discrepancy, quote_decimals),
            "unrealized_pnl": dec_to_str(self.unrealized_pnl, quote_decimals),
            "equity": dec_to_str(self.equity, quote_decimals),
            "expected_equity": dec_to_str(self.expected_equity, quote_decimals),
            "equity_discrepancy": dec_to_str(self.equity_discrepancy, quote_decimals),
            "passed": self.passed,
        }


@dataclass(frozen=True)
class ReconciliationReport:
    """Full accounting reconciliation report across all accounts and ledger entries."""

    passed: bool
    tolerance: Decimal
    total_accounts: int
    total_ledger_entries: int
    net_funding_across_accounts: Decimal
    total_bad_debt_absorbed: Decimal
    accounts: Dict[str, AccountReconciliation]

    def to_dict(self, quote_decimals: int = 8) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "tolerance": dec_to_str(self.tolerance, quote_decimals),
            "total_accounts": self.total_accounts,
            "total_ledger_entries": self.total_ledger_entries,
            "net_funding_across_accounts": dec_to_str(self.net_funding_across_accounts, quote_decimals),
            "total_bad_debt_absorbed": dec_to_str(self.total_bad_debt_absorbed, quote_decimals),
            "accounts": {
                acct_id: rec.to_dict(quote_decimals)
                for acct_id, rec in sorted(self.accounts.items())
            },
        }


@dataclass(frozen=True)
class SimulationResult:
    """Versioned, self-describing, hash-verified output contract for a simulation run."""

    run_id: str
    engine_version: str
    schema_version: str
    config_hash: str
    input_hash: str
    state_hash: str
    ledger_hash: str
    counters: Dict[str, int]
    accounts: Dict[str, Dict[str, Any]]
    liquidations: List[Dict[str, Any]]
    reconciliation: Dict[str, Any]
    insurance_fund_shortfall: str
    ledger_entry_count: int
    runtime_env: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "engine_version": self.engine_version,
            "schema_version": self.schema_version,
            "config_hash": self.config_hash,
            "input_hash": self.input_hash,
            "state_hash": self.state_hash,
            "ledger_hash": self.ledger_hash,
            "counters": self.counters,
            "accounts": self.accounts,
            "liquidations": self.liquidations,
            "reconciliation": self.reconciliation,
            "insurance_fund_shortfall": self.insurance_fund_shortfall,
            "ledger_entry_count": self.ledger_entry_count,
            "runtime_env": self.runtime_env,
        }
