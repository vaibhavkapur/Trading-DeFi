#!/usr/bin/env python3
"""Independent Python Reference Oracle for On-Chain Market Data Platform.

Independently decodes Ethereum ABI hex payloads from raw fixtures using Python stdlib
arbitrary-precision integers, computes exact fixed-point decimal strings and pool aggregates,
and compares them with 0-tolerance against both:
  1. Hand-calculated expected fixture (`data/fixtures/expected_reference.json`)
  2. Go engine actual output (`reports/reference_run.json`)
"""

import argparse
import json
import sys
from typing import Any, Dict, List, Tuple

TOPIC_V2_SWAP = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"
TOPIC_V2_MINT = "0x4c209b5fc8ad50758f13e2e1088ba56a560dff690a1c6fef26394f4c03821c4f"
TOPIC_V2_BURN = "0xdccd412f0b1252819cb1fd330b93224ca42612892bb3f4f789976e6d81936496"
TOPIC_V3_SWAP = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"
TOPIC_V3_MINT = "0x7a53080ba414158be7ec69b987b5fb7d07dee101fe85488f0853ae16239d0bde"
TOPIC_V3_BURN = "0x0c396cd989a39f4459b5fa1aed6a9a8dcdbc45908acfd67e028cd568da98982c"


def u256(word_hex: str) -> int:
    return int(word_hex, 16)


def i256(word_hex: str) -> int:
    v = int(word_hex, 16)
    if v >= (1 << 255):
        v -= 1 << 256
    return v


def fmt_units(amount: int, decimals: int) -> str:
    if decimals == 0:
        return str(amount)
    neg = amount < 0
    a = abs(amount)
    scale = 10**decimals
    q, r = divmod(a, scale)
    sign = "-" if neg else ""
    return f"{sign}{q}.{r:0{decimals}d}"


def run_oracle(fixture: Dict[str, Any], schema_version: str = "1.0.0", safe_conf: int = 2, fin_conf: int = 4) -> Dict[str, Any]:
    tokens = {t["address"].lower(): t for t in fixture["tokens"]}
    pools = {p["address"].lower(): p for p in fixture["pools"]}
    blocks = fixture["blocks"]
    head = blocks[-1]["number"]
    safe_blk = head - safe_conf
    fin_blk = head - fin_conf

    def finality(bn: int) -> str:
        if bn <= fin_blk:
            return "FINALIZED"
        if bn <= safe_blk:
            return "SAFE"
        return "PROVISIONAL"

    swaps: List[Dict[str, Any]] = []
    liqs: List[Dict[str, Any]] = []
    aggs: Dict[str, Dict[str, Any]] = {}

    def get_agg(addr: str) -> Dict[str, Any]:
        if addr not in aggs:
            aggs[addr] = {
                "swap_count": 0,
                "mint_count": 0,
                "burn_count": 0,
                "vol0": 0,
                "vol1": 0,
                "liq0": 0,
                "liq1": 0,
            }
        return aggs[addr]

    for blk in blocks:
        bn = blk["number"]
        bh = blk["hash"].lower()
        for lg in blk["logs"]:
            addr = lg["address"].lower()
            pool = pools[addr]
            t0 = tokens[pool["token0_address"].lower()]
            t1 = tokens[pool["token1_address"].lower()]
            t0_topic = lg["topics"][0].lower()
            data = lg["data"].lower()[2:]
            words = [data[i : i + 64] for i in range(0, len(data), 64)]
            eid = f"{blk['chain_id']}:{bh}:{lg['transaction_hash'].lower()}:{lg['log_index']}:{schema_version}"
            agg = get_agg(addr)

            if t0_topic == TOPIC_V2_SWAP:
                a0in, a1in, a0out, a1out = [u256(w) for w in words]
                if a0in > 0:
                    tin, tout, ain, aout = t0, t1, a0in, a1out
                    agg["vol0"] += ain
                    agg["vol1"] += aout
                else:
                    tin, tout, ain, aout = t1, t0, a1in, a0out
                    agg["vol1"] += ain
                    agg["vol0"] += aout
                agg["swap_count"] += 1
                swaps.append(
                    {
                        "event_id": eid,
                        "token_in_symbol": tin["symbol"],
                        "amount_in_raw": str(ain),
                        "amount_in_decimal": fmt_units(ain, tin["decimals"]),
                        "token_out_symbol": tout["symbol"],
                        "amount_out_raw": str(aout),
                        "amount_out_decimal": fmt_units(aout, tout["decimals"]),
                        "finality_status": finality(bn),
                    }
                )
            elif t0_topic == TOPIC_V3_SWAP:
                a0, a1 = i256(words[0]), i256(words[1])
                if a0 > 0:
                    tin, tout, ain, aout = t0, t1, a0, abs(a1)
                    agg["vol0"] += ain
                    agg["vol1"] += aout
                else:
                    tin, tout, ain, aout = t1, t0, a1, abs(a0)
                    agg["vol1"] += ain
                    agg["vol0"] += aout
                agg["swap_count"] += 1
                swaps.append(
                    {
                        "event_id": eid,
                        "token_in_symbol": tin["symbol"],
                        "amount_in_raw": str(ain),
                        "amount_in_decimal": fmt_units(ain, tin["decimals"]),
                        "token_out_symbol": tout["symbol"],
                        "amount_out_raw": str(aout),
                        "amount_out_decimal": fmt_units(aout, tout["decimals"]),
                        "finality_status": finality(bn),
                    }
                )
            elif t0_topic in (TOPIC_V2_MINT, TOPIC_V2_BURN):
                a0, a1 = u256(words[0]), u256(words[1])
                action = "MINT" if t0_topic == TOPIC_V2_MINT else "BURN"
                if action == "MINT":
                    agg["mint_count"] += 1
                    agg["liq0"] += a0
                    agg["liq1"] += a1
                else:
                    agg["burn_count"] += 1
                    agg["liq0"] -= a0
                    agg["liq1"] -= a1
                liqs.append(
                    {
                        "event_id": eid,
                        "action": action,
                        "amount0_raw": str(a0),
                        "amount0_decimal": fmt_units(a0, t0["decimals"]),
                        "amount1_raw": str(a1),
                        "amount1_decimal": fmt_units(a1, t1["decimals"]),
                        "finality_status": finality(bn),
                    }
                )
            elif t0_topic in (TOPIC_V3_MINT, TOPIC_V3_BURN):
                if t0_topic == TOPIC_V3_MINT:
                    a0, a1 = u256(words[2]), u256(words[3])
                    action = "MINT"
                    agg["mint_count"] += 1
                    agg["liq0"] += a0
                    agg["liq1"] += a1
                else:
                    a0, a1 = u256(words[1]), u256(words[2])
                    action = "BURN"
                    agg["burn_count"] += 1
                    agg["liq0"] -= a0
                    agg["liq1"] -= a1
                liqs.append(
                    {
                        "event_id": eid,
                        "action": action,
                        "amount0_raw": str(a0),
                        "amount0_decimal": fmt_units(a0, t0["decimals"]),
                        "amount1_raw": str(a1),
                        "amount1_decimal": fmt_units(a1, t1["decimals"]),
                        "finality_status": finality(bn),
                    }
                )

    agg_out = {
        k: {
            "swap_count": v["swap_count"],
            "mint_count": v["mint_count"],
            "burn_count": v["burn_count"],
            "token0_volume_raw": str(v["vol0"]),
            "token1_volume_raw": str(v["vol1"]),
            "token0_net_liquidity_raw": str(v["liq0"]),
            "token1_net_liquidity_raw": str(v["liq1"]),
        }
        for k, v in aggs.items()
    }
    return {
        "canonical_head_number": head,
        "canonical_swaps": swaps,
        "canonical_liquidity_events": liqs,
        "pool_aggregates": agg_out,
    }


def compare_reports(oracle: Dict[str, Any], actual: Dict[str, Any]) -> Tuple[bool, List[str]]:
    diffs: List[str] = []
    if actual["checkpoint"]["last_block_number"] != oracle["canonical_head_number"]:
        diffs.append(
            f"head block mismatch: actual={actual['checkpoint']['last_block_number']} oracle={oracle['canonical_head_number']}"
        )

    act_swaps = actual["canonical_swaps"]
    ora_swaps = oracle["canonical_swaps"]
    if len(act_swaps) != len(ora_swaps):
        diffs.append(f"swap count mismatch: actual={len(act_swaps)} oracle={len(ora_swaps)}")
    else:
        for i, (a, o) in enumerate(zip(act_swaps, ora_swaps)):
            for field in ("event_id", "token_in_symbol", "amount_in_raw", "amount_in_decimal", "token_out_symbol", "amount_out_raw", "amount_out_decimal"):
                if a[field] != o[field]:
                    diffs.append(f"swap[{i}].{field}: actual={a[field]} oracle={o[field]}")
            if a["provenance"]["finality_status"] != o["finality_status"]:
                diffs.append(f"swap[{i}].finality: actual={a['provenance']['finality_status']} oracle={o['finality_status']}")

    act_liqs = actual["canonical_liquidity_events"]
    ora_liqs = oracle["canonical_liquidity_events"]
    if len(act_liqs) != len(ora_liqs):
        diffs.append(f"liquidity count mismatch: actual={len(act_liqs)} oracle={len(ora_liqs)}")
    else:
        for i, (a, o) in enumerate(zip(act_liqs, ora_liqs)):
            for field in ("event_id", "action", "amount0_raw", "amount0_decimal", "amount1_raw", "amount1_decimal"):
                if a[field] != o[field]:
                    diffs.append(f"liq[{i}].{field}: actual={a[field]} oracle={o[field]}")
            if a["provenance"]["finality_status"] != o["finality_status"]:
                diffs.append(f"liq[{i}].finality: actual={a['provenance']['finality_status']} oracle={o['finality_status']}")

    for pool_addr, o_agg in oracle["pool_aggregates"].items():
        a_agg = actual["pool_aggregates"].get(pool_addr)
        if a_agg is None:
            diffs.append(f"missing pool aggregate {pool_addr}")
            continue
        for field, val in o_agg.items():
            if a_agg.get(field) != val:
                diffs.append(f"pool[{pool_addr}].{field}: actual={a_agg.get(field)} oracle={val}")

    return len(diffs) == 0, diffs


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent Python reference oracle comparator")
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--actual", required=True)
    parser.add_argument("--expected", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    with open(args.fixture, encoding="utf-8") as f:
        fixture = json.load(f)
    with open(args.actual, encoding="utf-8") as f:
        actual = json.load(f)
    with open(args.expected, encoding="utf-8") as f:
        expected = json.load(f)

    oracle = run_oracle(fixture)
    ok_actual, diffs_actual = compare_reports(oracle, actual)

    # Also cross-check oracle against hand-calculated expected_reference.json
    diffs_expected: List[str] = []
    if len(oracle["canonical_swaps"]) != len(expected["canonical_swaps"]):
        diffs_expected.append("oracle vs expected swap count mismatch")
    for p, agg in expected["pool_aggregates"].items():
        if oracle["pool_aggregates"].get(p) != agg:
            diffs_expected.append(f"oracle vs expected aggregate mismatch for {p}")

    passed = ok_actual and len(diffs_expected) == 0
    result = {
        "oracle_implementation": "python3-stdlib-independent-decoder",
        "tolerance": "0 (exact integer and fixed-point decimal string equality)",
        "passed": passed,
        "swaps_verified": len(oracle["canonical_swaps"]),
        "liquidity_events_verified": len(oracle["canonical_liquidity_events"]),
        "pools_verified": len(oracle["pool_aggregates"]),
        "diffs_actual_vs_oracle": diffs_actual,
        "diffs_oracle_vs_expected": diffs_expected,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
        f.write("\n")

    if not passed:
        print(f"ORACLE VERIFICATION FAILED: {result}", file=sys.stderr)
        return 1
    print(
        f"Oracle verification PASSED (0 discrepancies): "
        f"{result['swaps_verified']} swaps, {result['liquidity_events_verified']} liquidity events, {result['pools_verified']} pools."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
