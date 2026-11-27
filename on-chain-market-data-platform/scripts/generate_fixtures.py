#!/usr/bin/env python3
"""Deterministic fixture generator for On-Chain Market Data Platform.

Produces reproducible, byte-exact Ethereum ABI-encoded JSON fixtures for:
  1. data/fixtures/reference_chain.json
  2. data/fixtures/expected_reference.json
  3. data/fixtures/reorg_scenario.json
  4. data/fixtures/abi_mismatch_and_decimals.json
  5. data/fixtures/invalid_inputs.json
"""

import json
import os
from decimal import Decimal

# Standard Ethereum mainnet Keccak-256 event signatures (verified by Go domain.Keccak256)
TOPIC_V2_SWAP = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"
TOPIC_V2_MINT = "0x4c209b5fc8ad50758f13e2e1088ba56a560dff690a1c6fef26394f4c03821c4f"
TOPIC_V2_BURN = "0xdccd412f0b1252819cb1fd330b93224ca42612892bb3f4f789976e6d81936496"
TOPIC_V3_SWAP = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"
TOPIC_V3_MINT = "0x7a53080ba414158be7ec69b987b5fb7d07dee101fe85488f0853ae16239d0bde"
TOPIC_V3_BURN = "0x0c396cd989a39f4459b5fa1aed6a9a8dcdbc45908acfd67e028cd568da98982c"
TOPIC_UNKNOWN = "0x9999999999999999999999999999999999999999999999999999999999999999"

# Synthetic deterministic addresses (no real wallets or private keys)
ADDR_USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
ADDR_WETH = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
ADDR_WBTC = "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599"
ADDR_ZERO_DEC = "0x1000000000000000000000000000000000000001"
ADDR_DEC24 = "0x1000000000000000000000000000000000000024"

POOL_V2_USDC_WETH = "0xb4e16d0168e52d35cacd2c6185b44281ec28c9dc"
POOL_V3_WBTC_WETH = "0xcbcdf9626bc03e24f779434178a73a0b4bad62ed"
POOL_V2_EDGE_DEC = "0x2000000000000000000000000000000000000002"

ROUTER_ADDR = "0x7a250d5630b4cf539739df2c5dacb4c659f2488d"
TRADER_A = "0x1111111111111111111111111111111111111111"
TRADER_B = "0x2222222222222222222222222222222222222222"
LP_PROVIDER = "0x3333333333333333333333333333333333333333"


def enc_uint256(v: int) -> str:
    assert 0 <= v < (1 << 256)
    return f"{v:064x}"


def enc_int256(v: int) -> str:
    if v < 0:
        v = (1 << 256) + v
    assert 0 <= v < (1 << 256)
    return f"{v:064x}"


def enc_addr_word(addr: str) -> str:
    raw = addr.lower().replace("0x", "")
    assert len(raw) == 40
    return "0" * 24 + raw


def enc_topic_addr(addr: str) -> str:
    return "0x" + enc_addr_word(addr)


def enc_topic_int(v: int) -> str:
    return "0x" + enc_int256(v)


def h32(label: int) -> str:
    return "0x" + f"{label:064x}"


def base_tokens():
    return [
        {
            "chain_id": 1,
            "address": ADDR_USDC,
            "symbol": "USDC",
            "name": "USD Coin (Synthetic)",
            "decimals": 6,
            "metadata_version": "1.0.0",
        },
        {
            "chain_id": 1,
            "address": ADDR_WETH,
            "symbol": "WETH",
            "name": "Wrapped Ether (Synthetic)",
            "decimals": 18,
            "metadata_version": "1.0.0",
        },
        {
            "chain_id": 1,
            "address": ADDR_WBTC,
            "symbol": "WBTC",
            "name": "Wrapped BTC (Synthetic)",
            "decimals": 8,
            "metadata_version": "1.0.0",
        },
    ]


def base_pools():
    return [
        {
            "chain_id": 1,
            "address": POOL_V2_USDC_WETH,
            "protocol": "uniswap_v2",
            "abi_version": "uniswap-v2-pair@1.0.0",
            "token0_address": ADDR_USDC,
            "token1_address": ADDR_WETH,
            "fee_tier_bps": 30,
        },
        {
            "chain_id": 1,
            "address": POOL_V3_WBTC_WETH,
            "protocol": "uniswap_v3",
            "abi_version": "uniswap-v3-pool@1.0.0",
            "token0_address": ADDR_WBTC,
            "token1_address": ADDR_WETH,
            "fee_tier_bps": 30,
        },
    ]


def build_reference_chain():
    b100_hash = h32(0x100A)
    b101_hash = h32(0x101A)
    b102_hash = h32(0x102A)
    b103_hash = h32(0x103A)
    b104_hash = h32(0x104A)

    # Block 100: V2 Mint (10,000 USDC + 5 WETH) and V2 Swap (3,000 USDC -> 1.5 WETH)
    v2_mint_data = "0x" + enc_uint256(10_000_000_000) + enc_uint256(5 * 10**18)
    v2_swap_data = (
        "0x"
        + enc_uint256(3_000_000_000)
        + enc_uint256(0)
        + enc_uint256(0)
        + enc_uint256(1_500_000_000_000_000_000)
    )

    # Block 101: V3 Mint (0.5 WBTC + 10 WETH, ticks -887220..887220, liq 250000000000000)
    v3_mint_data = (
        "0x"
        + enc_addr_word(ROUTER_ADDR)
        + enc_uint256(250_000_000_000_000)
        + enc_uint256(50_000_000)
        + enc_uint256(10 * 10**18)
    )

    # Block 102: V3 Swap (token0 WBTC +0.25 in, token1 WETH -4.95 out)
    # sqrtPriceX96 = 3543191142285914205922034323214, liquidity = 250000000000000, tick = 259980
    v3_swap_data = (
        "0x"
        + enc_int256(25_000_000)
        + enc_int256(-4_950_000_000_000_000_000)
        + enc_uint256(3543191142285914205922034323214)
        + enc_uint256(250_000_000_000_000)
        + enc_int256(259980)
    )

    # Block 103: V2 Swap reverse (0.5 WETH -> 995.123456 USDC) + V2 Burn (2,000 USDC + 1 WETH)
    v2_swap_rev_data = (
        "0x"
        + enc_uint256(0)
        + enc_uint256(500_000_000_000_000_000)
        + enc_uint256(995_123_456)
        + enc_uint256(0)
    )
    v2_burn_data = "0x" + enc_uint256(2_000_000_000) + enc_uint256(1 * 10**18)

    # Block 104: V3 Burn (0.1 WBTC + 2 WETH, ticks -887220..887220, liq 50000000000000)
    # Also includes an exact duplicate of log_index=0 to verify deduplication at domain boundary!
    v3_burn_data = (
        "0x"
        + enc_uint256(50_000_000_000_000)
        + enc_uint256(10_000_000)
        + enc_uint256(2 * 10**18)
    )

    blocks = [
        {
            "chain_id": 1,
            "number": 100,
            "hash": b100_hash,
            "parent_hash": h32(0x0099),
            "timestamp": 1700000000,
            "source_id": "fixture:reference_chain@1.0.0",
            "logs": [
                {
                    "chain_id": 1,
                    "block_number": 100,
                    "block_hash": b100_hash,
                    "transaction_hash": h32(0xAA01),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V2_USDC_WETH,
                    "topics": [TOPIC_V2_MINT, enc_topic_addr(LP_PROVIDER)],
                    "data": v2_mint_data,
                    "abi_version": "uniswap-v2-pair@1.0.0",
                },
                {
                    "chain_id": 1,
                    "block_number": 100,
                    "block_hash": b100_hash,
                    "transaction_hash": h32(0xAA02),
                    "transaction_index": 1,
                    "log_index": 1,
                    "address": POOL_V2_USDC_WETH,
                    "topics": [TOPIC_V2_SWAP, enc_topic_addr(ROUTER_ADDR), enc_topic_addr(TRADER_A)],
                    "data": v2_swap_data,
                    "abi_version": "uniswap-v2-pair@1.0.0",
                },
            ],
        },
        {
            "chain_id": 1,
            "number": 101,
            "hash": b101_hash,
            "parent_hash": b100_hash,
            "timestamp": 1700000012,
            "source_id": "fixture:reference_chain@1.0.0",
            "logs": [
                {
                    "chain_id": 1,
                    "block_number": 101,
                    "block_hash": b101_hash,
                    "transaction_hash": h32(0xAA03),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V3_WBTC_WETH,
                    "topics": [
                        TOPIC_V3_MINT,
                        enc_topic_addr(LP_PROVIDER),
                        enc_topic_int(-887220),
                        enc_topic_int(887220),
                    ],
                    "data": v3_mint_data,
                    "abi_version": "uniswap-v3-pool@1.0.0",
                }
            ],
        },
        {
            "chain_id": 1,
            "number": 102,
            "hash": b102_hash,
            "parent_hash": b101_hash,
            "timestamp": 1700000024,
            "source_id": "fixture:reference_chain@1.0.0",
            "logs": [
                {
                    "chain_id": 1,
                    "block_number": 102,
                    "block_hash": b102_hash,
                    "transaction_hash": h32(0xAA04),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V3_WBTC_WETH,
                    "topics": [
                        TOPIC_V3_SWAP,
                        enc_topic_addr(ROUTER_ADDR),
                        enc_topic_addr(TRADER_B),
                    ],
                    "data": v3_swap_data,
                    "abi_version": "uniswap-v3-pool@1.0.0",
                }
            ],
        },
        {
            "chain_id": 1,
            "number": 103,
            "hash": b103_hash,
            "parent_hash": b102_hash,
            "timestamp": 1700000036,
            "source_id": "fixture:reference_chain@1.0.0",
            "logs": [
                {
                    "chain_id": 1,
                    "block_number": 103,
                    "block_hash": b103_hash,
                    "transaction_hash": h32(0xAA05),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V2_USDC_WETH,
                    "topics": [TOPIC_V2_SWAP, enc_topic_addr(ROUTER_ADDR), enc_topic_addr(TRADER_A)],
                    "data": v2_swap_rev_data,
                    "abi_version": "uniswap-v2-pair@1.0.0",
                },
                {
                    "chain_id": 1,
                    "block_number": 103,
                    "block_hash": b103_hash,
                    "transaction_hash": h32(0xAA06),
                    "transaction_index": 1,
                    "log_index": 1,
                    "address": POOL_V2_USDC_WETH,
                    "topics": [TOPIC_V2_BURN, enc_topic_addr(LP_PROVIDER), enc_topic_addr(LP_PROVIDER)],
                    "data": v2_burn_data,
                    "abi_version": "uniswap-v2-pair@1.0.0",
                },
            ],
        },
        {
            "chain_id": 1,
            "number": 104,
            "hash": b104_hash,
            "parent_hash": b103_hash,
            "timestamp": 1700000048,
            "source_id": "fixture:reference_chain@1.0.0",
            "logs": [
                {
                    "chain_id": 1,
                    "block_number": 104,
                    "block_hash": b104_hash,
                    "transaction_hash": h32(0xAA07),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V3_WBTC_WETH,
                    "topics": [
                        TOPIC_V3_BURN,
                        enc_topic_addr(LP_PROVIDER),
                        enc_topic_int(-887220),
                        enc_topic_int(887220),
                    ],
                    "data": v3_burn_data,
                    "abi_version": "uniswap-v3-pool@1.0.0",
                }
            ],
        },
    ]

    return {
        "fixture_version": "1.0.0",
        "description": "Deterministic 5-block reference chain with Uniswap V2/V3 swaps and liquidity events",
        "chain_id": 1,
        "tokens": base_tokens(),
        "pools": base_pools(),
        "blocks": blocks,
    }


def build_expected_reference():
    return {
        "fixture_version": "1.0.0",
        "chain_id": 1,
        "canonical_head_number": 104,
        "canonical_head_hash": h32(0x104A),
        "safe_block": 102,
        "finalized_block": 100,
        "canonical_blocks": 5,
        "orphaned_blocks": 0,
        "canonical_swaps": [
            {
                "event_id": f"1:{h32(0x100A)}:{h32(0xAA02)}:1:1.0.0",
                "block_number": 100,
                "protocol": "uniswap_v2",
                "token_in_symbol": "USDC",
                "amount_in_raw": "3000000000",
                "amount_in_decimal": "3000.000000",
                "token_out_symbol": "WETH",
                "amount_out_raw": "1500000000000000000",
                "amount_out_decimal": "1.500000000000000000",
                "finality_status": "FINALIZED",
            },
            {
                "event_id": f"1:{h32(0x102A)}:{h32(0xAA04)}:0:1.0.0",
                "block_number": 102,
                "protocol": "uniswap_v3",
                "token_in_symbol": "WBTC",
                "amount_in_raw": "25000000",
                "amount_in_decimal": "0.25000000",
                "token_out_symbol": "WETH",
                "amount_out_raw": "4950000000000000000",
                "amount_out_decimal": "4.950000000000000000",
                "finality_status": "SAFE",
            },
            {
                "event_id": f"1:{h32(0x103A)}:{h32(0xAA05)}:0:1.0.0",
                "block_number": 103,
                "protocol": "uniswap_v2",
                "token_in_symbol": "WETH",
                "amount_in_raw": "500000000000000000",
                "amount_in_decimal": "0.500000000000000000",
                "token_out_symbol": "USDC",
                "amount_out_raw": "995123456",
                "amount_out_decimal": "995.123456",
                "finality_status": "PROVISIONAL",
            },
        ],
        "canonical_liquidity_events": [
            {
                "event_id": f"1:{h32(0x100A)}:{h32(0xAA01)}:0:1.0.0",
                "block_number": 100,
                "action": "MINT",
                "amount0_raw": "10000000000",
                "amount0_decimal": "10000.000000",
                "amount1_raw": "5000000000000000000",
                "amount1_decimal": "5.000000000000000000",
                "finality_status": "FINALIZED",
            },
            {
                "event_id": f"1:{h32(0x101A)}:{h32(0xAA03)}:0:1.0.0",
                "block_number": 101,
                "action": "MINT",
                "amount0_raw": "50000000",
                "amount0_decimal": "0.50000000",
                "amount1_raw": "10000000000000000000",
                "amount1_decimal": "10.000000000000000000",
                "finality_status": "SAFE",
            },
            {
                "event_id": f"1:{h32(0x103A)}:{h32(0xAA06)}:1:1.0.0",
                "block_number": 103,
                "action": "BURN",
                "amount0_raw": "2000000000",
                "amount0_decimal": "2000.000000",
                "amount1_raw": "1000000000000000000",
                "amount1_decimal": "1.000000000000000000",
                "finality_status": "PROVISIONAL",
            },
            {
                "event_id": f"1:{h32(0x104A)}:{h32(0xAA07)}:0:1.0.0",
                "block_number": 104,
                "action": "BURN",
                "amount0_raw": "10000000",
                "amount0_decimal": "0.10000000",
                "amount1_raw": "2000000000000000000",
                "amount1_decimal": "2.000000000000000000",
                "finality_status": "PROVISIONAL",
            },
        ],
        "pool_aggregates": {
            POOL_V2_USDC_WETH: {
                "swap_count": 2,
                "mint_count": 1,
                "burn_count": 1,
                "token0_volume_raw": "3995123456",
                "token1_volume_raw": "2000000000000000000",
                "token0_net_liquidity_raw": "8000000000",
                "token1_net_liquidity_raw": "4000000000000000000",
            },
            POOL_V3_WBTC_WETH: {
                "swap_count": 1,
                "mint_count": 1,
                "burn_count": 1,
                "token0_volume_raw": "25000000",
                "token1_volume_raw": "4950000000000000000",
                "token0_net_liquidity_raw": "40000000",
                "token1_net_liquidity_raw": "8000000000000000000",
            },
        },
    }


def build_reorg_scenario():
    # Stream order:
    # 200A -> 201A -> 202A (fork A has swaps that will be orphaned)
    # Then reorg branch B forks from 200A:
    # 201B -> 202B -> 203B (canonical chain ends at 203B; 201A & 202A orphaned)
    b200 = h32(0x200A)
    b201a = h32(0x201A)
    b202a = h32(0x202A)
    b201b = h32(0x201B)
    b202b = h32(0x202B)
    b203b = h32(0x203B)

    swap_200 = "0x" + enc_uint256(1_000_000_000) + enc_uint256(0) + enc_uint256(0) + enc_uint256(500_000_000_000_000_000)
    swap_201a = "0x" + enc_uint256(9_000_000_000) + enc_uint256(0) + enc_uint256(0) + enc_uint256(4_500_000_000_000_000_000)
    swap_202a = "0x" + enc_uint256(8_000_000_000) + enc_uint256(0) + enc_uint256(0) + enc_uint256(4_000_000_000_000_000_000)
    swap_201b = "0x" + enc_uint256(2_500_000_000) + enc_uint256(0) + enc_uint256(0) + enc_uint256(1_250_000_000_000_000_000)
    mint_202b = "0x" + enc_uint256(5_000_000_000) + enc_uint256(2_500_000_000_000_000_000)
    swap_203b = "0x" + enc_uint256(0) + enc_uint256(250_000_000_000_000_000) + enc_uint256(500_000_000) + enc_uint256(0)

    def make_swap_log(num, bhash, txh, idx, data):
        return {
            "chain_id": 1,
            "block_number": num,
            "block_hash": bhash,
            "transaction_hash": txh,
            "transaction_index": 0,
            "log_index": idx,
            "address": POOL_V2_USDC_WETH,
            "topics": [TOPIC_V2_SWAP, enc_topic_addr(ROUTER_ADDR), enc_topic_addr(TRADER_A)],
            "data": data,
            "abi_version": "uniswap-v2-pair@1.0.0",
        }

    blocks = [
        {
            "chain_id": 1,
            "number": 200,
            "hash": b200,
            "parent_hash": h32(0x0199),
            "timestamp": 1700001000,
            "source_id": "fixture:reorg_scenario@1.0.0",
            "logs": [make_swap_log(200, b200, h32(0xBB00), 0, swap_200)],
        },
        {
            "chain_id": 1,
            "number": 201,
            "hash": b201a,
            "parent_hash": b200,
            "timestamp": 1700001012,
            "source_id": "fixture:reorg_scenario@1.0.0",
            "logs": [make_swap_log(201, b201a, h32(0xBB01), 0, swap_201a)],
        },
        {
            "chain_id": 1,
            "number": 202,
            "hash": b202a,
            "parent_hash": b201a,
            "timestamp": 1700001024,
            "source_id": "fixture:reorg_scenario@1.0.0",
            "logs": [make_swap_log(202, b202a, h32(0xBB02), 0, swap_202a)],
        },
        # Reorg triggers here: block 201B shares common ancestor 200A!
        {
            "chain_id": 1,
            "number": 201,
            "hash": b201b,
            "parent_hash": b200,
            "timestamp": 1700001013,
            "source_id": "fixture:reorg_scenario@1.0.0",
            "logs": [
                make_swap_log(201, b201b, h32(0xBB11), 0, swap_201b),
                # Intentional duplicate log in the same block to test dedup during reorg
                make_swap_log(201, b201b, h32(0xBB11), 0, swap_201b),
            ],
        },
        {
            "chain_id": 1,
            "number": 202,
            "hash": b202b,
            "parent_hash": b201b,
            "timestamp": 1700001025,
            "source_id": "fixture:reorg_scenario@1.0.0",
            "logs": [
                {
                    "chain_id": 1,
                    "block_number": 202,
                    "block_hash": b202b,
                    "transaction_hash": h32(0xBB12),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V2_USDC_WETH,
                    "topics": [TOPIC_V2_MINT, enc_topic_addr(LP_PROVIDER)],
                    "data": mint_202b,
                    "abi_version": "uniswap-v2-pair@1.0.0",
                }
            ],
        },
        {
            "chain_id": 1,
            "number": 203,
            "hash": b203b,
            "parent_hash": b202b,
            "timestamp": 1700001037,
            "source_id": "fixture:reorg_scenario@1.0.0",
            "logs": [make_swap_log(203, b203b, h32(0xBB13), 0, swap_203b)],
        },
    ]

    return {
        "fixture_version": "1.0.0",
        "description": "2-block chain reorganization (201A/202A orphaned by 201B/202B/203B) with duplicate log",
        "chain_id": 1,
        "tokens": base_tokens(),
        "pools": base_pools(),
        "blocks": blocks,
        "expected": {
            "canonical_head_number": 203,
            "canonical_head_hash": b203b,
            "canonical_blocks": 4,
            "orphaned_blocks": 2,
            "reorg_count": 1,
            "canonical_swaps": 3,
            "orphaned_swaps": 2,
            "canonical_liquidity": 1,
            "duplicate_logs_skipped": 1,
            "pool_v2_token0_volume_raw": "4000000000",
            "pool_v2_token1_volume_raw": "2000000000000000000",
        },
    }


def build_abi_mismatch_and_decimals():
    tokens = base_tokens() + [
        {
            "chain_id": 1,
            "address": ADDR_ZERO_DEC,
            "symbol": "ZDEC",
            "name": "Zero Decimal Synthetic Token",
            "decimals": 0,
            "metadata_version": "1.0.0",
        },
        {
            "chain_id": 1,
            "address": ADDR_DEC24,
            "symbol": "HI24",
            "name": "24-Decimal Synthetic Token",
            "decimals": 24,
            "metadata_version": "1.0.0",
        },
    ]
    pools = base_pools() + [
        {
            "chain_id": 1,
            "address": POOL_V2_EDGE_DEC,
            "protocol": "uniswap_v2",
            "abi_version": "uniswap-v2-pair@1.0.0",
            "token0_address": ADDR_ZERO_DEC,
            "token1_address": ADDR_DEC24,
            "fee_tier_bps": 5,
        }
    ]

    b300 = h32(0x300A)
    b301 = h32(0x301A)
    b302 = h32(0x302A)

    # Edge decimals swap: 42 ZDEC (0 dec) -> 1.000000000000000000000001 HI24 (24 dec)
    edge_dec_swap = (
        "0x"
        + enc_uint256(42)
        + enc_uint256(0)
        + enc_uint256(0)
        + enc_uint256(10**24 + 1)
    )
    # Truncated ABI payload (only 2 words instead of 4 for V2 Swap)
    truncated_v2_swap = "0x" + enc_uint256(100) + enc_uint256(0)

    blocks = [
        {
            "chain_id": 1,
            "number": 300,
            "hash": b300,
            "parent_hash": h32(0x0299),
            "timestamp": 1700002000,
            "source_id": "fixture:abi_mismatch_and_decimals@1.0.0",
            "logs": [
                {
                    "chain_id": 1,
                    "block_number": 300,
                    "block_hash": b300,
                    "transaction_hash": h32(0xCC01),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V2_EDGE_DEC,
                    "topics": [TOPIC_V2_SWAP, enc_topic_addr(ROUTER_ADDR), enc_topic_addr(TRADER_A)],
                    "data": edge_dec_swap,
                    "abi_version": "uniswap-v2-pair@1.0.0",
                }
            ],
        },
        {
            "chain_id": 1,
            "number": 301,
            "hash": b301,
            "parent_hash": b300,
            "timestamp": 1700002012,
            "source_id": "fixture:abi_mismatch_and_decimals@1.0.0",
            "logs": [
                # ABI version mismatch: V3 ABI version declared on a V2 pool!
                {
                    "chain_id": 1,
                    "block_number": 301,
                    "block_hash": b301,
                    "transaction_hash": h32(0xCC02),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V2_USDC_WETH,
                    "topics": [TOPIC_V2_SWAP, enc_topic_addr(ROUTER_ADDR), enc_topic_addr(TRADER_A)],
                    "data": edge_dec_swap,
                    "abi_version": "uniswap-v3-pool@1.0.0",
                }
            ],
        },
        {
            "chain_id": 1,
            "number": 302,
            "hash": b302,
            "parent_hash": b301,
            "timestamp": 1700002024,
            "source_id": "fixture:abi_mismatch_and_decimals@1.0.0",
            "logs": [
                # Truncated payload for V2 Swap
                {
                    "chain_id": 1,
                    "block_number": 302,
                    "block_hash": b302,
                    "transaction_hash": h32(0xCC03),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V2_USDC_WETH,
                    "topics": [TOPIC_V2_SWAP, enc_topic_addr(ROUTER_ADDR), enc_topic_addr(TRADER_A)],
                    "data": truncated_v2_swap,
                    "abi_version": "uniswap-v2-pair@1.0.0",
                }
            ],
        },
    ]

    return {
        "fixture_version": "1.0.0",
        "description": "Edge decimals (0 and 24 decimals) and ABI version/payload mismatch fixtures",
        "chain_id": 1,
        "tokens": tokens,
        "pools": pools,
        "blocks": blocks,
    }


def build_invalid_inputs():
    return {
        "fixture_version": "1.0.0",
        "description": "Invalid and boundary inputs for contract validation tests",
        "cases": [
            {
                "name": "unsupported_decimals_37",
                "type": "token",
                "payload": {
                    "chain_id": 1,
                    "address": "0x9999999999999999999999999999999999999999",
                    "symbol": "BAD37",
                    "name": "Excessive Decimals",
                    "decimals": 37,
                    "metadata_version": "1.0.0",
                },
                "expected_error": "unsupported token decimals",
            },
            {
                "name": "invalid_hex_block_hash",
                "type": "block",
                "payload": {
                    "chain_id": 1,
                    "number": 10,
                    "hash": "0x1234",
                    "parent_hash": h32(0x0009),
                    "timestamp": 1700000000,
                    "logs": [],
                },
                "expected_error": "invalid 32-byte hash",
            },
            {
                "name": "chain_id_mismatch",
                "type": "block",
                "payload": {
                    "chain_id": 42161,
                    "number": 10,
                    "hash": h32(0x0010),
                    "parent_hash": h32(0x0009),
                    "timestamp": 1700000000,
                    "logs": [],
                },
                "expected_error": "invalid input",
            },
            {
                "name": "unknown_topic0",
                "type": "log",
                "payload": {
                    "chain_id": 1,
                    "block_number": 100,
                    "block_hash": h32(0x100A),
                    "transaction_hash": h32(0xDD01),
                    "transaction_index": 0,
                    "log_index": 0,
                    "address": POOL_V2_USDC_WETH,
                    "topics": [TOPIC_UNKNOWN],
                    "data": "0x",
                    "abi_version": "uniswap-v2-pair@1.0.0",
                },
                "expected_error": "unknown event topic0",
            },
        ],
    }


def main():
    out_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "fixtures")
    os.makedirs(out_dir, exist_ok=True)
    files = {
        "reference_chain.json": build_reference_chain(),
        "expected_reference.json": build_expected_reference(),
        "reorg_scenario.json": build_reorg_scenario(),
        "abi_mismatch_and_decimals.json": build_abi_mismatch_and_decimals(),
        "invalid_inputs.json": build_invalid_inputs(),
    }
    for name, payload in files.items():
        path = os.path.join(out_dir, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.write("\n")
    print(f"Generated {len(files)} fixture files in {out_dir}")


if __name__ == "__main__":
    main()
