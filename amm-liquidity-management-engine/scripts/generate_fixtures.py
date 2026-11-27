#!/usr/bin/env python3
"""Reproducibly generate deterministic synthetic fixtures for testing and evaluation."""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from amm_engine.adapters.synthetic import SyntheticSwapGenerator
from amm_engine.math_clmm import align_tick_to_spacing, price_to_sqrt_price_x96, sqrt_price_x96_to_tick
from amm_engine.models import SCHEMA_VERSION, ChainFinality, PoolConfig, SwapEvent, TokenSpec
from amm_engine.validation import compute_canonical_hash


def _write_fixture(path: Path, data: dict) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = compute_canonical_hash(data)
    data_with_hash = {**data, "fixture_sha256": digest}
    path.write_text(json.dumps(data_with_hash, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return digest


def generate_all() -> dict:
    fixtures_dir = PROJECT_ROOT / "data" / "fixtures"
    hashes = {}

    weth = TokenSpec("WETH", 18, "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2")
    usdc = TokenSpec("USDC", 6, "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48")
    wbtc = TokenSpec("WBTC", 8, "0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599")

    # 1. Policy comparison realistic synthetic path (WETH/USDC 0.05% pool, seed=42, 120 hourly swaps)
    init_price = Decimal("2000")
    init_sqrt = price_to_sqrt_price_x96(init_price, weth.decimals, usdc.decimals)
    init_tick = sqrt_price_x96_to_tick(init_sqrt)
    tick_spacing = 10
    center = align_tick_to_spacing(init_tick, tick_spacing)

    # Background liquidity (~$5M active depth across ±12% band) so $100k–$250k swaps create realistic ~15–25% multi-day swings
    pool_cfg = PoolConfig(
        pool_id="weth-usdc-500-syn42",
        chain_id=1,
        venue="uniswap_v3_sim",
        token0=weth,
        token1=usdc,
        fee_pips=500,
        tick_spacing=tick_spacing,
        initial_sqrt_price_x96=init_sqrt,
        background_liquidity=900_000_000_000_000_000,
        require_finalized=True,
    )
    swaps = SyntheticSwapGenerator.generate_swaps(
        pool_cfg,
        num_steps=120,
        seed=42,
        base_token0_swap_human=Decimal("95.0"),
        base_token1_swap_human=Decimal("190000"),
        drift_bias=0.22,
        volatility_scale=0.55,
    )
    policy_fixture = {
        "schema_version": SCHEMA_VERSION,
        "scenario_id": "weth-usdc-policy-comparison-seed42",
        "description": "Deterministic seeded (seed=42) 120-step synthetic WETH/USDC swap stream with regime swings for Passive vs Periodic vs Threshold comparison.",
        "pool": pool_cfg.to_dict(),
        "initial_position": {
            "tick_lower": center - 1200,
            "tick_upper": center + 1200,
            "amount0": str(weth.to_raw(Decimal("25"))),
            "amount1": str(usdc.to_raw(Decimal("50000"))),
        },
        "cost_model": {
            "gas_units_burn_mint": 280000,
            "gas_units_swap": 120000,
            "gas_price_gwei": "25",
            "native_token_price_in_token1": "2000",
            "rebalance_swap_fee_pips": 500,
            "rebalance_slippage_bps": "2",
        },
        "swaps": [s.to_dict() for s in swaps],
        "metadata": {"seed": 42, "provenance": "SyntheticSwapGenerator (offline deterministic)"},
    }
    hashes["policy_comparison_path.json"] = _write_fixture(
        fixtures_dir / "policy_comparison_path.json", policy_fixture
    )

    # 2. Boundary crossing swaps fixture (price crosses below tick_lower, returns in-range, crosses above tick_upper, returns in-range)
    bc_pool = PoolConfig(
        pool_id="weth-usdc-boundary-cross-3000",
        chain_id=1,
        venue="uniswap_v3_sim",
        token0=weth,
        token1=usdc,
        fee_pips=3000,
        tick_spacing=60,
        initial_sqrt_price_x96=init_sqrt,
        background_liquidity=2_000_000_000_000_000,
        require_finalized=True,
    )
    bc_center = align_tick_to_spacing(init_tick, 60)
    # Range ~ [1800, 2220] (~ +/- 1020 ticks)
    bc_targets = [
        Decimal("1900"),  # in-range down
        Decimal("1650"),  # cross BELOW lower boundary (100% token0)
        Decimal("1600"),  # trade while out of range below (LP must earn 0 fees here)
        Decimal("1950"),  # cross back IN-RANGE
        Decimal("2400"),  # cross ABOVE upper boundary (100% token1)
        Decimal("2500"),  # trade while out of range above (LP must earn 0 fees here)
        Decimal("2000"),  # return to initial price
    ]
    bc_swaps = SyntheticSwapGenerator.price_path_to_targeted_swaps(bc_pool, bc_targets)
    bc_fixture = {
        "schema_version": SCHEMA_VERSION,
        "scenario_id": "boundary-crossing-roundtrip-v1",
        "description": "Explicit price path crossing below tick_lower, trading out-of-range, crossing above tick_upper, trading out-of-range, and returning to P0.",
        "pool": bc_pool.to_dict(),
        "initial_position": {
            "tick_lower": bc_center - 1020,
            "tick_upper": bc_center + 1020,
            "amount0": str(weth.to_raw(Decimal("10"))),
            "amount1": str(usdc.to_raw(Decimal("20000"))),
        },
        "swaps": [s.to_dict() for s in bc_swaps],
        "metadata": {
            "target_prices": [str(p) for p in bc_targets],
            "provenance": "Deterministic targeted boundary-crossing fixture",
        },
    }
    hashes["boundary_crossing_swaps.json"] = _write_fixture(
        fixtures_dir / "boundary_crossing_swaps.json", bc_fixture
    )

    # 3. Zero fee and no price change scenarios
    zf_pool = PoolConfig(
        pool_id="weth-usdc-zero-fee",
        chain_id=1,
        venue="uniswap_v3_sim",
        token0=weth,
        token1=usdc,
        fee_pips=0,
        tick_spacing=60,
        initial_sqrt_price_x96=init_sqrt,
        background_liquidity=1_000_000_000_000_000,
        require_finalized=True,
    )
    zf_swaps = SyntheticSwapGenerator.price_path_to_targeted_swaps(
        zf_pool, [Decimal("1850"), Decimal("2150"), Decimal("2000")]
    )
    zf_fixture = {
        "schema_version": SCHEMA_VERSION,
        "scenario_id": "zero-fee-and-no-price-change-v1",
        "description": "Zero-fee price excursion and return to P0 verifying zero fees, exact IL during excursion, and zero net P&L on return.",
        "pool": zf_pool.to_dict(),
        "initial_position": {
            "tick_lower": bc_center - 1200,
            "tick_upper": bc_center + 1200,
            "amount0": str(weth.to_raw(Decimal("10"))),
            "amount1": str(usdc.to_raw(Decimal("20000"))),
        },
        "swaps": [s.to_dict() for s in zf_swaps],
        "metadata": {"provenance": "Deterministic zero-fee integration fixture"},
    }
    hashes["zero_fee_no_price_change.json"] = _write_fixture(
        fixtures_dir / "zero_fee_no_price_change.json", zf_fixture
    )

    # 4. Token decimal precision edge fixture (WBTC 8 decimals / USDC 6 decimals)
    btc_price = Decimal("60000")
    btc_sqrt = price_to_sqrt_price_x96(btc_price, wbtc.decimals, usdc.decimals)
    btc_tick = sqrt_price_x96_to_tick(btc_sqrt)
    btc_center = align_tick_to_spacing(btc_tick, 60)
    dec_pool = PoolConfig(
        pool_id="wbtc-usdc-8-6-precision",
        chain_id=1,
        venue="uniswap_v3_sim",
        token0=wbtc,
        token1=usdc,
        fee_pips=3000,
        tick_spacing=60,
        initial_sqrt_price_x96=btc_sqrt,
        background_liquidity=0,
        require_finalized=True,
    )
    dec_swaps = (
        SwapEvent(
            event_id="dust-btc-1",
            timestamp_s=1700001000,
            block_number=18500050,
            zero_for_one=True,
            amount_in=1000,  # 0.00001000 WBTC (~$0.60)
            finality=ChainFinality.FINALIZED,
        ),
        SwapEvent(
            event_id="med-usdc-2",
            timestamp_s=1700002000,
            block_number=18500100,
            zero_for_one=False,
            amount_in=5_000_000_000,  # 5,000 USDC
            finality=ChainFinality.FINALIZED,
        ),
        SwapEvent(
            event_id="med-btc-3",
            timestamp_s=1700003000,
            block_number=18500150,
            zero_for_one=True,
            amount_in=10_000_000,  # 0.10 WBTC
            finality=ChainFinality.FINALIZED,
        ),
    )
    dec_fixture = {
        "schema_version": SCHEMA_VERSION,
        "scenario_id": "decimal-precision-wbtc8-usdc6-v1",
        "description": "Asymmetric 8-decimal WBTC vs 6-decimal USDC pool with dust and medium swaps testing rounding precision and non-negative integer invariants.",
        "pool": dec_pool.to_dict(),
        "initial_position": {
            "tick_lower": btc_center - 1200,
            "tick_upper": btc_center + 1200,
            "amount0": str(wbtc.to_raw(Decimal("2"))),
            "amount1": str(usdc.to_raw(Decimal("120000"))),
        },
        "swaps": [s.to_dict() for s in dec_swaps],
        "metadata": {"provenance": "Deterministic decimal-asymmetry precision fixture"},
    }
    hashes["decimal_precision_edge.json"] = _write_fixture(
        fixtures_dir / "decimal_precision_edge.json", dec_fixture
    )

    return hashes


if __name__ == "__main__":
    result = generate_all()
    print(json.dumps(result, indent=2, sort_keys=True))
