"""Protocol/venue adapters kept strictly separate from core math and state accounting.

All adapters normalize raw venue payloads or versioned JSON fixtures into canonical
domain models with exact integer token units and explicit chain finality metadata.
"""

from __future__ import annotations

import json
import random
from abc import ABC, abstractmethod
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from yield_pm.errors import ConfigurationError, UnsupportedInputError, ValidationError
from yield_pm.models import (
    BPS_DENOMINATOR,
    SCHEMA_VERSION,
    USD_PRICE_SCALE,
    AllocationConstraints,
    AssetSpec,
    ChainContext,
    FinalityState,
    LendingMarketSnapshot,
    OracleQuote,
    PortfolioBalance,
    PortfolioPosition,
    ProtocolRiskProfile,
    RiskScenario,
    RunConfig,
    WithdrawalRestrictions,
)
from yield_pm.validation import validate_run_config, validate_schema_version

RAY = Decimal(10) ** 27
WAD = Decimal(10) ** 18
SECONDS_PER_YEAR = Decimal(365 * 24 * 3600)


def estimate_gas_quote_units(
    *,
    gas_units: int,
    gas_price_gwei: int,
    native_token_price_usd_e8: int,
    quote_asset_price_usd_e8: int,
    quote_asset_decimals: int,
) -> int:
    """Convert EVM gas units to exact integer quote-asset base units (rounded UP conservatively)."""
    if gas_units < 0 or gas_price_gwei < 0 or native_token_price_usd_e8 <= 0 or quote_asset_price_usd_e8 <= 0:
        raise ValidationError(
            "Invalid gas conversion parameters",
            code="ERR_INVALID_GAS_PARAMS",
            field="gas_units",
        )
    if gas_units == 0 or gas_price_gwei == 0:
        return 0
    # eth_cost = gas_units * gas_price_gwei * 1e-9
    # usd_e8 = eth_cost * native_token_price_usd_e8
    # quote_units = usd_e8 / quote_asset_price_usd_e8 * 10**quote_asset_decimals
    numerator = (
        Decimal(gas_units)
        * Decimal(gas_price_gwei)
        * Decimal(native_token_price_usd_e8)
        * (Decimal(10) ** quote_asset_decimals)
    )
    denominator = Decimal(10**9) * Decimal(quote_asset_price_usd_e8)
    return int((numerator / denominator).to_integral_value(rounding=ROUND_CEILING))


def _parse_chain_context(raw: Dict[str, Any]) -> ChainContext:
    finality_raw = raw.get("finality", "pending")
    try:
        finality = FinalityState(finality_raw)
    except ValueError as exc:
        raise UnsupportedInputError(
            f"Unsupported chain finality {finality_raw!r}",
            code="ERR_UNSUPPORTED_FINALITY",
            field="chain.finality",
        ) from exc
    return ChainContext(
        chain_id=int(raw["chain_id"]),
        chain_name=str(raw["chain_name"]),
        block_number=int(raw["block_number"]),
        block_timestamp_utc=str(raw["block_timestamp_utc"]),
        finality=finality,
    )


def _parse_asset(raw: Dict[str, Any]) -> AssetSpec:
    return AssetSpec(
        symbol=str(raw["symbol"]),
        decimals=int(raw["decimals"]),
        contract_address=str(raw["contract_address"]),
    )


def _parse_oracle(raw: Optional[Dict[str, Any]]) -> Optional[OracleQuote]:
    if raw is None:
        return None
    return OracleQuote(
        asset_symbol=str(raw["asset_symbol"]),
        price_usd_e8=raw["price_usd_e8"],
        timestamp_utc=str(raw["timestamp_utc"]),
        source=str(raw["source"]),
        max_staleness_sec=int(raw.get("max_staleness_sec", 3600)),
        is_available=bool(raw.get("is_available", True)),
    )


def _parse_market(raw: Dict[str, Any]) -> LendingMarketSnapshot:
    w = raw["withdrawal"]
    r = raw["risk"]
    return LendingMarketSnapshot(
        market_id=str(raw["market_id"]),
        protocol_id=str(raw["protocol_id"]),
        venue_type=str(raw["venue_type"]),
        asset=_parse_asset(raw["asset"]),
        chain=_parse_chain_context(raw["chain"]),
        supply_apr_bps=raw["supply_apr_bps"],
        reward_apr_bps=raw.get("reward_apr_bps", 0),
        protocol_fee_bps=raw.get("protocol_fee_bps", 0),
        utilization_bps=raw["utilization_bps"],
        kink_utilization_bps=raw.get("kink_utilization_bps", 8000),
        slope1_bps=raw.get("slope1_bps", 400),
        slope2_bps=raw.get("slope2_bps", 6000),
        total_supply_units=raw["total_supply_units"],
        total_borrow_units=raw["total_borrow_units"],
        reserve_units=raw.get("reserve_units", 0),
        supply_cap_units=raw.get("supply_cap_units"),
        entry_gas_units_quote=raw.get("entry_gas_units_quote", 0),
        exit_gas_units_quote=raw.get("exit_gas_units_quote", 0),
        rebalance_gas_units_quote=raw.get("rebalance_gas_units_quote", 0),
        compound_gas_units_quote=raw.get("compound_gas_units_quote", 0),
        withdrawal=WithdrawalRestrictions(
            paused=bool(w.get("paused", False)),
            available_liquidity_units=w["available_liquidity_units"],
            max_withdrawal_per_tx_units=w.get("max_withdrawal_per_tx_units"),
            max_withdrawal_per_epoch_units=w.get("max_withdrawal_per_epoch_units"),
            epoch_duration_sec=w.get("epoch_duration_sec", 86_400),
            cooldown_sec=w.get("cooldown_sec", 0),
            exit_fee_bps=w.get("exit_fee_bps", 0),
        ),
        risk=ProtocolRiskProfile(
            protocol_id=str(r.get("protocol_id", raw["protocol_id"])),
            risk_tier=r["risk_tier"],
            risk_score_bps=r["risk_score_bps"],
            audit_status=str(r.get("audit_status", "audited")),
            smart_contract_haircut_bps=r.get("smart_contract_haircut_bps", 0),
            depeg_sensitivity_bps=r.get("depeg_sensitivity_bps", 0),
        ),
        oracle=_parse_oracle(raw.get("oracle")),
    )


def _parse_portfolio(raw: Dict[str, Any]) -> PortfolioBalance:
    positions = tuple(
        PortfolioPosition(
            market_id=str(p["market_id"]),
            principal_units=p["principal_units"],
            accrued_yield_units=p.get("accrued_yield_units", 0),
            locked_until_utc=p.get("locked_until_utc"),
        )
        for p in raw.get("positions", [])
    )
    return PortfolioBalance(
        portfolio_id=str(raw["portfolio_id"]),
        base_asset=_parse_asset(raw["base_asset"]),
        idle_units=raw["idle_units"],
        positions=positions,
        as_of_utc=str(raw["as_of_utc"]),
    )


def _parse_constraints(raw: Dict[str, Any]) -> AllocationConstraints:
    return AllocationConstraints(
        max_protocol_weight_bps=raw.get("max_protocol_weight_bps", 4500),
        max_market_weight_bps=raw.get("max_market_weight_bps", 3500),
        min_idle_reserve_bps=raw.get("min_idle_reserve_bps", 1000),
        max_idle_reserve_bps=raw.get("max_idle_reserve_bps", 5000),
        max_pool_share_bps=raw.get("max_pool_share_bps", 1000),
        max_utilization_bps=raw.get("max_utilization_bps", 9000),
        max_risk_tier=raw.get("max_risk_tier", 3),
        min_allocation_units=raw.get("min_allocation_units", 0),
        require_finalized=bool(raw.get("require_finalized", True)),
        allow_paused_markets=bool(raw.get("allow_paused_markets", False)),
        max_oracle_staleness_sec=raw.get("max_oracle_staleness_sec", 3600),
        min_net_apy_bps=raw.get("min_net_apy_bps", 0),
    )


def load_run_config(path: Path) -> RunConfig:
    """Load and validate a JSON configuration file."""
    if not path.exists():
        raise ConfigurationError(
            f"Configuration file not found: {path}",
            code="ERR_MISSING_CONFIG",
            field="config_path",
            details={"path": str(path)},
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigurationError(
            f"Failed to read configuration file {path}: {exc}",
            code="ERR_MALFORMED_CONFIG",
            field="config_path",
        ) from exc

    required = ["schema_version", "config_id", "horizon_days", "compounding_periods_per_year", "constraints"]
    missing = [k for k in required if k not in raw]
    if missing:
        raise ConfigurationError(
            f"Configuration missing required fields: {missing}",
            code="ERR_INCOMPLETE_CONFIG",
            details={"missing_fields": missing},
        )
    cfg = RunConfig(
        schema_version=str(raw["schema_version"]),
        config_id=str(raw["config_id"]),
        description=str(raw.get("description", "")),
        horizon_days=int(raw["horizon_days"]),
        compounding_periods_per_year=int(raw["compounding_periods_per_year"]),
        seed=int(raw.get("seed", 20260401)),
        execution_mode=str(raw.get("execution_mode", "PAPER_ONLY")),
        approver_signoffs_required=int(raw.get("approver_signoffs_required", 2)),
        constraints=_parse_constraints(raw["constraints"]),
    )
    validate_run_config(cfg)
    return cfg


def load_scenarios_fixture(path: Path) -> List[RiskScenario]:
    """Load versioned deterministic risk scenarios from JSON."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    validate_schema_version(raw.get("schema_version"))
    scenarios: List[RiskScenario] = []
    for item in raw.get("scenarios", []):
        scenarios.append(
            RiskScenario(
                scenario_id=str(item["scenario_id"]),
                name=str(item["name"]),
                description=str(item.get("description", "")),
                seed=int(item.get("seed", 20260401)),
                horizon_days=int(item.get("horizon_days", 30)),
                compounding_periods_per_year=int(item.get("compounding_periods_per_year", 365)),
                redemption_demand_bps=int(item.get("redemption_demand_bps", 5000)),
                rate_shocks_bps={str(k): int(v) for k, v in item.get("rate_shocks_bps", {}).items()},
                utilization_shocks_bps={str(k): int(v) for k, v in item.get("utilization_shocks_bps", {}).items()},
                liquidity_haircuts_bps={str(k): int(v) for k, v in item.get("liquidity_haircuts_bps", {}).items()},
                paused_markets=tuple(str(m) for m in item.get("paused_markets", [])),
                missing_oracle_markets=tuple(str(m) for m in item.get("missing_oracle_markets", [])),
                gas_multiplier_bps=int(item.get("gas_multiplier_bps", 10_000)),
                principal_loss_bps={str(k): int(v) for k, v in item.get("principal_loss_bps", {}).items()},
            )
        )
    return scenarios


class MarketSnapshotAdapter(ABC):
    """Boundary interface for producing canonical LendingMarketSnapshot collections."""

    @abstractmethod
    def load_snapshots(self) -> List[LendingMarketSnapshot]:
        """Return normalized lending market snapshots."""


class SyntheticFixtureAdapter(MarketSnapshotAdapter):
    """Loads canonical versioned synthetic fixture snapshots and portfolio balances."""

    def __init__(self, fixture_path: Path) -> None:
        self.fixture_path = fixture_path
        self._raw: Optional[Dict[str, Any]] = None

    def _read(self) -> Dict[str, Any]:
        if self._raw is None:
            if not self.fixture_path.exists():
                raise ValidationError(
                    f"Fixture file not found: {self.fixture_path}",
                    code="ERR_FIXTURE_NOT_FOUND",
                    field="fixture_path",
                )
            data = json.loads(self.fixture_path.read_text(encoding="utf-8"))
            validate_schema_version(data.get("schema_version"))
            self._raw = data
        return self._raw

    def load_snapshots(self) -> List[LendingMarketSnapshot]:
        raw = self._read()
        return [_parse_market(m) for m in raw.get("markets", [])]

    def load_portfolio(self) -> PortfolioBalance:
        raw = self._read()
        return _parse_portfolio(raw["portfolio"])

    def load_embedded_constraints(self) -> Optional[AllocationConstraints]:
        raw = self._read()
        if "constraints" not in raw:
            return None
        return _parse_constraints(raw["constraints"])

    def load_metadata(self) -> Dict[str, Any]:
        raw = self._read()
        return {
            "schema_version": raw.get("schema_version"),
            "fixture_id": raw.get("fixture_id"),
            "provenance": raw.get("provenance"),
            "as_of_utc": raw.get("as_of_utc"),
            "horizon_days": raw.get("horizon_days"),
            "compounding_periods_per_year": raw.get("compounding_periods_per_year"),
            "expected_oracle": raw.get("expected_oracle"),
        }


class AaveV3SyntheticAdapter(MarketSnapshotAdapter):
    """Normalizes raw Aave v3 reserve payloads (ray 1e27 rates, raw integer balances)."""

    def __init__(
        self,
        reserves: Sequence[Dict[str, Any]],
        chain: ChainContext,
        gas_price_gwei: int,
        native_token_price_usd_e8: int,
    ) -> None:
        self.reserves = list(reserves)
        self.chain = chain
        self.gas_price_gwei = gas_price_gwei
        self.native_token_price_usd_e8 = native_token_price_usd_e8

    def load_snapshots(self) -> List[LendingMarketSnapshot]:
        snapshots: List[LendingMarketSnapshot] = []
        for r in self.reserves:
            decimals = int(r["decimals"])
            total_supply = int(r["total_atoken_supply"])
            total_borrow = int(r["total_variable_debt"])
            util_bps = int((Decimal(total_borrow) * Decimal(BPS_DENOMINATOR) / Decimal(total_supply)).to_integral_value(rounding=ROUND_FLOOR)) if total_supply > 0 else 0
            supply_apr_bps = int((Decimal(str(r["liquidity_rate_ray"])) * Decimal(BPS_DENOMINATOR) / RAY).to_integral_value(rounding=ROUND_FLOOR))
            reward_apr_bps = int((Decimal(str(r.get("reward_rate_ray", "0"))) * Decimal(BPS_DENOMINATOR) / RAY).to_integral_value(rounding=ROUND_FLOOR))
            oracle_price = int(r["oracle_price_usd_e8"])
            entry_gas = estimate_gas_quote_units(
                gas_units=int(r.get("entry_gas_units", 180_000)),
                gas_price_gwei=self.gas_price_gwei,
                native_token_price_usd_e8=self.native_token_price_usd_e8,
                quote_asset_price_usd_e8=oracle_price,
                quote_asset_decimals=decimals,
            )
            exit_gas = estimate_gas_quote_units(
                gas_units=int(r.get("exit_gas_units", 210_000)),
                gas_price_gwei=self.gas_price_gwei,
                native_token_price_usd_e8=self.native_token_price_usd_e8,
                quote_asset_price_usd_e8=oracle_price,
                quote_asset_decimals=decimals,
            )
            supply_cap_units = (
                int(r["supply_cap_tokens"]) * (10**decimals) if r.get("supply_cap_tokens") is not None else None
            )
            snapshots.append(
                LendingMarketSnapshot(
                    market_id=str(r["market_id"]),
                    protocol_id="aave-v3",
                    venue_type="lending_pool",
                    asset=AssetSpec(
                        symbol=str(r["symbol"]),
                        decimals=decimals,
                        contract_address=str(r["underlying_asset"]),
                    ),
                    chain=self.chain,
                    supply_apr_bps=supply_apr_bps,
                    reward_apr_bps=reward_apr_bps,
                    protocol_fee_bps=int(r.get("reserve_factor_bps", 1000)),
                    utilization_bps=util_bps,
                    kink_utilization_bps=8500,
                    slope1_bps=450,
                    slope2_bps=6500,
                    total_supply_units=total_supply,
                    total_borrow_units=total_borrow,
                    reserve_units=0,
                    supply_cap_units=supply_cap_units,
                    entry_gas_units_quote=entry_gas,
                    exit_gas_units_quote=exit_gas,
                    rebalance_gas_units_quote=exit_gas,
                    compound_gas_units_quote=0,  # aTokens auto-compound via liquidity index
                    withdrawal=WithdrawalRestrictions(
                        paused=bool(r.get("is_paused", False)),
                        available_liquidity_units=int(r["available_liquidity"]),
                    ),
                    risk=ProtocolRiskProfile(
                        protocol_id="aave-v3",
                        risk_tier=1,
                        risk_score_bps=45,
                        audit_status="multi_audited",
                        smart_contract_haircut_bps=40,
                        depeg_sensitivity_bps=15,
                    ),
                    oracle=OracleQuote(
                        asset_symbol=str(r["symbol"]),
                        price_usd_e8=oracle_price,
                        timestamp_utc=str(r["oracle_timestamp_utc"]),
                        source="aave-oracle-synthetic",
                    ),
                )
            )
        return snapshots


class CompoundV3SyntheticAdapter(MarketSnapshotAdapter):
    """Normalizes raw Compound v3 Comet payloads (per-second WAD 1e18 rates)."""

    def __init__(
        self,
        comets: Sequence[Dict[str, Any]],
        chain: ChainContext,
        gas_price_gwei: int,
        native_token_price_usd_e8: int,
    ) -> None:
        self.comets = list(comets)
        self.chain = chain
        self.gas_price_gwei = gas_price_gwei
        self.native_token_price_usd_e8 = native_token_price_usd_e8

    def load_snapshots(self) -> List[LendingMarketSnapshot]:
        snapshots: List[LendingMarketSnapshot] = []
        for c in self.comets:
            decimals = int(c["base_decimals"])
            total_supply = int(c["total_supply_base"])
            total_borrow = int(c["total_borrow_base"])
            util_bps = int((Decimal(total_borrow) * Decimal(BPS_DENOMINATOR) / Decimal(total_supply)).to_integral_value(rounding=ROUND_FLOOR)) if total_supply > 0 else 0
            rate_per_sec = Decimal(str(c["supply_rate_per_second_wad"])) / WAD
            supply_apr_bps = int((rate_per_sec * SECONDS_PER_YEAR * Decimal(BPS_DENOMINATOR)).to_integral_value(rounding=ROUND_FLOOR))
            oracle_price = int(c["oracle_price_usd_e8"])
            entry_gas = estimate_gas_quote_units(
                gas_units=int(c.get("entry_gas_units", 160_000)),
                gas_price_gwei=self.gas_price_gwei,
                native_token_price_usd_e8=self.native_token_price_usd_e8,
                quote_asset_price_usd_e8=oracle_price,
                quote_asset_decimals=decimals,
            )
            exit_gas = estimate_gas_quote_units(
                gas_units=int(c.get("exit_gas_units", 185_000)),
                gas_price_gwei=self.gas_price_gwei,
                native_token_price_usd_e8=self.native_token_price_usd_e8,
                quote_asset_price_usd_e8=oracle_price,
                quote_asset_decimals=decimals,
            )
            snapshots.append(
                LendingMarketSnapshot(
                    market_id=str(c["market_id"]),
                    protocol_id="compound-v3",
                    venue_type="lending_pool",
                    asset=AssetSpec(
                        symbol=str(c["base_symbol"]),
                        decimals=decimals,
                        contract_address=str(c["base_token"]),
                    ),
                    chain=self.chain,
                    supply_apr_bps=supply_apr_bps,
                    reward_apr_bps=int(c.get("reward_apr_bps", 0)),
                    protocol_fee_bps=int(c.get("protocol_fee_bps", 800)),
                    utilization_bps=util_bps,
                    kink_utilization_bps=8500,
                    slope1_bps=400,
                    slope2_bps=5500,
                    total_supply_units=total_supply,
                    total_borrow_units=total_borrow,
                    reserve_units=0,
                    supply_cap_units=c.get("supply_cap_base"),
                    entry_gas_units_quote=entry_gas,
                    exit_gas_units_quote=exit_gas,
                    rebalance_gas_units_quote=exit_gas,
                    compound_gas_units_quote=0,
                    withdrawal=WithdrawalRestrictions(
                        paused=bool(c.get("withdraw_paused", False)),
                        available_liquidity_units=max(0, total_supply - total_borrow),
                    ),
                    risk=ProtocolRiskProfile(
                        protocol_id="compound-v3",
                        risk_tier=1,
                        risk_score_bps=50,
                        audit_status="multi_audited",
                        smart_contract_haircut_bps=45,
                        depeg_sensitivity_bps=15,
                    ),
                    oracle=OracleQuote(
                        asset_symbol=str(c["base_symbol"]),
                        price_usd_e8=oracle_price,
                        timestamp_utc=str(c["oracle_timestamp_utc"]),
                        source="compound-oracle-synthetic",
                    ),
                )
            )
        return snapshots


class ERC4626VaultSyntheticAdapter(MarketSnapshotAdapter):
    """Normalizes raw ERC-4626 curated vault payloads with epoch withdrawal caps and exit fees."""

    def __init__(
        self,
        vaults: Sequence[Dict[str, Any]],
        chain: ChainContext,
        gas_price_gwei: int,
        native_token_price_usd_e8: int,
    ) -> None:
        self.vaults = list(vaults)
        self.chain = chain
        self.gas_price_gwei = gas_price_gwei
        self.native_token_price_usd_e8 = native_token_price_usd_e8

    def load_snapshots(self) -> List[LendingMarketSnapshot]:
        snapshots: List[LendingMarketSnapshot] = []
        for v in self.vaults:
            decimals = int(v["asset_decimals"])
            total_assets = int(v["total_assets"])
            deployed_assets = int(v["deployed_assets"])
            util_bps = int((Decimal(deployed_assets) * Decimal(BPS_DENOMINATOR) / Decimal(total_assets)).to_integral_value(rounding=ROUND_FLOOR)) if total_assets > 0 else 0
            oracle_price = int(v["oracle_price_usd_e8"])
            entry_gas = estimate_gas_quote_units(
                gas_units=int(v.get("entry_gas_units", 240_000)),
                gas_price_gwei=self.gas_price_gwei,
                native_token_price_usd_e8=self.native_token_price_usd_e8,
                quote_asset_price_usd_e8=oracle_price,
                quote_asset_decimals=decimals,
            )
            exit_gas = estimate_gas_quote_units(
                gas_units=int(v.get("exit_gas_units", 275_000)),
                gas_price_gwei=self.gas_price_gwei,
                native_token_price_usd_e8=self.native_token_price_usd_e8,
                quote_asset_price_usd_e8=oracle_price,
                quote_asset_decimals=decimals,
            )
            snapshots.append(
                LendingMarketSnapshot(
                    market_id=str(v["market_id"]),
                    protocol_id=str(v["protocol_id"]),
                    venue_type="curated_vault",
                    asset=AssetSpec(
                        symbol=str(v["asset_symbol"]),
                        decimals=decimals,
                        contract_address=str(v["asset_address"]),
                    ),
                    chain=self.chain,
                    supply_apr_bps=int(v["gross_apr_bps"]),
                    reward_apr_bps=int(v.get("reward_apr_bps", 0)),
                    protocol_fee_bps=int(v.get("performance_fee_bps", 1000)),
                    utilization_bps=util_bps,
                    kink_utilization_bps=9000,
                    slope1_bps=500,
                    slope2_bps=8000,
                    total_supply_units=total_assets,
                    total_borrow_units=deployed_assets,
                    reserve_units=0,
                    supply_cap_units=v.get("deposit_cap"),
                    entry_gas_units_quote=entry_gas,
                    exit_gas_units_quote=exit_gas,
                    rebalance_gas_units_quote=exit_gas,
                    compound_gas_units_quote=entry_gas,
                    withdrawal=WithdrawalRestrictions(
                        paused=bool(v.get("paused", False)),
                        available_liquidity_units=int(v["idle_liquidity"]),
                        max_withdrawal_per_epoch_units=v.get("max_withdraw_per_epoch"),
                        exit_fee_bps=int(v.get("exit_fee_bps", 0)),
                    ),
                    risk=ProtocolRiskProfile(
                        protocol_id=str(v["protocol_id"]),
                        risk_tier=2,
                        risk_score_bps=110,
                        audit_status="audited",
                        smart_contract_haircut_bps=95,
                        depeg_sensitivity_bps=25,
                    ),
                    oracle=OracleQuote(
                        asset_symbol=str(v["asset_symbol"]),
                        price_usd_e8=oracle_price,
                        timestamp_utc=str(v["oracle_timestamp_utc"]),
                        source="vault-oracle-synthetic",
                    ),
                )
            )
        return snapshots


def load_raw_venue_bundle(path: Path) -> List[LendingMarketSnapshot]:
    """Load and normalize a multi-venue raw payload bundle through protocol-specific adapters."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    validate_schema_version(raw.get("schema_version"))
    chain = _parse_chain_context(raw["chain"])
    gas_ctx = raw["native_gas_context"]
    gas_price_gwei = int(gas_ctx["gas_price_gwei"])
    native_usd_e8 = int(gas_ctx["native_token_price_usd_e8"])

    markets: List[LendingMarketSnapshot] = []
    markets.extend(
        AaveV3SyntheticAdapter(
            raw.get("aave_v3_reserves", []),
            chain=chain,
            gas_price_gwei=gas_price_gwei,
            native_token_price_usd_e8=native_usd_e8,
        ).load_snapshots()
    )
    markets.extend(
        CompoundV3SyntheticAdapter(
            raw.get("compound_v3_comets", []),
            chain=chain,
            gas_price_gwei=gas_price_gwei,
            native_token_price_usd_e8=native_usd_e8,
        ).load_snapshots()
    )
    markets.extend(
        ERC4626VaultSyntheticAdapter(
            raw.get("erc4626_vaults", []),
            chain=chain,
            gas_price_gwei=gas_price_gwei,
            native_token_price_usd_e8=native_usd_e8,
        ).load_snapshots()
    )
    return markets


def generate_seeded_synthetic_markets(
    *,
    seed: int,
    num_markets: int = 8,
    as_of_utc: str = "2026-04-01T12:00:00Z",
) -> List[LendingMarketSnapshot]:
    """Deterministic seeded generator for stress/benchmark synthetic lending snapshots."""
    rng = random.Random(seed)
    protocols = ["aave-v3", "compound-v3", "morpho-blue", "spark-lend", "fluid-lend"]
    chain = ChainContext(
        chain_id=1,
        chain_name="ethereum-sim",
        block_number=21_005_400,
        block_timestamp_utc=as_of_utc,
        finality=FinalityState.FINALIZED,
    )
    asset = AssetSpec(
        symbol="USDC",
        decimals=6,
        contract_address="0x0000000000000000000000000000000000000001",
    )
    result: List[LendingMarketSnapshot] = []
    for i in range(num_markets):
        proto = protocols[i % len(protocols)]
        total_supply = rng.randint(5_000_000, 60_000_000) * 1_000_000
        util_bps = rng.randint(5500, 8800)
        total_borrow = (total_supply * util_bps) // BPS_DENOMINATOR
        avail_liq = total_supply - total_borrow
        risk_tier = 1 if proto in ("aave-v3", "compound-v3") else 2
        result.append(
            LendingMarketSnapshot(
                market_id=f"synth-{proto}-m{i + 1}",
                protocol_id=proto,
                venue_type="lending_pool" if risk_tier == 1 else "curated_vault",
                asset=asset,
                chain=chain,
                supply_apr_bps=rng.randint(350, 850),
                reward_apr_bps=rng.randint(0, 90),
                protocol_fee_bps=rng.choice([500, 800, 1000, 1200]),
                utilization_bps=util_bps,
                kink_utilization_bps=8500,
                slope1_bps=400,
                slope2_bps=6500,
                total_supply_units=total_supply,
                total_borrow_units=total_borrow,
                reserve_units=total_supply // 50,
                supply_cap_units=total_supply + (10_000_000 * 1_000_000),
                entry_gas_units_quote=rng.randint(12, 28) * 1_000_000,
                exit_gas_units_quote=rng.randint(14, 32) * 1_000_000,
                rebalance_gas_units_quote=rng.randint(15, 32) * 1_000_000,
                compound_gas_units_quote=rng.randint(0, 18) * 1_000_000,
                withdrawal=WithdrawalRestrictions(
                    paused=False,
                    available_liquidity_units=avail_liq,
                    max_withdrawal_per_epoch_units=None if risk_tier == 1 else max(avail_liq // 2, 1_000_000_000_000),
                    exit_fee_bps=0 if risk_tier == 1 else 5,
                ),
                risk=ProtocolRiskProfile(
                    protocol_id=proto,
                    risk_tier=risk_tier,
                    risk_score_bps=45 + (risk_tier - 1) * 55,
                    audit_status="multi_audited" if risk_tier == 1 else "audited",
                    smart_contract_haircut_bps=40 + (risk_tier - 1) * 45,
                    depeg_sensitivity_bps=15,
                ),
                oracle=OracleQuote(
                    asset_symbol="USDC",
                    price_usd_e8=USD_PRICE_SCALE,
                    timestamp_utc=as_of_utc,
                    source="synthetic-generator",
                ),
            )
        )
    return result


class TabularExportAdapter:
    """Optional Polars DataFrame adapter with graceful stdlib fallback."""

    @staticmethod
    def polars_available() -> bool:
        try:
            import polars  # noqa: F401

            return True
        except ImportError:
            return False

    @staticmethod
    def to_rows(records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [dict(r) for r in records]

    @staticmethod
    def to_polars_dataframe(records: Sequence[Dict[str, Any]]) -> Any:
        try:
            import polars as pl
        except ImportError as exc:
            raise UnsupportedInputError(
                "Optional dependency 'polars' is not installed in this environment; "
                "use TabularExportAdapter.to_rows() or install with `pip install .[polars]`.",
                code="ERR_POLARS_NOT_INSTALLED",
            ) from exc
        return pl.DataFrame(list(records))
