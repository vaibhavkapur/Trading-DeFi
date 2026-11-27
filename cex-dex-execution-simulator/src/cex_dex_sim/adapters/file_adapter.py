"""Offline file adapter for loading configs, validating scenario fixtures, and writing reports."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

from cex_dex_sim import __schema_version__
from cex_dex_sim.domain.models import SimulationConfig, VenueConfig, VenueType
from cex_dex_sim.domain.units import TokenRegistry, TokenSpec
from cex_dex_sim.engine.simulator import ExecutionSimulator, SimulationResult
from cex_dex_sim.errors import ConfigError, SchemaValidationError, UnsupportedInputError

SUPPORTED_SCHEMA_VERSIONS = ("1.0.0",)


@dataclass(frozen=True)
class LoadedScenario:
    """Validated scenario fixture ready to feed into ExecutionSimulator."""

    schema_version: str
    scenario_id: str
    description: str
    tokens: TokenRegistry
    initial_balances: Dict[str, Dict[str, int]]
    events: List[Dict[str, Any]]
    simulation_end_ms: Optional[int]
    input_sha256: str


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_json(path: Path, *, kind: str) -> Dict[str, Any]:
    if not path.exists():
        if kind == "config":
            raise ConfigError(
                f"Configuration file not found: {path}",
                details={"path": str(path)},
            )
        raise SchemaValidationError(
            f"Fixture file not found: {path}",
            details={"path": str(path)},
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        err_cls = ConfigError if kind == "config" else SchemaValidationError
        raise err_cls(
            f"Malformed JSON in {kind} file {path}: {exc}",
            details={"path": str(path), "line": exc.lineno, "col": exc.colno},
        ) from exc
    if not isinstance(data, dict):
        err_cls = ConfigError if kind == "config" else SchemaValidationError
        raise err_cls(f"{kind.capitalize()} root must be a JSON object", details={"path": str(path)})
    return data


def load_config(path: Union[str, Path]) -> Tuple[SimulationConfig, str]:
    """Load and validate a versioned SimulationConfig JSON file. Returns (config, sha256)."""
    cfg_path = Path(path)
    raw = _read_json(cfg_path, kind="config")
    sha = _file_sha256(cfg_path)

    required_keys = (
        "schema_version",
        "config_id",
        "seed",
        "scheduler_backend",
        "quote_max_age_ms",
        "confirmation_blocks_required",
        "block_time_ms",
        "settlement_timeout_ms",
        "venues",
    )
    missing = [k for k in required_keys if k not in raw]
    if missing:
        raise ConfigError(
            f"Missing required config keys: {', '.join(missing)}",
            details={"path": str(cfg_path), "missing_keys": missing},
        )

    schema_ver = str(raw["schema_version"])
    if schema_ver not in SUPPORTED_SCHEMA_VERSIONS:
        raise UnsupportedInputError(
            f"Unsupported config schema_version {schema_ver!r}; supported: {SUPPORTED_SCHEMA_VERSIONS}",
            details={"schema_version": schema_ver},
        )

    raw_venues = raw["venues"]
    if not isinstance(raw_venues, dict) or not raw_venues:
        raise ConfigError("Config 'venues' must be a non-empty mapping", details={"path": str(cfg_path)})

    venues: Dict[str, VenueConfig] = {}
    for vname, vobj in raw_venues.items():
        if not isinstance(vobj, dict) or "venue_type" not in vobj:
            raise ConfigError(f"Venue {vname!r} config must be an object with 'venue_type'")
        try:
            vtype = VenueType(str(vobj["venue_type"]).lower())
        except ValueError as exc:
            raise UnsupportedInputError(
                f"Unsupported venue_type {vobj['venue_type']!r} for venue {vname!r}",
                details={"venue": vname, "venue_type": vobj["venue_type"]},
            ) from exc
        venues[vname] = VenueConfig(
            venue=vname,
            venue_type=vtype,
            taker_fee_bps=int(vobj.get("taker_fee_bps", 0)),
            maker_fee_bps=int(vobj.get("maker_fee_bps", 0)),
            lp_fee_bps=int(vobj.get("lp_fee_bps", 0)),
            chain_id=int(vobj["chain_id"]) if vobj.get("chain_id") is not None else None,
            default_gas_units=int(vobj.get("default_gas_units", 150_000)),
            withdrawal_settlement_ms=int(vobj.get("withdrawal_settlement_ms", 0)),
        )

    quote_max_age_ms = int(raw["quote_max_age_ms"])
    block_time_ms = int(raw["block_time_ms"])
    conf_blocks = int(raw["confirmation_blocks_required"])
    timeout_ms = int(raw["settlement_timeout_ms"])
    if quote_max_age_ms < 0 or block_time_ms <= 0 or conf_blocks < 1 or timeout_ms <= 0:
        raise ConfigError(
            "Invalid timing parameters in configuration",
            details={
                "quote_max_age_ms": quote_max_age_ms,
                "block_time_ms": block_time_ms,
                "confirmation_blocks_required": conf_blocks,
                "settlement_timeout_ms": timeout_ms,
            },
        )

    cfg = SimulationConfig(
        schema_version=schema_ver,
        config_id=str(raw["config_id"]),
        seed=int(raw["seed"]),
        scheduler_backend=str(raw["scheduler_backend"]),
        quote_max_age_ms=quote_max_age_ms,
        confirmation_blocks_required=conf_blocks,
        block_time_ms=block_time_ms,
        settlement_timeout_ms=timeout_ms,
        allow_partial_cex_fills=bool(raw.get("allow_partial_cex_fills", False)),
        enforce_strict_decimals=bool(raw.get("enforce_strict_decimals", True)),
        clock_offsets_ms={str(k): int(v) for k, v in raw.get("clock_offsets_ms", {}).items()},
        venues=venues,
        stochastic=raw.get("stochastic"),
        description=str(raw.get("description", "")),
    )
    return cfg, sha


def load_scenario_fixture(path: Union[str, Path]) -> LoadedScenario:
    """Load and validate a canonical scenario JSON fixture."""
    fx_path = Path(path)
    raw = _read_json(fx_path, kind="fixture")
    sha = _file_sha256(fx_path)

    required_keys = ("schema_version", "scenario_id", "tokens", "initial_balances", "events")
    missing = [k for k in required_keys if k not in raw]
    if missing:
        raise SchemaValidationError(
            f"Fixture {fx_path.name} missing required keys: {', '.join(missing)}",
            details={"path": str(fx_path), "missing_keys": missing},
        )

    schema_ver = str(raw["schema_version"])
    if schema_ver not in SUPPORTED_SCHEMA_VERSIONS:
        raise UnsupportedInputError(
            f"Unsupported fixture schema_version {schema_ver!r}; supported: {SUPPORTED_SCHEMA_VERSIONS}",
            details={"schema_version": schema_ver},
        )

    raw_tokens = raw["tokens"]
    if not isinstance(raw_tokens, dict) or not raw_tokens:
        raise SchemaValidationError("Fixture 'tokens' must be a non-empty object")
    token_map: Dict[str, TokenSpec] = {}
    for sym, tspec in raw_tokens.items():
        if not isinstance(tspec, dict) or "decimals" not in tspec:
            raise SchemaValidationError(f"Token spec for {sym!r} must include 'decimals'")
        token_map[sym] = TokenSpec(
            symbol=str(sym),
            decimals=tspec["decimals"],
            chain_id=tspec.get("chain_id"),
            address=tspec.get("address"),
        )
    registry = TokenRegistry(token_map)

    raw_balances = raw["initial_balances"]
    if not isinstance(raw_balances, dict):
        raise SchemaValidationError("Fixture 'initial_balances' must be a mapping of venue -> asset -> atomic_int")

    raw_events = raw["events"]
    if not isinstance(raw_events, list):
        raise SchemaValidationError("Fixture 'events' must be a list")

    sim_end = raw.get("simulation_end_ms")
    if sim_end is not None and (isinstance(sim_end, bool) or not isinstance(sim_end, int) or sim_end < 0):
        raise SchemaValidationError(f"Invalid simulation_end_ms: {sim_end!r}")

    return LoadedScenario(
        schema_version=schema_ver,
        scenario_id=str(raw["scenario_id"]),
        description=str(raw.get("description", "")),
        tokens=registry,
        initial_balances=raw_balances,
        events=raw_events,
        simulation_end_ms=sim_end,
        input_sha256=sha,
    )


def run_fixture_file(
    fixture_path: Union[str, Path],
    config_path: Union[str, Path],
    *,
    seed_override: Optional[int] = None,
) -> SimulationResult:
    """High-level helper: load config + fixture, run simulation, return SimulationResult."""
    cfg, cfg_sha = load_config(config_path)
    if seed_override is not None:
        cfg = SimulationConfig(
            schema_version=cfg.schema_version,
            config_id=cfg.config_id,
            seed=seed_override,
            scheduler_backend=cfg.scheduler_backend,
            quote_max_age_ms=cfg.quote_max_age_ms,
            confirmation_blocks_required=cfg.confirmation_blocks_required,
            block_time_ms=cfg.block_time_ms,
            settlement_timeout_ms=cfg.settlement_timeout_ms,
            allow_partial_cex_fills=cfg.allow_partial_cex_fills,
            enforce_strict_decimals=cfg.enforce_strict_decimals,
            clock_offsets_ms=cfg.clock_offsets_ms,
            venues=cfg.venues,
            stochastic=cfg.stochastic,
            description=cfg.description,
        )
    scenario = load_scenario_fixture(fixture_path)
    sim = ExecutionSimulator(cfg, scenario.tokens, config_sha256=cfg_sha)
    return sim.run_scenario(
        scenario_id=scenario.scenario_id,
        initial_balances=scenario.initial_balances,
        raw_events=scenario.events,
        simulation_end_ms=scenario.simulation_end_ms,
        input_sha256=scenario.input_sha256,
    )


def write_json_report(payload: Mapping[str, Any], output_path: Union[str, Path]) -> Path:
    """Write deterministic formatted JSON report creating parent directories as needed."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return dest
