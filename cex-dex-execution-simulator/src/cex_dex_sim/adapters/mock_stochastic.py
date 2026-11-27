"""Fixed-seed stochastic scenario generator for latency, gas, and reorg sensitivity analysis.

All randomness flows exclusively through a local `random.Random(seed)` instance so
repeated runs with identical inputs and seed produce bit-for-bit matching logical outputs.
"""

from __future__ import annotations

import copy
import random
from typing import Any, Dict, List

from cex_dex_sim.adapters.file_adapter import LoadedScenario
from cex_dex_sim.domain.models import SimulationConfig
from cex_dex_sim.engine.simulator import ExecutionSimulator


def run_stochastic_sensitivity(
    scenario: LoadedScenario,
    config: SimulationConfig,
    *,
    config_sha256: str = "",
) -> Dict[str, Any]:
    """Run seeded Monte Carlo perturbations over latency, gas multiplier, inclusion delay, and reorgs."""
    stoch = config.stochastic or {}
    num_trials = int(stoch.get("num_trials", 10))
    cex_lat_lo, cex_lat_hi = stoch.get("cex_latency_ms_range", [15, 100])
    inc_lo, inc_hi = stoch.get("dex_inclusion_blocks_range", [1, 3])
    gas_lo, gas_hi = stoch.get("gas_multiplier_bps_range", [9000, 16000])
    reorg_prob = float(stoch.get("reorg_probability", 0.15))

    rng = random.Random(config.seed)
    sim = ExecutionSimulator(config, scenario.tokens, config_sha256=config_sha256)

    trial_rows: List[Dict[str, Any]] = []
    for trial_idx in range(num_trials):
        perturbed_events = copy.deepcopy(scenario.events)
        cex_latency = rng.randint(int(cex_lat_lo), int(cex_lat_hi))
        inc_blocks = rng.randint(int(inc_lo), int(inc_hi))
        gas_mult_bps = rng.randint(int(gas_lo), int(gas_hi))
        reorg_hit = rng.random() < reorg_prob

        for ev in perturbed_events:
            if ev.get("event_type") == "gas_update":
                base_gas = int(ev["payload"]["gas_price_wei"])
                ev["payload"]["gas_price_wei"] = (base_gas * gas_mult_bps) // 10_000
            elif ev.get("event_type") == "intent":
                ev["payload"]["cex_latency_ms"] = cex_latency
                ev["payload"]["dex_inclusion_delay_blocks"] = inc_blocks
                if reorg_hit:
                    ev["payload"]["force_dex_reorg"] = True
                    ev["payload"]["reorg_recovery_blocks"] = 1

        res = sim.run_scenario(
            scenario_id=f"{scenario.scenario_id}:trial-{trial_idx:03d}",
            initial_balances=scenario.initial_balances,
            raw_events=perturbed_events,
            simulation_end_ms=scenario.simulation_end_ms,
        )
        s = res.summary
        trial_rows.append(
            {
                "trial": trial_idx,
                "cex_latency_ms": cex_latency,
                "dex_inclusion_delay_blocks": inc_blocks,
                "gas_multiplier_bps": gas_mult_bps,
                "reorg_triggered": reorg_hit,
                "reconciled_intents": s["reconciled_intents"],
                "unresolved_intents": s["unresolved_intents"],
                "avg_settlement_delay_ms": s["avg_settlement_delay_ms"],
                "total_gas_quote_atomic": s["total_gas_quote_atomic"],
                "total_net_quote_pnl_atomic": s["total_net_quote_pnl_atomic"],
                "total_net_execution_shortfall_quote_atomic": s["total_net_execution_shortfall_quote_atomic"],
                "peak_unhedged_abs_atomic": s["inventory_exposure"]["peak_unhedged_abs_atomic"],
            }
        )

    pnls = [r["total_net_quote_pnl_atomic"] for r in trial_rows]
    delays = [r["avg_settlement_delay_ms"] for r in trial_rows]
    gases = [r["total_gas_quote_atomic"] for r in trial_rows]
    reorg_count = sum(1 for r in trial_rows if r["reorg_triggered"])

    return {
        "schema_version": config.schema_version,
        "base_scenario_id": scenario.scenario_id,
        "config_id": config.config_id,
        "seed": config.seed,
        "num_trials": num_trials,
        "aggregate": {
            "reorg_trials": reorg_count,
            "mean_settlement_delay_ms": sum(delays) // len(delays) if delays else 0,
            "max_settlement_delay_ms": max(delays) if delays else 0,
            "mean_gas_quote_atomic": sum(gases) // len(gases) if gases else 0,
            "min_net_quote_pnl_atomic": min(pnls) if pnls else 0,
            "max_net_quote_pnl_atomic": max(pnls) if pnls else 0,
            "mean_net_quote_pnl_atomic": sum(pnls) // len(pnls) if pnls else 0,
        },
        "trials": trial_rows,
    }
