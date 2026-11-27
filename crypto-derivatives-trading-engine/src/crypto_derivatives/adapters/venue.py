"""Offline mock venue and fixture adapters with exact integer token-unit boundaries."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Sequence, Union

from .. import SCHEMA_VERSION
from ..domain.engine import DomainEvent
from ..domain.errors import SchemaValidationError, UnsupportedFeatureError
from ..domain.models import (
    CollateralTransfer,
    ContractSpec,
    FinalityState,
    FundingRateEvent,
    PriceTick,
    Side,
    TradeFill,
    TransferDirection,
)
from ..domain.precision import TokenAmount, parse_decimal, stable_hash

SUPPORTED_FIXTURE_SCHEMAS = {SCHEMA_VERSION}


@dataclass(frozen=True)
class ScenarioBundle:
    """Canonical decoded scenario payload ready for pure domain engine ingestion."""

    scenario_id: str
    schema_version: str
    description: str
    contracts: List[ContractSpec]
    events: List[DomainEvent]
    expected: Dict[str, Any]
    input_hash: str


def parse_domain_event(raw: Dict[str, Any]) -> DomainEvent:
    """Decode a raw JSON event payload into a validated canonical DomainEvent."""
    if not isinstance(raw, dict):
        raise SchemaValidationError("Event payload must be a JSON object", code="ERR_INVALID_EVENT")

    event_type = raw.get("event_type")
    try:
        if event_type == "collateral_transfer":
            direction_str = str(raw["direction"]).upper()
            finality_str = str(raw.get("finality", "FINALIZED")).upper()
            try:
                direction = TransferDirection(direction_str)
            except ValueError as exc:
                raise SchemaValidationError(
                    f"Unsupported transfer direction '{direction_str}'",
                    code="ERR_INVALID_DIRECTION",
                ) from exc
            try:
                finality = FinalityState(finality_str)
            except ValueError as exc:
                raise SchemaValidationError(
                    f"Unsupported finality state '{finality_str}'",
                    code="ERR_INVALID_FINALITY",
                ) from exc

            token_amount = TokenAmount(
                asset=str(raw["asset"]),
                raw_units=raw["raw_units"],
                decimals=raw["decimals"],
            )
            return CollateralTransfer(
                event_id=str(raw["event_id"]),
                timestamp_ms=raw["timestamp_ms"],
                account_id=str(raw["account_id"]),
                direction=direction,
                token_amount=token_amount,
                finality=finality,
                chain_id=str(raw.get("chain_id", "sim-chain-1")),
                block_number=int(raw.get("block_number", 0)),
                tx_hash=str(raw.get("tx_hash", "")),
            )

        if event_type == "price_tick":
            return PriceTick(
                event_id=str(raw["event_id"]),
                timestamp_ms=raw["timestamp_ms"],
                symbol=str(raw["symbol"]),
                mark_price=parse_decimal(raw["mark_price"], "mark_price"),
                index_price=parse_decimal(raw["index_price"], "index_price"),
            )

        if event_type == "trade_fill":
            side_str = str(raw["side"]).upper()
            try:
                side = Side(side_str)
            except ValueError as exc:
                raise SchemaValidationError(
                    f"Unsupported trade side '{side_str}'",
                    code="ERR_INVALID_SIDE",
                ) from exc
            return TradeFill(
                event_id=str(raw["event_id"]),
                timestamp_ms=raw["timestamp_ms"],
                account_id=str(raw["account_id"]),
                symbol=str(raw["symbol"]),
                side=side,
                quantity=parse_decimal(raw["quantity"], "quantity"),
                price=parse_decimal(raw["price"], "price"),
                is_maker=bool(raw.get("is_maker", False)),
            )

        if event_type == "funding_rate":
            mark = parse_decimal(raw["mark_price"], "mark_price") if raw.get("mark_price") is not None else None
            index = parse_decimal(raw["index_price"], "index_price") if raw.get("index_price") is not None else None
            return FundingRateEvent(
                event_id=str(raw["event_id"]),
                timestamp_ms=raw["timestamp_ms"],
                symbol=str(raw["symbol"]),
                funding_rate=parse_decimal(raw["funding_rate"], "funding_rate"),
                mark_price=mark,
                index_price=index,
            )

        raise SchemaValidationError(
            f"Unsupported event_type '{event_type}'",
            code="ERR_UNSUPPORTED_EVENT_TYPE",
            context={"event_type": event_type},
        )
    except KeyError as exc:
        raise SchemaValidationError(
            f"Missing required field '{exc.args[0]}' in event_type '{event_type}'",
            code="ERR_MISSING_FIELD",
            context={"event_type": event_type, "field": exc.args[0]},
        ) from exc


class VenueAdapter(ABC):
    """Abstract boundary between external/mock venue feeds and pure domain engine."""

    @abstractmethod
    def load_contracts(self) -> List[ContractSpec]:
        raise NotImplementedError

    @abstractmethod
    def load_events(self) -> List[DomainEvent]:
        raise NotImplementedError

    def submit_live_order(self, *args: Any, **kwargs: Any) -> None:
        """Explicit guardrail: live order routing is permanently disabled in this prototype."""
        raise UnsupportedFeatureError(
            "Live trading and funded wallet execution are explicitly out of scope and disabled",
            code="ERR_LIVE_TRADING_DISABLED",
        )


class MockVenueAdapter(VenueAdapter):
    """In-memory offline mock venue adapter for programmatic simulations and tests."""

    def __init__(
        self,
        contracts: Sequence[ContractSpec],
        events: Sequence[DomainEvent],
        *,
        venue_name: str = "mock-offline-perp-venue",
    ) -> None:
        self.venue_name = venue_name
        self._contracts = list(contracts)
        self._events = list(events)

    def load_contracts(self) -> List[ContractSpec]:
        return list(self._contracts)

    def load_events(self) -> List[DomainEvent]:
        return list(self._events)


class FixtureScenarioAdapter(VenueAdapter):
    """Loads versioned JSON scenario fixtures and validates schema/unit boundaries."""

    def __init__(self, fixture_path: Union[str, Path]) -> None:
        self.fixture_path = Path(fixture_path)
        self.bundle = self._load_bundle()

    def _load_bundle(self) -> ScenarioBundle:
        if not self.fixture_path.exists():
            raise SchemaValidationError(
                f"Fixture file not found: {self.fixture_path}",
                code="ERR_FIXTURE_NOT_FOUND",
                context={"path": str(self.fixture_path)},
            )
        try:
            raw = json.loads(self.fixture_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SchemaValidationError(
                f"Invalid JSON in fixture {self.fixture_path}: {exc}",
                code="ERR_FIXTURE_INVALID_JSON",
                context={"path": str(self.fixture_path)},
            ) from exc

        if not isinstance(raw, dict):
            raise SchemaValidationError("Fixture root must be a JSON object", code="ERR_INVALID_FIXTURE")

        schema_version = str(raw.get("schema_version", ""))
        if schema_version not in SUPPORTED_FIXTURE_SCHEMAS:
            raise SchemaValidationError(
                f"Unsupported fixture schema_version '{schema_version}'; expected {sorted(SUPPORTED_FIXTURE_SCHEMAS)}",
                code="ERR_UNSUPPORTED_SCHEMA",
            )

        contracts_raw = raw.get("contracts")
        events_raw = raw.get("events")
        if not isinstance(contracts_raw, list) or not isinstance(events_raw, list):
            raise SchemaValidationError(
                "Fixture must contain list fields 'contracts' and 'events'",
                code="ERR_INVALID_FIXTURE",
            )

        contracts = [ContractSpec.from_dict(c) for c in contracts_raw]
        events = [parse_domain_event(e) for e in events_raw]
        input_hash = stable_hash(
            {
                "contracts": [c.to_dict() for c in contracts],
                "events": [e.to_dict() for e in events],
            }
        )

        return ScenarioBundle(
            scenario_id=str(raw.get("scenario_id", self.fixture_path.stem)),
            schema_version=schema_version,
            description=str(raw.get("description", "")),
            contracts=contracts,
            events=events,
            expected=dict(raw.get("expected", {})),
            input_hash=input_hash,
        )

    def load_contracts(self) -> List[ContractSpec]:
        return list(self.bundle.contracts)

    def load_events(self) -> List[DomainEvent]:
        return list(self.bundle.events)
