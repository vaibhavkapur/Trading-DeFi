#!/usr/bin/env python3
"""Independent Python arbitrary-precision reference verifier for dex-aggregation-engine.

Cross-checks the Rust binary's quote and execution math on hand_calculated.json and
reference_scenario.json using Python's exact arbitrary-precision integers (zero external deps).
"""

import json
import math
import subprocess
import sys
from pathlib import Path

Q96 = 1 << 96
FEE_DENOM = 1_000_000


def cp_swap(reserve_in: int, reserve_out: int, amount_in: int, fee_ppm: int) -> int:
    amount_in_with_fee = amount_in * (FEE_DENOM - fee_ppm)
    num = amount_in_with_fee * reserve_out
    den = reserve_in * FEE_DENOM + amount_in_with_fee
    return num // den


def cl_swap(state: dict, zero_for_one: bool, amount_in: int, fee_ppm: int) -> tuple[int, int]:
    sqrt_p = int(state["sqrt_price_x96"])
    liq = int(state["active_liquidity"])
    ticks = state["ticks"]
    fee_factor = FEE_DENOM - fee_ppm
    rem = amount_in
    total_out = 0
    crossed = 0

    for _ in range(len(ticks) + 2):
        if rem == 0 or liq == 0:
            break
        if zero_for_one:
            cand = [t for t in reversed(ticks) if int(t["sqrt_price_x96"]) < sqrt_p]
        else:
            cand = [t for t in ticks if int(t["sqrt_price_x96"]) > sqrt_p]
        if not cand:
            break
        nxt = cand[0]
        sqrt_next = int(nxt["sqrt_price_x96"])
        rem_net = (rem * fee_factor) // FEE_DENOM
        if rem_net == 0:
            break

        if zero_for_one:
            diff = sqrt_p - sqrt_next
            num = liq * diff * Q96
            den = sqrt_p * sqrt_next
            dx_max = (num + den - 1) // den
            if rem_net >= dx_max:
                dy = (liq * diff) // Q96
                gross_used = min(rem, (dx_max * FEE_DENOM + fee_factor - 1) // fee_factor)
                rem -= gross_used
                total_out += dy
                sqrt_p = sqrt_next
                crossed += 1
                liq -= int(nxt["liquidity_net"])
            else:
                l_q96 = liq * Q96
                num = l_q96 * sqrt_p
                den = l_q96 + rem_net * sqrt_p
                sqrt_new = (num + den - 1) // den
                sqrt_new = max(sqrt_next, min(sqrt_p, sqrt_new))
                dy = (liq * (sqrt_p - sqrt_new)) // Q96
                total_out += dy
                rem = 0
                sqrt_p = sqrt_new
                break
        else:
            diff = sqrt_next - sqrt_p
            dy_max = (liq * diff + Q96 - 1) // Q96
            if rem_net >= dy_max:
                dx = (liq * diff * Q96) // (sqrt_p * sqrt_next)
                gross_used = min(rem, (dy_max * FEE_DENOM + fee_factor - 1) // fee_factor)
                rem -= gross_used
                total_out += dx
                sqrt_p = sqrt_next
                crossed += 1
                liq += int(nxt["liquidity_net"])
            else:
                sqrt_new = min(sqrt_next, sqrt_p + (rem_net * Q96) // liq)
                dx = (liq * (sqrt_new - sqrt_p) * Q96) // (sqrt_p * sqrt_new)
                total_out += dx
                rem = 0
                sqrt_p = sqrt_new
                break

    assert rem == 0, f"Unfilled concentrated liquidity remainder: {rem}"
    return total_out, crossed


def gas_cost_out(gas_units: int, gq: dict, token_out_decimals: int) -> int:
    num = (
        gas_units
        * int(gq["gas_price_wei"])
        * int(gq["native_token_price_in_out_e18"])
        * (10 ** token_out_decimals)
    )
    den = (10 ** int(gq["native_token_decimals"])) * (10 ** 18)
    return (num + den - 1) // den


def verify_fixture_against_report(fixture_path: Path, report_path: Path) -> None:
    fixture = json.loads(fixture_path.read_text())
    report = json.loads(report_path.read_text())
    quote = report["quote"]

    tokens = {t["id"]: t for t in fixture["tokens"]}
    pools = {p["id"]: json.loads(json.dumps(p)) for p in fixture["pools"]}
    token_out_dec = tokens[fixture["request"]["token_out"]]["decimals"]

    recomputed_gross = 0
    recomputed_swap_gas = 0
    for leg in quote["legs"]:
        cur_in = int(leg["amount_in"])
        for hop in leg["hops"]:
            pool = pools[hop["pool_id"]]
            zero_for_one = pool["token0"] == hop["token_in"] and pool["token1"] == hop["token_out"]
            assert zero_for_one or (
                pool["token1"] == hop["token_in"] and pool["token0"] == hop["token_out"]
            )
            state = pool["state"]
            if state["kind"] == "constant_product":
                r_in = int(state["reserve0"] if zero_for_one else state["reserve1"])
                r_out = int(state["reserve1"] if zero_for_one else state["reserve0"])
                out = cp_swap(r_in, r_out, cur_in, int(pool["fee_ppm"]))
                if zero_for_one:
                    state["reserve0"] = r_in + cur_in
                    state["reserve1"] = r_out - out
                else:
                    state["reserve1"] = r_in + cur_in
                    state["reserve0"] = r_out - out
                hop_gas = int(pool["gas_estimate"])
            elif state["kind"] == "concentrated_liquidity":
                out, crossed = cl_swap(state, zero_for_one, cur_in, int(pool["fee_ppm"]))
                assert crossed == int(hop["ticks_crossed"]), (
                    f"tick cross mismatch on {hop['pool_id']}: py={crossed} rust={hop['ticks_crossed']}"
                )
                hop_gas = int(pool["gas_estimate"]) + crossed * int(
                    state.get("gas_per_tick_cross", 30_000)
                )
            else:
                raise ValueError(f"Unknown pool kind: {state['kind']}")

            assert out == int(hop["amount_out"]), (
                f"Hop output mismatch on {hop['pool_id']}: py={out} vs rust={hop['amount_out']}"
            )
            assert hop_gas == int(hop["gas_used"]), (
                f"Hop gas mismatch on {hop['pool_id']}: py={hop_gas} vs rust={hop['gas_used']}"
            )
            cur_in = out
            recomputed_swap_gas += hop_gas
        assert cur_in == int(leg["amount_out"])
        recomputed_gross += cur_in

    split_overhead = max(0, len(quote["legs"]) - 1) * 6_500
    total_gas = int(fixture["request"]["gas_quote"]["base_tx_gas"]) + recomputed_swap_gas + split_overhead
    recomputed_gas_cost = gas_cost_out(total_gas, fixture["request"]["gas_quote"], token_out_dec)
    recomputed_net = max(0, recomputed_gross - recomputed_gas_cost)

    assert recomputed_gross == int(quote["gross_amount_out"]), (
        f"gross mismatch: py={recomputed_gross} rust={quote['gross_amount_out']}"
    )
    assert total_gas == int(quote["gas_summary"]["total_gas_units"]), (
        f"gas units mismatch: py={total_gas} rust={quote['gas_summary']['total_gas_units']}"
    )
    assert recomputed_gas_cost == int(quote["gas_cost_out_units"]), (
        f"gas cost mismatch: py={recomputed_gas_cost} rust={quote['gas_cost_out_units']}"
    )
    assert recomputed_net == int(quote["net_amount_out"]), (
        f"net mismatch: py={recomputed_net} rust={quote['net_amount_out']}"
    )
    print(
        f"[OK] {fixture_path.name}: exact 0-wei match across {len(quote['legs'])} leg(s) "
        f"(gross={recomputed_gross}, gas_cost={recomputed_gas_cost}, net={recomputed_net})"
    )


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    pairs = [
        (root / "data/fixtures/hand_calculated.json", root / "reports/hand_calculated_sim.json"),
        (root / "data/fixtures/reference_scenario.json", root / "reports/reference_scenario_sim.json"),
        (root / "data/fixtures/small_graph_oracle.json", root / "reports/small_graph_oracle_sim.json"),
        (root / "data/fixtures/decimal_mismatch.json", root / "reports/decimal_mismatch_sim.json"),
    ]
    for fix, rep in pairs:
        if not rep.exists():
            print(f"[MISSING] {rep} — run scripts/run_demo.sh first", file=sys.stderr)
            return 1
        verify_fixture_against_report(fix, rep)
    print("All independent Python arbitrary-precision cross-checks passed with 0-wei deviation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
