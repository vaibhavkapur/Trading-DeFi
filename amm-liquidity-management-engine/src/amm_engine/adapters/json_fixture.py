"""Deterministic JSON fixture adapter for offline scenario replay."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..errors import AMMConfigError, AMMValidationError
from ..math_clmm import price_to_sqrt_price_x96
from ..models import (
    ChainFinality,
    PolicyConfig,
    PolicyType,
    PoolConfig,
    RebalanceCostModel,
    SwapEvent,
    TickRange,
    TokenSpec,
)
from .base import MarketDataAdapter, ScenarioBundle


def _parse_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool):
        raise AMMValidationError(f"{field_name} cannot be a boolean", code="INVALID_INT_FIELD")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError as exc:
            raise AMMValidationError(
                f"{field_name} must be an integer or integer string, got {value!r}",
                code="INVALID_INT_FIELD",
            ) from exc
    raise AMMValidationError(
        f"{field_name} must be an integer or integer string, got {type(value).__name__}",
        code="INVALID_INT_FIELD",
    )


def _parse_decimal(value: Any, field_name: str) -> Decimal:
    if isinstance(value, bool):
        raise AMMValidationError(f"{field_name} cannot be a boolean", code="INVALID_DECIMAL_FIELD")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise AMMValidationError(
            f"{field_name} must be a valid decimal, got {value!r}",
            code="INVALID_DECIMAL_FIELD",
        ) from exc


def parse_pool_config(raw: Dict[str, Any]) -> PoolConfig:
    try:
        t0_raw = raw["token0"]
        t1_raw = raw["token1"]
    except KeyError as exc:
        raise AMMValidationError(f"Missing required pool field: {exc}", code="MISSING_FIELD") from exc

    token0 = TokenSpec(
        symbol=str(t0_raw["symbol"]),
        decimals=_parse_int(t0_raw["decimals"], "token0.decimals"),
        address=str(t0_raw.get("address", "0x0000000000000000000000000000000000000000")),
    )
    token1 = TokenSpec(
        symbol=str(t1_raw["symbol"]),
        decimals=_parse_int(t1_raw["decimals"], "token1.decimals"),
        address=str(t1_raw.get("address", "0x0000000000000000000000000000000000000001")),
    )

    if "initial_sqrt_price_x96" in raw:
        initial_sqrt = _parse_int(raw["initial_sqrt_price_x96"], "initial_sqrt_price_x96")
    elif "initial_price" in raw:
        initial_sqrt = price_to_sqrt_price_x96(
            _parse_decimal(raw["initial_price"], "initial_price"),
            token0.decimals,
            token1.decimals,
        )
    else:
        raise AMMValidationError(
            "Pool config requires either 'initial_sqrt_price_x96' or 'initial_price'",
            code="MISSING_INITIAL_PRICE",
        )

    return PoolConfig(
        pool_id=str(raw.get("pool_id", "")),
        chain_id=_parse_int(raw.get("chain_id", 1), "chain_id"),
        venue=str(raw.get("venue", "uniswap_v3_sim")),
        token0=token0,
        token1=token1,
        fee_pips=_parse_int(raw["fee_pips"], "fee_pips"),
        tick_spacing=_parse_int(raw["tick_spacing"], "tick_spacing"),
        initial_sqrt_price_x96=initial_sqrt,
        background_liquidity=_parse_int(raw.get("background_liquidity", 0), "background_liquidity"),
        require_finalized=bool(raw.get("require_finalized", True)),
    )


def parse_cost_model(raw: Optional[Dict[str, Any]]) -> RebalanceCostModel:
    if not raw:
        return RebalanceCostModel()
    return RebalanceCostModel(
        gas_units_burn_mint=_parse_int(raw.get("gas_units_burn_mint", 280_000), "gas_units_burn_mint"),
        gas_units_swap=_parse_int(raw.get("gas_units_swap", 120_000), "gas_units_swap"),
        gas_price_gwei=_parse_decimal(raw.get("gas_price_gwei", "25"), "gas_price_gwei"),
        native_token_price_in_token1=_parse_decimal(
            raw.get("native_token_price_in_token1", "2000"),
            "native_token_price_in_token1",
        ),
        rebalance_swap_fee_pips=_parse_int(
            raw.get("rebalance_swap_fee_pips", 500),
            "rebalance_swap_fee_pips",
        ),
        rebalance_slippage_bps=_parse_decimal(
            raw.get("rebalance_slippage_bps", "2"),
            "rebalance_slippage_bps",
        ),
    )


def parse_policy_config(raw: Dict[str, Any]) -> PolicyConfig:
    try:
        policy_type = PolicyType(str(raw["policy_type"]))
    except (KeyError, ValueError) as exc:
        raise AMMValidationError(
            f"Unsupported or missing policy_type: {raw.get('policy_type')!r}",
            code="UNSUPPORTED_POLICY_TYPE",
        ) from exc

    interval = raw.get("rebalance_interval_steps")
    threshold = raw.get("threshold_ratio")
    return PolicyConfig(
        name=str(raw["name"]),
        policy_type=policy_type,
        half_width_ticks=_parse_int(raw["half_width_ticks"], "half_width_ticks"),
        rebalance_interval_steps=_parse_int(interval, "rebalance_interval_steps") if interval is not None else None,
        threshold_ratio=_parse_decimal(threshold, "threshold_ratio") if threshold is not None else None,
        min_cooldown_steps=_parse_int(raw.get("min_cooldown_steps", 0), "min_cooldown_steps"),
        compound_fees=bool(raw.get("compound_fees", False)),
    )


def parse_swap_events(raw_swaps: List[Dict[str, Any]]) -> Tuple[SwapEvent, ...]:
    events: List[SwapEvent] = []
    for idx, item in enumerate(raw_swaps):
        try:
            finality = ChainFinality(str(item.get("finality", "finalized")))
        except ValueError as exc:
            raise AMMValidationError(
                f"Invalid finality at swap index {idx}: {item.get('finality')!r}",
                code="INVALID_FINALITY",
            ) from exc
        if "zero_for_one" not in item or not isinstance(item["zero_for_one"], bool):
            raise AMMValidationError(
                f"Swap index {idx} requires boolean 'zero_for_one'",
                code="INVALID_SWAP_DIRECTION",
            )
        events.append(
            SwapEvent(
                event_id=str(item.get("event_id", f"swap-{idx:05d}")),
                timestamp_s=_parse_int(item["timestamp_s"], f"swaps[{idx}].timestamp_s"),
                block_number=_parse_int(item["block_number"], f"swaps[{idx}].block_number"),
                zero_for_one=item["zero_for_one"],
                amount_in=_parse_int(item["amount_in"], f"swaps[{idx}].amount_in"),
                sqrt_price_limit_x96=_parse_int(
                    item.get("sqrt_price_limit_x96", 0),
                    f"swaps[{idx}].sqrt_price_limit_x96",
                ),
                finality=finality,
                venue=str(item.get("venue", "uniswap_v3_sim")),
            )
        )
    return tuple(events)


class JsonFixtureAdapter(MarketDataAdapter):
    """Loads versioned JSON fixture files from disk into canonical ScenarioBundles."""

    def load_scenario(self, source: str) -> ScenarioBundle:
        path = Path(source)
        if not path.exists():
            raise AMMConfigError(
                f"Scenario fixture file not found: {path}",
                code="MISSING_FIXTURE_FILE",
                details={"path": str(path)},
            )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise AMMConfigError(
                f"Malformed JSON in fixture {path}: {exc}",
                code="MALFORMED_JSON",
                details={"path": str(path)},
            ) from exc

        return self.parse_dict(data)

    @staticmethod
    def parse_dict(data: Dict[str, Any]) -> ScenarioBundle:
        if "pool" not in data or "initial_position" not in data or "swaps" not in data:
            raise AMMValidationError(
                "Scenario JSON must contain 'pool', 'initial_position', and 'swaps' keys",
                code="INVALID_SCENARIO_SCHEMA",
            )
        pool_config = parse_pool_config(data["pool"])
        pos_raw = data["initial_position"]
        tick_range = TickRange(
            tick_lower=_parse_int(pos_raw["tick_lower"], "initial_position.tick_lower"),
            tick_upper=_parse_int(pos_raw["tick_upper"], "initial_position.tick_upper"),
        )
        initial_liq = (
            _parse_int(pos_raw["liquidity"], "initial_position.liquidity")
            if "liquidity" in pos_raw and pos_raw["liquidity"] is not None
            else None
        )
        initial_a0 = (
            _parse_int(pos_raw["amount0"], "initial_position.amount0")
            if "amount0" in pos_raw and pos_raw["amount0"] is not None
            else None
        )
        initial_a1 = (
            _parse_int(pos_raw["amount1"], "initial_position.amount1")
            if "amount1" in pos_raw and pos_raw["amount1"] is not None
            else None
        )
        if initial_liq is None and (initial_a0 is None or initial_a1 is None):
            raise AMMValidationError(
                "initial_position must specify either 'liquidity' or both 'amount0' and 'amount1'",
                code="MISSING_INITIAL_CAPITAL",
            )

        swaps = parse_swap_events(data["swaps"])
        cost_model = parse_cost_model(data.get("cost_model"))
        return ScenarioBundle(
            scenario_id=str(data.get("scenario_id", "unnamed-scenario")),
            description=str(data.get("description", "")),
            pool_config=pool_config,
            initial_range=tick_range,
            initial_liquidity=initial_liq,
            initial_amount0=initial_a0,
            initial_amount1=initial_a1,
            swaps=swaps,
            cost_model=cost_model,
            metadata=dict(data.get("metadata", {})),
        )
