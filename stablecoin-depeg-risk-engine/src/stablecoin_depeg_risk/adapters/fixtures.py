"""Offline fixture and mock venue/protocol provider adapter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from ..models import (
    ContractValidationError,
    RawPoolDepthObservation,
    RawPriceObservation,
    RawReserveAttestation,
    RedemptionProfile,
    RedemptionStressRequest,
)


def load_json_fixture(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise ContractValidationError(
            "ERR_MISSING_FIELD", "fixture_path", f"Fixture file not found: '{path}'."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ContractValidationError(
            "ERR_INVALID_TYPE", "fixture_path", f"Invalid JSON in '{path}': {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise ContractValidationError(
            "ERR_INVALID_TYPE", "fixture_path", f"Fixture root must be a JSON object: '{path}'."
        )
    return data


def parse_observation_bundle(
    payload: Dict[str, Any],
) -> Tuple[
    List[RawPriceObservation],
    List[RawPoolDepthObservation],
    List[RawReserveAttestation],
]:
    prices = [RawPriceObservation.from_dict(item) for item in payload.get("prices", [])]
    pools = [RawPoolDepthObservation.from_dict(item) for item in payload.get("pools", [])]
    atts = [RawReserveAttestation.from_dict(item) for item in payload.get("attestations", [])]
    return prices, pools, atts


def parse_stress_fixture(
    payload: Dict[str, Any],
) -> Tuple[
    Dict[str, RedemptionProfile],
    Dict[str, Dict[str, float]],
    List[RedemptionStressRequest],
]:
    profiles = {
        sym.upper(): RedemptionProfile.from_dict(raw)
        for sym, raw in payload.get("redemption_profiles", {}).items()
    }
    contagion_matrix = {
        src.upper(): {dst.upper(): float(w) for dst, w in targets.items()}
        for src, targets in payload.get("contagion_matrix", {}).items()
    }
    requests = [RedemptionStressRequest.from_dict(s) for s in payload.get("scenarios", [])]
    return profiles, contagion_matrix, requests
