"""Reusable Protocol boundaries separating venue/protocol I/O from core simulation math.

Sibling projects in `Trading-DeFi` (e.g., `dex-aggregation-engine`, `on-chain-market-data-platform`)
can implement these lightweight structural interfaces without coupling to file formats or live RPCs.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Protocol, runtime_checkable

from cex_dex_sim.domain.models import CexOrderBookSnapshot, DexPoolState, GasSnapshot
from cex_dex_sim.engine.simulator import SimulationResult


@runtime_checkable
class CexFeedAdapter(Protocol):
    """Supplies normalized CEX order book snapshots from an offline replay or mock stream."""

    def venue_name(self) -> str: ...

    def iter_snapshots(self) -> Iterable[CexOrderBookSnapshot]: ...


@runtime_checkable
class DexPoolAdapter(Protocol):
    """Supplies normalized DEX constant-product pool states from offline snapshots."""

    def venue_name(self) -> str: ...

    def iter_pool_states(self) -> Iterable[DexPoolState]: ...


@runtime_checkable
class GasOracleAdapter(Protocol):
    """Supplies normalized gas price and native-to-quote snapshots."""

    def chain_id(self) -> int: ...

    def iter_gas_snapshots(self) -> Iterable[GasSnapshot]: ...


@runtime_checkable
class ReportExporter(Protocol):
    """Persists or transforms SimulationResult objects into machine-readable reports."""

    def export(self, result: SimulationResult, destination: str) -> Mapping[str, Any]: ...
