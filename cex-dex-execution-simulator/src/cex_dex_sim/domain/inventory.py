"""Venue and asset inventory accounting with strict non-negative available invariants.

Tracks four explicit buckets per (venue, asset_symbol):
- available: immediately usable balance (MUST ALWAYS BE >= 0)
- reserved: locked for in-flight orders/mempool transactions
- pending_in: expected inbound settlement awaiting confirmation/finality
- pending_out: committed outbound funds awaiting confirmation/finality
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Mapping, Tuple

from cex_dex_sim.errors import InsufficientInventoryError, SchemaValidationError


@dataclass
class InventoryBucket:
    """Exact integer balances for one (venue, asset_symbol) pair."""

    available: int = 0
    reserved: int = 0
    pending_in: int = 0
    pending_out: int = 0

    @property
    def total_settled(self) -> int:
        return self.available + self.reserved

    @property
    def projected_total(self) -> int:
        return self.available + self.reserved + self.pending_in

    def to_dict(self) -> Dict[str, int]:
        return {
            "available": self.available,
            "reserved": self.reserved,
            "pending_in": self.pending_in,
            "pending_out": self.pending_out,
            "total_settled": self.total_settled,
            "projected_total": self.projected_total,
        }


@dataclass(frozen=True)
class InventoryExposurePoint:
    """Time-stamped snapshot of aggregate net asset position vs initial baseline."""

    timestamp_ms: int
    asset_symbol: str
    net_delta_atomic: int  # current (available + reserved + pending_in) - initial
    unhedged_abs_atomic: int
    pending_in_atomic: int
    pending_out_atomic: int
    reason: str


class InventoryLedger:
    """Deterministic multi-venue inventory ledger enforcing available >= 0 at every step."""

    def __init__(self, initial_balances: Mapping[str, Mapping[str, int]]) -> None:
        self._buckets: Dict[Tuple[str, str], InventoryBucket] = {}
        self._initial_totals: Dict[str, int] = {}
        self._exposure_history: List[InventoryExposurePoint] = []

        for venue, assets in initial_balances.items():
            if not isinstance(assets, Mapping):
                raise SchemaValidationError(f"Initial balances for venue {venue!r} must be a mapping")
            for asset, amount in assets.items():
                if isinstance(amount, bool) or not isinstance(amount, int):
                    raise SchemaValidationError(
                        f"Initial balance for ({venue}, {asset}) must be an integer, got {amount!r}"
                    )
                if amount < 0:
                    raise InsufficientInventoryError(
                        f"Negative initial available inventory not allowed for ({venue}, {asset}): {amount}",
                        details={"venue": venue, "asset": asset, "amount": amount},
                    )
                self._buckets[(venue, asset)] = InventoryBucket(available=amount)
                self._initial_totals[asset] = self._initial_totals.get(asset, 0) + amount

        self.assert_invariants()

    def bucket(self, venue: str, asset: str) -> InventoryBucket:
        key = (venue, asset)
        if key not in self._buckets:
            self._buckets[key] = InventoryBucket()
        return self._buckets[key]

    def available(self, venue: str, asset: str) -> int:
        return self.bucket(venue, asset).available

    def reserve(self, venue: str, asset: str, amount: int) -> None:
        """Lock `amount` from available -> reserved. Rejects if available < amount."""
        if amount < 0:
            raise ValueError(f"Reserve amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        if b.available < amount:
            raise InsufficientInventoryError(
                f"Insufficient available {asset} on {venue}: need {amount}, available {b.available}",
                details={
                    "venue": venue,
                    "asset": asset,
                    "requested_atomic": amount,
                    "available_atomic": b.available,
                },
            )
        b.available -= amount
        b.reserved += amount
        self.assert_invariants()

    def release_reservation(self, venue: str, asset: str, amount: int) -> None:
        """Return previously reserved funds to available (e.g., on reject or drop)."""
        if amount < 0:
            raise ValueError(f"Release amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        if b.reserved < amount:
            raise InsufficientInventoryError(
                f"Cannot release {amount} reserved {asset} on {venue}: only {b.reserved} reserved",
                details={"venue": venue, "asset": asset, "requested": amount, "reserved": b.reserved},
            )
        b.reserved -= amount
        b.available += amount
        self.assert_invariants()

    def debit_available(self, venue: str, asset: str, amount: int) -> None:
        """Directly debit available balance, rejecting before any negative balance."""
        if amount < 0:
            raise ValueError(f"Debit amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        if b.available < amount:
            raise InsufficientInventoryError(
                f"Insufficient available {asset} on {venue} for debit: need {amount}, available {b.available}",
                details={
                    "venue": venue,
                    "asset": asset,
                    "requested_atomic": amount,
                    "available_atomic": b.available,
                },
            )
        b.available -= amount
        self.assert_invariants()

    def credit_available(self, venue: str, asset: str, amount: int) -> None:
        if amount < 0:
            raise ValueError(f"Credit amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        b.available += amount
        self.assert_invariants()

    def commit_reserved_immediate(self, venue: str, asset: str, amount: int) -> None:
        """Consume reserved funds immediately (off-chain CEX match)."""
        if amount < 0:
            raise ValueError(f"Commit amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        if b.reserved < amount:
            raise InsufficientInventoryError(
                f"Reserved balance too low to commit {amount} {asset} on {venue}: reserved={b.reserved}"
            )
        b.reserved -= amount
        self.assert_invariants()

    def move_reserved_to_pending_out(self, venue: str, asset: str, amount: int) -> None:
        """Transition reserved funds to pending_out when an on-chain tx is included unconfirmed."""
        if amount < 0:
            raise ValueError(f"Amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        if b.reserved < amount:
            raise InsufficientInventoryError(
                f"Reserved balance too low for pending_out {amount} {asset} on {venue}: reserved={b.reserved}"
            )
        b.reserved -= amount
        b.pending_out += amount
        self.assert_invariants()

    def record_pending_in(self, venue: str, asset: str, amount: int) -> None:
        if amount < 0:
            raise ValueError(f"Pending-in amount must be non-negative, got {amount}")
        if amount == 0:
            return
        self.bucket(venue, asset).pending_in += amount
        self.assert_invariants()

    def finalize_pending_out(self, venue: str, asset: str, amount: int) -> None:
        if amount < 0:
            raise ValueError(f"Amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        if b.pending_out < amount:
            raise InsufficientInventoryError(
                f"Pending-out too low to finalize {amount} {asset} on {venue}: pending_out={b.pending_out}"
            )
        b.pending_out -= amount
        self.assert_invariants()

    def finalize_pending_in(self, venue: str, asset: str, amount: int) -> None:
        if amount < 0:
            raise ValueError(f"Amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        if b.pending_in < amount:
            raise InsufficientInventoryError(
                f"Pending-in too low to finalize {amount} {asset} on {venue}: pending_in={b.pending_in}"
            )
        b.pending_in -= amount
        b.available += amount
        self.assert_invariants()

    def rollback_pending_out(self, venue: str, asset: str, amount: int, *, return_to_reserved: bool) -> None:
        """Undo pending_out after a chain reorg (return to reserved for retry, or available if aborted)."""
        if amount < 0:
            raise ValueError(f"Amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        if b.pending_out < amount:
            raise InsufficientInventoryError(
                f"Pending-out too low to rollback {amount} {asset} on {venue}: pending_out={b.pending_out}"
            )
        b.pending_out -= amount
        if return_to_reserved:
            b.reserved += amount
        else:
            b.available += amount
        self.assert_invariants()

    def rollback_pending_in(self, venue: str, asset: str, amount: int) -> None:
        """Undo expected inbound settlement after a chain reorg."""
        if amount < 0:
            raise ValueError(f"Amount must be non-negative, got {amount}")
        if amount == 0:
            return
        b = self.bucket(venue, asset)
        if b.pending_in < amount:
            raise InsufficientInventoryError(
                f"Pending-in too low to rollback {amount} {asset} on {venue}: pending_in={b.pending_in}"
            )
        b.pending_in -= amount
        self.assert_invariants()

    def total_asset_settled(self, asset: str) -> int:
        return sum(b.total_settled for (_, a), b in self._buckets.items() if a == asset)

    def total_asset_pending_in(self, asset: str) -> int:
        return sum(b.pending_in for (_, a), b in self._buckets.items() if a == asset)

    def total_asset_pending_out(self, asset: str) -> int:
        return sum(b.pending_out for (_, a), b in self._buckets.items() if a == asset)

    def record_exposure(self, timestamp_ms: int, asset: str, reason: str) -> InventoryExposurePoint:
        """Record current aggregate settled inventory delta vs initial baseline."""
        initial = self._initial_totals.get(asset, 0)
        settled_now = self.total_asset_settled(asset)
        pending_in = self.total_asset_pending_in(asset)
        pending_out = self.total_asset_pending_out(asset)
        # During pending settlement, settled balance reflects actual unhedged exposure until finality.
        net_delta = settled_now - initial
        point = InventoryExposurePoint(
            timestamp_ms=timestamp_ms,
            asset_symbol=asset,
            net_delta_atomic=net_delta,
            unhedged_abs_atomic=abs(net_delta),
            pending_in_atomic=pending_in,
            pending_out_atomic=pending_out,
            reason=reason,
        )
        self._exposure_history.append(point)
        return point

    @property
    def exposure_history(self) -> List[InventoryExposurePoint]:
        return list(self._exposure_history)

    def assert_invariants(self) -> None:
        """Hard assertion: no venue/asset bucket may ever hold negative balances."""
        for (venue, asset), b in self._buckets.items():
            if b.available < 0 or b.reserved < 0 or b.pending_in < 0 or b.pending_out < 0:
                raise InsufficientInventoryError(
                    f"Inventory invariant violation for ({venue}, {asset}): {b.to_dict()}",
                    details={"venue": venue, "asset": asset, "bucket": b.to_dict()},
                )

    def snapshot(self) -> Dict[str, Dict[str, Dict[str, int]]]:
        """Deterministic nested dictionary snapshot sorted by venue and asset."""
        out: Dict[str, Dict[str, Dict[str, int]]] = {}
        for venue, asset in sorted(self._buckets.keys()):
            out.setdefault(venue, {})[asset] = self._buckets[(venue, asset)].to_dict()
        return out
