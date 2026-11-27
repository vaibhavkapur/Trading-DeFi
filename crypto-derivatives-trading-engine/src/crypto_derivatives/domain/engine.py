"""Core deterministic linear perpetual futures accounting and liquidation engine.

This module is strictly pure domain logic: no filesystem, network, or database I/O.
"""

from __future__ import annotations

import logging
import platform
import sys
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from .. import SCHEMA_VERSION, __version__
from .config import EngineConfig
from .errors import (
    ContractError,
    InsufficientMarginError,
    SchemaValidationError,
    TimestampOrderError,
)
from .models import (
    AccountReconciliation,
    AccountSnapshot,
    AccountState,
    AccountStatus,
    CollateralTransfer,
    ContractSpec,
    DiagnosticCounters,
    FinalityState,
    FundingRateEvent,
    LedgerEntry,
    LedgerEntryType,
    LiquidationRecord,
    PriceTick,
    ReconciliationReport,
    SimulationResult,
    TradeFill,
    TransferDirection,
)
from .precision import ZERO, dec_to_str, quantize, stable_hash, stable_id

logger = logging.getLogger("crypto_derivatives.engine")

DomainEvent = Union[CollateralTransfer, PriceTick, TradeFill, FundingRateEvent]


class PerpetualEngine:
    """Deterministic linear perpetual position, margin, funding, and liquidation engine."""

    def __init__(self, config: Optional[EngineConfig] = None) -> None:
        self.config: EngineConfig = config or EngineConfig()
        self.config.validate()

        self.contracts: Dict[str, ContractSpec] = {}
        self.accounts: Dict[str, AccountState] = {}
        self.mark_prices: Dict[str, Decimal] = {}
        self.index_prices: Dict[str, Decimal] = {}

        self.ledger: List[LedgerEntry] = []
        self.liquidations: List[LiquidationRecord] = []
        self.pending_collateral: Dict[str, CollateralTransfer] = {}
        self.event_log: List[Dict[str, Any]] = []
        self.diagnostic_events: List[Dict[str, Any]] = []
        self.counters: DiagnosticCounters = DiagnosticCounters()

        self.insurance_fund_shortfall: Decimal = self._q(ZERO)
        self._applied_funding_keys: Set[Tuple[str, int]] = set()
        self._processed_event_ids: Set[str] = set()
        self._last_timestamp_ms: Optional[int] = None
        self._sequence_no: int = 0

    # ------------------------------------------------------------------
    # Precision & Accounting Helpers
    # ------------------------------------------------------------------
    def _q(self, value: Decimal) -> Decimal:
        return quantize(
            value,
            self.config.precision.quote_decimals,
            self.config.precision.rounding_mode,
        )

    def _check_timestamp(self, ts_ms: int, event_id: str) -> None:
        if self.config.policy.enforce_monotonic_timestamps and self._last_timestamp_ms is not None:
            if ts_ms < self._last_timestamp_ms:
                self.counters.validation_errors += 1
                raise TimestampOrderError(
                    f"Non-monotonic timestamp {ts_ms} < last processed {self._last_timestamp_ms}",
                    code="ERR_NON_MONOTONIC_TIMESTAMP",
                    context={
                        "event_id": event_id,
                        "timestamp_ms": ts_ms,
                        "last_timestamp_ms": self._last_timestamp_ms,
                    },
                )
        self._last_timestamp_ms = ts_ms

    def _get_or_create_account(self, account_id: str) -> AccountState:
        if account_id not in self.accounts:
            self.accounts[account_id] = AccountState(
                account_id=account_id,
                wallet_balance=self._q(ZERO),
                total_deposits=self._q(ZERO),
                total_withdrawals=self._q(ZERO),
                cumulative_realized_pnl=self._q(ZERO),
                cumulative_funding=self._q(ZERO),
                cumulative_fees=self._q(ZERO),
                cumulative_liquidation_fees=self._q(ZERO),
                cumulative_insurance_absorption=self._q(ZERO),
            )
        return self.accounts[account_id]

    def _require_contract(self, symbol: str) -> ContractSpec:
        if symbol not in self.contracts:
            self.counters.validation_errors += 1
            raise ContractError(
                f"Unknown contract symbol '{symbol}'",
                code="ERR_UNKNOWN_CONTRACT",
                context={"symbol": symbol},
            )
        return self.contracts[symbol]

    def _post_ledger(
        self,
        *,
        timestamp_ms: int,
        account: AccountState,
        symbol: Optional[str],
        entry_type: LedgerEntryType,
        amount: Decimal,
        event_id: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> LedgerEntry:
        q_amount = self._q(amount)
        account.wallet_balance = self._q(account.wallet_balance + q_amount)
        self._sequence_no += 1
        entry_payload = {
            "sequence_no": self._sequence_no,
            "timestamp_ms": timestamp_ms,
            "account_id": account.account_id,
            "symbol": symbol,
            "entry_type": entry_type.value,
            "amount": dec_to_str(q_amount, self.config.precision.quote_decimals),
            "event_id": event_id,
        }
        entry = LedgerEntry(
            entry_id=stable_id("led", entry_payload),
            sequence_no=self._sequence_no,
            timestamp_ms=timestamp_ms,
            account_id=account.account_id,
            symbol=symbol,
            entry_type=entry_type,
            amount=q_amount,
            balance_after=account.wallet_balance,
            event_id=event_id,
            metadata=dict(metadata or {}),
        )
        self.ledger.append(entry)
        return entry

    def _record_diagnostic(self, level: str, code: str, message: str, **context: Any) -> None:
        record = {"level": level, "code": code, "message": message, "context": context}
        self.diagnostic_events.append(record)
        log_fn = getattr(logger, level.lower(), logger.info)
        log_fn("%s | %s | %s", code, message, context)

    # ------------------------------------------------------------------
    # Contract Registration
    # ------------------------------------------------------------------
    def register_contract(self, spec: ContractSpec) -> None:
        """Register a validated linear perpetual contract specification."""
        if spec.symbol in self.contracts:
            raise ContractError(
                f"Contract '{spec.symbol}' is already registered",
                code="ERR_DUPLICATE_CONTRACT",
                context={"symbol": spec.symbol},
            )
        if spec.settlement_decimals > self.config.precision.quote_decimals:
            raise ContractError(
                f"Contract settlement_decimals ({spec.settlement_decimals}) exceeds engine quote_decimals ({self.config.precision.quote_decimals})",
                code="ERR_PRECISION_MISMATCH",
            )
        self.contracts[spec.symbol] = spec

    # ------------------------------------------------------------------
    # Event Dispatch
    # ------------------------------------------------------------------
    def process_event(self, event: DomainEvent) -> None:
        """Process a canonical domain event deterministically."""
        if isinstance(event, CollateralTransfer):
            self.apply_collateral_transfer(event)
        elif isinstance(event, PriceTick):
            self.apply_price_tick(event)
        elif isinstance(event, TradeFill):
            self.apply_trade_fill(event)
        elif isinstance(event, FundingRateEvent):
            self.apply_funding_rate(event)
        else:
            self.counters.validation_errors += 1
            raise SchemaValidationError(
                f"Unsupported event type: {type(event).__name__}",
                code="ERR_UNSUPPORTED_EVENT",
            )

    def _register_event_id(self, event_id: str, event_dict: Dict[str, Any]) -> bool:
        if event_id in self._processed_event_ids:
            self.counters.duplicate_events_ignored += 1
            self._record_diagnostic(
                "WARNING",
                "DIAG_DUPLICATE_EVENT",
                f"Duplicate event_id '{event_id}' ignored",
                event_id=event_id,
            )
            return False
        self._processed_event_ids.add(event_id)
        self.event_log.append(event_dict)
        self.counters.events_processed += 1
        return True

    # ------------------------------------------------------------------
    # Collateral Accounting with Explicit Finality State
    # ------------------------------------------------------------------
    def apply_collateral_transfer(self, transfer: CollateralTransfer) -> None:
        """Apply a collateral deposit or withdrawal honoring chain finality policy."""
        self._check_timestamp(transfer.timestamp_ms, transfer.event_id)
        if transfer.event_id in self._processed_event_ids:
            self._register_event_id(transfer.event_id, transfer.to_dict())
            return

        if transfer.finality == FinalityState.REORGED:
            self._register_event_id(transfer.event_id, transfer.to_dict())
            self.pending_collateral.pop(transfer.tx_hash or transfer.event_id, None)
            self.counters.collateral_reorged += 1
            self._record_diagnostic(
                "WARNING",
                "DIAG_COLLATERAL_REORGED",
                f"Reorged collateral transfer dropped for {transfer.account_id}",
                event_id=transfer.event_id,
                tx_hash=transfer.tx_hash,
            )
            return

        if self.config.policy.require_finalized_collateral and transfer.finality != FinalityState.FINALIZED:
            self._register_event_id(transfer.event_id, transfer.to_dict())
            key = transfer.tx_hash or transfer.event_id
            self.pending_collateral[key] = transfer
            self.counters.collateral_pending_finality += 1
            self._record_diagnostic(
                "INFO",
                "DIAG_COLLATERAL_HELD",
                f"Collateral transfer held pending finality ({transfer.finality.value})",
                event_id=transfer.event_id,
                account_id=transfer.account_id,
                finality=transfer.finality.value,
            )
            return

        amount = self._q(transfer.token_amount.to_decimal())
        account = self._get_or_create_account(transfer.account_id)

        if transfer.direction == TransferDirection.WITHDRAWAL:
            snap = self.snapshot_account(account.account_id)
            if amount > snap.free_margin or amount > account.wallet_balance:
                self.counters.validation_errors += 1
                raise InsufficientMarginError(
                    f"Withdrawal of {amount} exceeds available margin ({snap.free_margin}) or wallet ({account.wallet_balance})",
                    code="ERR_INSUFFICIENT_WITHDRAWABLE_MARGIN",
                    context={
                        "account_id": account.account_id,
                        "requested": str(amount),
                        "free_margin": str(snap.free_margin),
                        "wallet_balance": str(account.wallet_balance),
                    },
                )

        # Validation succeeded; register and commit transactionally
        self._register_event_id(transfer.event_id, transfer.to_dict())
        if transfer.tx_hash:
            self.pending_collateral.pop(transfer.tx_hash, None)

        if transfer.direction == TransferDirection.DEPOSIT:
            account.total_deposits = self._q(account.total_deposits + amount)
            self._post_ledger(
                timestamp_ms=transfer.timestamp_ms,
                account=account,
                symbol=None,
                entry_type=LedgerEntryType.COLLATERAL_DEPOSIT,
                amount=amount,
                event_id=transfer.event_id,
                metadata={
                    "asset": transfer.token_amount.asset,
                    "raw_units": transfer.token_amount.raw_units,
                    "decimals": transfer.token_amount.decimals,
                    "chain_id": transfer.chain_id,
                    "block_number": transfer.block_number,
                    "tx_hash": transfer.tx_hash,
                    "finality": transfer.finality.value,
                },
            )
            self.counters.collateral_settled += 1
            self._refresh_account_status_without_liquidation(account)
        else:
            account.total_withdrawals = self._q(account.total_withdrawals + amount)
            self._post_ledger(
                timestamp_ms=transfer.timestamp_ms,
                account=account,
                symbol=None,
                entry_type=LedgerEntryType.COLLATERAL_WITHDRAWAL,
                amount=-amount,
                event_id=transfer.event_id,
                metadata={
                    "asset": transfer.token_amount.asset,
                    "raw_units": transfer.token_amount.raw_units,
                    "decimals": transfer.token_amount.decimals,
                    "chain_id": transfer.chain_id,
                    "block_number": transfer.block_number,
                    "tx_hash": transfer.tx_hash,
                    "finality": transfer.finality.value,
                },
            )
            self.counters.collateral_settled += 1
            self._refresh_account_status_without_liquidation(account)

    # ------------------------------------------------------------------
    # Price Updates & Margin / Liquidation Evaluation
    # ------------------------------------------------------------------
    def apply_price_tick(self, tick: PriceTick) -> None:
        """Update mark and index prices and evaluate maintenance margin across all accounts."""
        self._require_contract(tick.symbol)
        self._check_timestamp(tick.timestamp_ms, tick.event_id)
        if not self._register_event_id(tick.event_id, tick.to_dict()):
            return

        self.mark_prices[tick.symbol] = self._q(tick.mark_price)
        self.index_prices[tick.symbol] = self._q(tick.index_price)
        self.counters.price_ticks_processed += 1

        self._evaluate_all_accounts_margin(tick.timestamp_ms, tick.event_id)

    # ------------------------------------------------------------------
    # Trade Execution (Open, Add, Partial Close, Full Close, Flip)
    # ------------------------------------------------------------------
    def apply_trade_fill(self, fill: TradeFill) -> None:
        """Apply a linear perpetual trade fill with exact multiplier, P&L, fee, and margin checks."""
        spec = self._require_contract(fill.symbol)
        self._check_timestamp(fill.timestamp_ms, fill.event_id)

        # Validate lot size & tick size alignment
        if (fill.quantity % spec.lot_size) != ZERO:
            self.counters.validation_errors += 1
            raise SchemaValidationError(
                f"Trade quantity {fill.quantity} is not a multiple of lot_size {spec.lot_size}",
                code="ERR_LOT_SIZE_ALIGNMENT",
                context={"symbol": fill.symbol, "quantity": str(fill.quantity), "lot_size": str(spec.lot_size)},
            )
        if (fill.price % spec.tick_size) != ZERO:
            self.counters.validation_errors += 1
            raise SchemaValidationError(
                f"Trade price {fill.price} is not a multiple of tick_size {spec.tick_size}",
                code="ERR_TICK_SIZE_ALIGNMENT",
                context={"symbol": fill.symbol, "price": str(fill.price), "tick_size": str(spec.tick_size)},
            )

        if fill.event_id in self._processed_event_ids:
            self._register_event_id(fill.event_id, fill.to_dict())
            return

        effective_mark = self.mark_prices.get(fill.symbol, self._q(fill.price))
        account = self._get_or_create_account(fill.account_id)
        existing_target_pos = account.positions.get(fill.symbol)

        old_size = existing_target_pos.size if existing_target_pos is not None else ZERO
        old_entry = existing_target_pos.entry_price if existing_target_pos is not None else self._q(ZERO)
        delta = fill.signed_quantity
        new_size = old_size + delta

        notional_traded = fill.quantity * spec.contract_multiplier * fill.price
        fee_rate = spec.maker_fee_rate if fill.is_maker else spec.taker_fee_rate
        fee = self._q(notional_traded * fee_rate)

        # Determine whether trade is increasing risk exposure
        is_risk_increasing = abs(new_size) > abs(old_size)

        # Compute realized P&L and new entry price
        realized_pnl = self._q(ZERO)
        if old_size == ZERO:
            new_entry = self._q(fill.price)
        elif (old_size > ZERO and delta > ZERO) or (old_size < ZERO and delta < ZERO):
            # Increasing existing same-direction position -> weighted average entry price
            total_qty = abs(old_size) + abs(delta)
            weighted_numerator = (abs(old_size) * old_entry) + (abs(delta) * fill.price)
            new_entry = self._q(weighted_numerator / total_qty)
        else:
            # Opposite direction: partial close, full close, or flip
            closed_qty = min(abs(old_size), abs(delta))
            direction_sign = Decimal("1") if old_size > ZERO else Decimal("-1")
            realized_pnl = self._q(direction_sign * closed_qty * spec.contract_multiplier * (fill.price - old_entry))
            if new_size == ZERO:
                new_entry = self._q(ZERO)
            elif abs(delta) < abs(old_size):
                # Partial close preserves original entry price
                new_entry = old_entry
            else:
                # Flip: remainder opens at fill execution price
                new_entry = self._q(fill.price)

        # Pre-trade Initial Margin check for risk-increasing trades (atomic: reject cleanly without mutating state)
        if is_risk_increasing:
            projected_wallet = self._q(account.wallet_balance + realized_pnl - fee)
            projected_upnl = self._q(ZERO)
            projected_imr = self._q(ZERO)
            candidate_symbols = set(account.positions.keys()) | {fill.symbol}
            for sym in sorted(candidate_symbols):
                c_spec = self.contracts[sym]
                m_price = effective_mark if sym == fill.symbol else self.mark_prices[sym]
                if sym == fill.symbol:
                    sim_size = new_size
                    sim_entry = new_entry
                else:
                    existing_pos = account.positions[sym]
                    sim_size = existing_pos.size
                    sim_entry = existing_pos.entry_price
                if sim_size != ZERO:
                    projected_upnl = self._q(
                        projected_upnl + self._q(sim_size * c_spec.contract_multiplier * (m_price - sim_entry))
                    )
                    projected_imr = self._q(
                        projected_imr + self._q(abs(sim_size) * c_spec.contract_multiplier * m_price * c_spec.initial_margin_rate)
                    )
            projected_equity = self._q(projected_wallet + projected_upnl)
            if projected_equity < projected_imr:
                self.counters.validation_errors += 1
                raise InsufficientMarginError(
                    f"Insufficient initial margin for {fill.account_id} on {fill.symbol}: "
                    f"projected equity {projected_equity} < required IM {projected_imr}",
                    code="ERR_INSUFFICIENT_INITIAL_MARGIN",
                    context={
                        "account_id": fill.account_id,
                        "symbol": fill.symbol,
                        "projected_equity": str(projected_equity),
                        "required_im": str(projected_imr),
                    },
                )

        # Validation succeeded; register event, create position if needed, and seed initial prices
        self._register_event_id(fill.event_id, fill.to_dict())
        if fill.symbol not in self.mark_prices:
            self.mark_prices[fill.symbol] = effective_mark
            self.index_prices[fill.symbol] = effective_mark

        # Commit position update
        pos = account.get_position(fill.symbol)
        pos.size = new_size
        pos.entry_price = new_entry
        if realized_pnl != ZERO:
            pos.cumulative_realized_pnl = self._q(pos.cumulative_realized_pnl + realized_pnl)
            account.cumulative_realized_pnl = self._q(account.cumulative_realized_pnl + realized_pnl)
            self._post_ledger(
                timestamp_ms=fill.timestamp_ms,
                account=account,
                symbol=fill.symbol,
                entry_type=LedgerEntryType.REALIZED_PNL,
                amount=realized_pnl,
                event_id=fill.event_id,
                metadata={
                    "side": fill.side.value,
                    "quantity": str(fill.quantity),
                    "price": str(fill.price),
                    "old_size": str(old_size),
                    "new_size": str(new_size),
                    "contract_multiplier": str(spec.contract_multiplier),
                },
            )

        if fee != ZERO:
            pos.cumulative_fees = self._q(pos.cumulative_fees + fee)
            account.cumulative_fees = self._q(account.cumulative_fees + fee)
            self._post_ledger(
                timestamp_ms=fill.timestamp_ms,
                account=account,
                symbol=fill.symbol,
                entry_type=LedgerEntryType.TRADE_FEE,
                amount=-fee,
                event_id=fill.event_id,
                metadata={
                    "side": fill.side.value,
                    "quantity": str(fill.quantity),
                    "price": str(fill.price),
                    "is_maker": fill.is_maker,
                    "fee_rate": str(fee_rate),
                },
            )

        self.counters.trades_executed += 1
        self._evaluate_account_margin(account, fill.timestamp_ms, fill.event_id)

    # ------------------------------------------------------------------
    # Funding Accrual at Scheduled Timestamps
    # ------------------------------------------------------------------
    def apply_funding_rate(self, event: FundingRateEvent) -> None:
        """Accrue funding for all accounts holding open positions in event.symbol."""
        spec = self._require_contract(event.symbol)
        self._check_timestamp(event.timestamp_ms, event.event_id)

        if self.config.policy.enforce_strict_funding_schedule:
            if (event.timestamp_ms % spec.funding_interval_ms) != 0:
                self.counters.validation_errors += 1
                raise SchemaValidationError(
                    f"Funding timestamp {event.timestamp_ms} is not aligned to funding_interval_ms {spec.funding_interval_ms}",
                    code="ERR_UNSCHEDULED_FUNDING_TIMESTAMP",
                    context={
                        "symbol": event.symbol,
                        "timestamp_ms": event.timestamp_ms,
                        "funding_interval_ms": spec.funding_interval_ms,
                    },
                )

        if abs(event.funding_rate) > spec.max_funding_rate:
            self.counters.validation_errors += 1
            raise SchemaValidationError(
                f"Funding rate {event.funding_rate} exceeds contract max_funding_rate {spec.max_funding_rate}",
                code="ERR_FUNDING_RATE_OUT_OF_BOUNDS",
                context={
                    "symbol": event.symbol,
                    "funding_rate": str(event.funding_rate),
                    "max_funding_rate": str(spec.max_funding_rate),
                },
            )

        # Idempotent duplicate funding protection keyed by (symbol, timestamp_ms)
        funding_key = (event.symbol, event.timestamp_ms)
        if funding_key in self._applied_funding_keys:
            self.counters.duplicate_funding_ignored += 1
            self._record_diagnostic(
                "WARNING",
                "DIAG_DUPLICATE_FUNDING",
                f"Duplicate funding event ignored for {event.symbol} at {event.timestamp_ms}",
                event_id=event.event_id,
                symbol=event.symbol,
                timestamp_ms=event.timestamp_ms,
            )
            return

        if not self._register_event_id(event.event_id, event.to_dict()):
            return

        # Update mark/index prices if supplied on the funding event
        if event.mark_price is not None:
            self.mark_prices[event.symbol] = self._q(event.mark_price)
        if event.index_price is not None:
            self.index_prices[event.symbol] = self._q(event.index_price)

        basis = self.config.policy.funding_price_basis
        basis_price = self.mark_prices.get(event.symbol) if basis == "mark" else self.index_prices.get(event.symbol)
        if basis_price is None:
            self.counters.validation_errors += 1
            raise SchemaValidationError(
                f"No {basis} price available for funding accrual on {event.symbol}",
                code="ERR_MISSING_FUNDING_PRICE",
                context={"symbol": event.symbol, "basis": basis},
            )

        self._applied_funding_keys.add(funding_key)
        self.counters.funding_events_applied += 1

        # Deterministic account order
        for account_id in sorted(self.accounts.keys()):
            account = self.accounts[account_id]
            pos = account.positions.get(event.symbol)
            if pos is None or pos.size == ZERO:
                continue

            # Linear perpetual funding cashflow:
            # cashflow = - (size * contract_multiplier * basis_price * funding_rate)
            # Positive rate => longs pay (-), shorts receive (+).
            # Negative rate => shorts pay (-), longs receive (+).
            raw_cashflow = -(pos.size * spec.contract_multiplier * basis_price * event.funding_rate)
            cashflow = self._q(raw_cashflow)

            pos.cumulative_funding = self._q(pos.cumulative_funding + cashflow)
            account.cumulative_funding = self._q(account.cumulative_funding + cashflow)
            self._post_ledger(
                timestamp_ms=event.timestamp_ms,
                account=account,
                symbol=event.symbol,
                entry_type=LedgerEntryType.FUNDING_PAYMENT,
                amount=cashflow,
                event_id=event.event_id,
                metadata={
                    "position_size": str(pos.size),
                    "contract_multiplier": str(spec.contract_multiplier),
                    "basis": basis,
                    "basis_price": str(basis_price),
                    "funding_rate": str(event.funding_rate),
                },
            )

        # Post-funding maintenance margin check
        self._evaluate_all_accounts_margin(event.timestamp_ms, event.event_id)

    # ------------------------------------------------------------------
    # Margin Computation & Simulated Liquidation Transitions
    # ------------------------------------------------------------------
    def snapshot_account(self, account_id: str) -> AccountSnapshot:
        """Compute an exact point-in-time margin and valuation snapshot."""
        account = self._get_or_create_account(account_id)
        total_upnl = self._q(ZERO)
        total_notional = self._q(ZERO)
        total_im = self._q(ZERO)
        total_mm = self._q(ZERO)
        positions_view: Dict[str, Dict[str, Any]] = {}

        for sym in sorted(account.positions.keys()):
            pos = account.positions[sym]
            spec = self.contracts[sym]
            mark = self.mark_prices.get(sym, pos.entry_price)
            upnl = self._q(pos.unrealized_pnl(mark, spec.contract_multiplier)) if pos.is_open() else self._q(ZERO)
            notional = self._q(pos.notional(mark, spec.contract_multiplier)) if pos.is_open() else self._q(ZERO)
            im = self._q(notional * spec.initial_margin_rate) if pos.is_open() else self._q(ZERO)
            mm = self._q(notional * spec.maintenance_margin_rate) if pos.is_open() else self._q(ZERO)

            total_upnl = self._q(total_upnl + upnl)
            total_notional = self._q(total_notional + notional)
            total_im = self._q(total_im + im)
            total_mm = self._q(total_mm + mm)

            pos_dict = pos.to_dict(self.config.precision.quote_decimals)
            pos_dict["mark_price"] = dec_to_str(mark, self.config.precision.quote_decimals)
            pos_dict["notional"] = dec_to_str(notional, self.config.precision.quote_decimals)
            pos_dict["unrealized_pnl"] = dec_to_str(upnl, self.config.precision.quote_decimals)
            pos_dict["initial_margin_required"] = dec_to_str(im, self.config.precision.quote_decimals)
            pos_dict["maintenance_margin_required"] = dec_to_str(mm, self.config.precision.quote_decimals)
            positions_view[sym] = pos_dict

        equity = self._q(account.wallet_balance + total_upnl)
        free_margin = self._q(equity - total_im)
        margin_ratio: Optional[Decimal] = None
        if total_mm > ZERO:
            margin_ratio = quantize(equity / total_mm, 6, self.config.precision.rounding_mode)

        return AccountSnapshot(
            account_id=account.account_id,
            status=account.status,
            wallet_balance=account.wallet_balance,
            unrealized_pnl=total_upnl,
            equity=equity,
            total_notional=total_notional,
            initial_margin_required=total_im,
            maintenance_margin_required=total_mm,
            free_margin=free_margin,
            margin_ratio=margin_ratio,
            positions=positions_view,
        )

    def _refresh_account_status_without_liquidation(self, account: AccountState) -> None:
        snap = self.snapshot_account(account.account_id)
        if snap.maintenance_margin_required == ZERO:
            if account.wallet_balance >= ZERO:
                account.status = AccountStatus.HEALTHY
            else:
                account.status = AccountStatus.INSOLVENT_SHORTFALL
            return
        warn_threshold = self._q(snap.maintenance_margin_required * self.config.policy.margin_warning_factor)
        if snap.equity > warn_threshold:
            account.status = AccountStatus.HEALTHY
        elif snap.equity > snap.maintenance_margin_required:
            account.status = AccountStatus.MARGIN_WARNING

    def _evaluate_all_accounts_margin(self, timestamp_ms: int, event_id: str) -> None:
        for account_id in sorted(self.accounts.keys()):
            self._evaluate_account_margin(self.accounts[account_id], timestamp_ms, event_id)

    def _evaluate_account_margin(self, account: AccountState, timestamp_ms: int, event_id: str) -> None:
        snap = self.snapshot_account(account.account_id)
        if snap.maintenance_margin_required == ZERO:
            if account.wallet_balance >= ZERO and account.status == AccountStatus.MARGIN_WARNING:
                account.status = AccountStatus.HEALTHY
            return

        warn_threshold = self._q(snap.maintenance_margin_required * self.config.policy.margin_warning_factor)

        if snap.equity <= snap.maintenance_margin_required:
            self._execute_liquidation(account, snap, timestamp_ms, event_id)
        elif snap.equity <= warn_threshold:
            if account.status != AccountStatus.MARGIN_WARNING:
                self.counters.margin_warnings_triggered += 1
                self._record_diagnostic(
                    "WARNING",
                    "DIAG_MARGIN_WARNING",
                    f"Account {account.account_id} entered MARGIN_WARNING (equity={snap.equity}, mm={snap.maintenance_margin_required})",
                    account_id=account.account_id,
                    equity=str(snap.equity),
                    maintenance_margin=str(snap.maintenance_margin_required),
                )
            account.status = AccountStatus.MARGIN_WARNING
        else:
            account.status = AccountStatus.HEALTHY

    def _execute_liquidation(
        self,
        account: AccountState,
        snap_before: AccountSnapshot,
        timestamp_ms: int,
        event_id: str,
    ) -> None:
        """Execute deterministic full liquidation transition per reference policy."""
        status_before = account.status
        account.status = AccountStatus.LIQUIDATING
        margin_deficit = self._q(snap_before.maintenance_margin_required - snap_before.equity)

        closed_positions: List[Dict[str, Any]] = []
        total_liq_fee = self._q(ZERO)

        for sym in sorted(account.positions.keys()):
            pos = account.positions[sym]
            if not pos.is_open():
                continue

            spec = self.contracts[sym]
            liq_price = self.mark_prices[sym]
            closed_size = pos.size
            entry_price = pos.entry_price
            liq_pnl = self._q(closed_size * spec.contract_multiplier * (liq_price - entry_price))
            notional = self._q(abs(closed_size) * spec.contract_multiplier * liq_price)
            liq_fee = self._q(notional * spec.liquidation_fee_rate)

            # Close position
            pos.size = ZERO
            pos.entry_price = self._q(ZERO)
            pos.cumulative_realized_pnl = self._q(pos.cumulative_realized_pnl + liq_pnl)
            account.cumulative_realized_pnl = self._q(account.cumulative_realized_pnl + liq_pnl)

            if liq_pnl != ZERO:
                self._post_ledger(
                    timestamp_ms=timestamp_ms,
                    account=account,
                    symbol=sym,
                    entry_type=LedgerEntryType.LIQUIDATION_PNL,
                    amount=liq_pnl,
                    event_id=event_id,
                    metadata={
                        "closed_size": str(closed_size),
                        "entry_price": str(entry_price),
                        "liquidation_price": str(liq_price),
                        "contract_multiplier": str(spec.contract_multiplier),
                    },
                )

            if liq_fee != ZERO:
                total_liq_fee = self._q(total_liq_fee + liq_fee)
                account.cumulative_liquidation_fees = self._q(account.cumulative_liquidation_fees + liq_fee)
                self._post_ledger(
                    timestamp_ms=timestamp_ms,
                    account=account,
                    symbol=sym,
                    entry_type=LedgerEntryType.LIQUIDATION_FEE,
                    amount=-liq_fee,
                    event_id=event_id,
                    metadata={
                        "notional": str(notional),
                        "liquidation_fee_rate": str(spec.liquidation_fee_rate),
                    },
                )

            closed_positions.append(
                {
                    "symbol": sym,
                    "closed_size": str(closed_size),
                    "entry_price": dec_to_str(entry_price, self.config.precision.quote_decimals),
                    "liquidation_price": dec_to_str(liq_price, self.config.precision.quote_decimals),
                    "realized_pnl": dec_to_str(liq_pnl, self.config.precision.quote_decimals),
                    "liquidation_fee": dec_to_str(liq_fee, self.config.precision.quote_decimals),
                }
            )

        bad_debt = self._q(ZERO)
        if account.wallet_balance < ZERO:
            bad_debt = self._q(-account.wallet_balance)
            self.counters.margin_shortfalls_recorded += 1
            account.status = AccountStatus.INSOLVENT_SHORTFALL

            if self.config.policy.absorb_bad_debt_via_insurance:
                self.insurance_fund_shortfall = self._q(self.insurance_fund_shortfall + bad_debt)
                account.cumulative_insurance_absorption = self._q(
                    account.cumulative_insurance_absorption + bad_debt
                )
                self._post_ledger(
                    timestamp_ms=timestamp_ms,
                    account=account,
                    symbol=None,
                    entry_type=LedgerEntryType.INSURANCE_FUND_ABSORPTION,
                    amount=bad_debt,
                    event_id=event_id,
                    metadata={"bad_debt_shortfall": str(bad_debt)},
                )
        else:
            account.status = AccountStatus.LIQUIDATED

        self.counters.liquidations_triggered += 1
        liq_record = LiquidationRecord(
            liquidation_id=stable_id(
                "liq",
                {
                    "timestamp_ms": timestamp_ms,
                    "event_id": event_id,
                    "account_id": account.account_id,
                    "closed_positions": closed_positions,
                },
            ),
            timestamp_ms=timestamp_ms,
            event_id=event_id,
            account_id=account.account_id,
            status_before=status_before,
            status_after=account.status,
            equity_before=snap_before.equity,
            maintenance_margin_before=snap_before.maintenance_margin_required,
            margin_deficit=margin_deficit,
            closed_positions=closed_positions,
            liquidation_fee=total_liq_fee,
            bad_debt_shortfall=bad_debt,
            wallet_balance_after=account.wallet_balance,
        )
        self.liquidations.append(liq_record)
        bad_debt_str = dec_to_str(bad_debt, self.config.precision.quote_decimals)
        self._record_diagnostic(
            "WARNING",
            "DIAG_LIQUIDATION_EXECUTED",
            f"Liquidated account {account.account_id} -> {account.status.value} (bad_debt={bad_debt_str})",
            liquidation_id=liq_record.liquidation_id,
            account_id=account.account_id,
            status_after=account.status.value,
            bad_debt=bad_debt_str,
        )

    # ------------------------------------------------------------------
    # Reconciliation & Deterministic State Hashing
    # ------------------------------------------------------------------
    def reconcile(self) -> ReconciliationReport:
        """Reconcile wallet balances, ledger entries, trades, funding, and unrealized P&L."""
        tol = self.config.policy.reconciliation_tolerance
        ledger_by_acct: Dict[str, Decimal] = {}
        for entry in self.ledger:
            prev = ledger_by_acct.get(entry.account_id, self._q(ZERO))
            ledger_by_acct[entry.account_id] = self._q(prev + entry.amount)

        acct_reports: Dict[str, AccountReconciliation] = {}
        all_passed = True
        net_funding = self._q(ZERO)
        total_bad_debt_absorbed = self._q(ZERO)

        for acct_id in sorted(self.accounts.keys()):
            acct = self.accounts[acct_id]
            snap = self.snapshot_account(acct_id)

            expected_wallet = self._q(
                acct.total_deposits
                - acct.total_withdrawals
                + acct.cumulative_realized_pnl
                + acct.cumulative_funding
                - acct.cumulative_fees
                - acct.cumulative_liquidation_fees
                + acct.cumulative_insurance_absorption
            )
            ledger_sum = ledger_by_acct.get(acct_id, self._q(ZERO))

            wallet_comp_disc = self._q(acct.wallet_balance - expected_wallet)
            wallet_led_disc = self._q(acct.wallet_balance - ledger_sum)

            expected_equity = self._q(acct.wallet_balance + snap.unrealized_pnl)
            equity_disc = self._q(snap.equity - expected_equity)

            passed = (
                abs(wallet_comp_disc) <= tol
                and abs(wallet_led_disc) <= tol
                and abs(equity_disc) <= tol
            )
            if not passed:
                all_passed = False

            net_funding = self._q(net_funding + acct.cumulative_funding)
            total_bad_debt_absorbed = self._q(total_bad_debt_absorbed + acct.cumulative_insurance_absorption)

            acct_reports[acct_id] = AccountReconciliation(
                account_id=acct_id,
                wallet_balance=acct.wallet_balance,
                expected_wallet_from_components=expected_wallet,
                ledger_sum=ledger_sum,
                wallet_component_discrepancy=wallet_comp_disc,
                wallet_ledger_discrepancy=wallet_led_disc,
                unrealized_pnl=snap.unrealized_pnl,
                equity=snap.equity,
                expected_equity=expected_equity,
                equity_discrepancy=equity_disc,
                passed=passed,
            )

        return ReconciliationReport(
            passed=all_passed,
            tolerance=tol,
            total_accounts=len(acct_reports),
            total_ledger_entries=len(self.ledger),
            net_funding_across_accounts=net_funding,
            total_bad_debt_absorbed=total_bad_debt_absorbed,
            accounts=acct_reports,
        )

    def state_hash(self) -> str:
        """Deterministic SHA-256 hash of all account snapshots, liquidations, and insurance shortfall."""
        q_dec = self.config.precision.quote_decimals
        payload = {
            "accounts": {
                acct_id: self.snapshot_account(acct_id).to_dict(q_dec)
                for acct_id in sorted(self.accounts.keys())
            },
            "liquidations": [liq.to_dict(q_dec) for liq in self.liquidations],
            "insurance_fund_shortfall": dec_to_str(self.insurance_fund_shortfall, q_dec),
        }
        return stable_hash(payload)

    def ledger_hash(self) -> str:
        """Deterministic SHA-256 hash of the complete append-only ledger."""
        q_dec = self.config.precision.quote_decimals
        return stable_hash([e.to_dict(q_dec) for e in self.ledger])

    def build_result(self, input_hash: Optional[str] = None) -> SimulationResult:
        """Build the canonical versioned output contract for the current engine state."""
        q_dec = self.config.precision.quote_decimals
        resolved_input_hash = input_hash or stable_hash(
            {
                "contracts": [self.contracts[s].to_dict() for s in sorted(self.contracts.keys())],
                "events": self.event_log,
            }
        )
        cfg_hash = self.config.config_hash()
        s_hash = self.state_hash()
        l_hash = self.ledger_hash()
        run_id = stable_id("run", {"config_hash": cfg_hash, "input_hash": resolved_input_hash})
        recon = self.reconcile()

        return SimulationResult(
            run_id=run_id,
            engine_version=__version__,
            schema_version=SCHEMA_VERSION,
            config_hash=cfg_hash,
            input_hash=resolved_input_hash,
            state_hash=s_hash,
            ledger_hash=l_hash,
            counters=self.counters.to_dict(),
            accounts={
                acct_id: self.snapshot_account(acct_id).to_dict(q_dec)
                for acct_id in sorted(self.accounts.keys())
            },
            liquidations=[liq.to_dict(q_dec) for liq in self.liquidations],
            reconciliation=recon.to_dict(q_dec),
            insurance_fund_shortfall=dec_to_str(self.insurance_fund_shortfall, q_dec),
            ledger_entry_count=len(self.ledger),
            runtime_env={
                "python_version": sys.version.split()[0],
                "platform": platform.platform(),
                "machine": platform.machine(),
            },
        )
