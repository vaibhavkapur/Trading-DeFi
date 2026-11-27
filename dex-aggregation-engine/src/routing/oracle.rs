use crate::adapters::AdapterRegistry;
use crate::domain::{EngineConfig, MarketState, SwapRequest};
use crate::error::{DexError, Result};
use crate::math::amm::BPS_DENOMINATOR;
use crate::math::U256;
use crate::routing::{
    discover_simple_paths, evaluate_split_allocation, filter_eligible_pools, EvaluatedPlan,
    RoutePath, Router, RoutingDiagnostics,
};
use serde::{Deserialize, Serialize};
use std::collections::HashSet;

/// Exhaustive ground-truth oracle for small graphs.
/// Enumerates ALL simple paths up to `max_hops` and ALL integer split compositions across up to `max_splits` paths.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OracleSummary {
    pub paths_enumerated: usize,
    pub allocations_evaluated: usize,
    pub best_plan_key: String,
    pub best_gross_amount_out: u128,
    pub best_gas_cost_out_units: u128,
    pub best_net_amount_out: u128,
    pub best_total_gas_units: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OracleComparison {
    pub router_quote_id: String,
    pub router_net_amount_out: u128,
    pub oracle_net_amount_out: u128,
    pub net_out_shortfall_units: u128,
    pub net_out_shortfall_bps: u32,
    pub tolerance_bps: u32,
    pub within_tolerance: bool,
    pub oracle_summary: OracleSummary,
}

pub const ORACLE_MAX_PATHS: usize = 16;

pub fn solve_exhaustive_oracle(
    market: &MarketState,
    request: &SwapRequest,
    config: &EngineConfig,
) -> Result<OracleSummary> {
    config.validate()?;
    let known_tokens: HashSet<String> = market.tokens.keys().cloned().collect();
    crate::domain::validate_request(request, &known_tokens)?;

    let token_out = market.tokens.get(&request.token_out).ok_or_else(|| {
        DexError::validation(
            "UNKNOWN_TOKEN_OUT",
            format!("unknown token_out '{}'", request.token_out),
        )
    })?;

    let mut diag = RoutingDiagnostics::default();
    let eligible = filter_eligible_pools(market, config, &mut diag);
    let paths = discover_simple_paths(&eligible, &request.token_in, &request.token_out, config.max_hops);
    if paths.is_empty() {
        return Err(DexError::NoViableRoute {
            token_in: request.token_in.clone(),
            token_out: request.token_out.clone(),
            reason: "oracle found zero simple paths".into(),
        });
    }
    if paths.len() > ORACLE_MAX_PATHS {
        return Err(DexError::validation(
            "ORACLE_GRAPH_TOO_LARGE",
            format!(
                "exhaustive oracle supports at most {ORACLE_MAX_PATHS} simple paths, got {}",
                paths.len()
            ),
        ));
    }

    let adapters = AdapterRegistry::default();
    let gran = config.split_granularity;
    let max_k = config.max_splits.min(paths.len());
    let mut best: Option<EvaluatedPlan> = None;
    let mut evaluated = 0usize;

    // Enumerate every subset of size k (1..=max_k) and every positive integer composition of `gran` into k parts.
    for k in 1..=max_k {
        let mut subset = Vec::with_capacity(k);
        enumerate_subsets(0, paths.len(), k, &mut subset, &mut |chosen_paths| {
            let mut weights = Vec::with_capacity(k);
            enumerate_compositions(gran, k, &mut weights, &mut |parts| {
                let alloc: Vec<(usize, usize)> = chosen_paths
                    .iter()
                    .copied()
                    .zip(parts.iter().copied())
                    .collect();
                evaluated += 1;
                if let Ok(plan) = evaluate_split_allocation(
                    &adapters,
                    &eligible,
                    &paths,
                    &alloc,
                    gran,
                    request.amount_in,
                    &request.gas_quote,
                    token_out.decimals,
                    config.allow_partial_fill,
                ) {
                    if best
                        .as_ref()
                        .map_or(true, |cur| plan.is_strictly_better_than(cur))
                    {
                        best = Some(plan);
                    }
                }
            });
        });
    }

    let best_plan = best.ok_or_else(|| DexError::NoViableRoute {
        token_in: request.token_in.clone(),
        token_out: request.token_out.clone(),
        reason: "oracle found no executable allocation".into(),
    })?;

    Ok(OracleSummary {
        paths_enumerated: paths.len(),
        allocations_evaluated: evaluated,
        best_plan_key: best_plan.plan_key,
        best_gross_amount_out: best_plan.gross_amount_out,
        best_gas_cost_out_units: best_plan.gas_cost_out_units,
        best_net_amount_out: best_plan.net_amount_out,
        best_total_gas_units: best_plan.total_gas_units,
    })
}

pub fn compare_router_to_oracle(
    market: &MarketState,
    request: &SwapRequest,
    config: &EngineConfig,
    tolerance_bps: u32,
) -> Result<OracleComparison> {
    let router = Router::new();
    let quote = router.quote(market, request, config)?;
    let oracle_summary = solve_exhaustive_oracle(market, request, config)?;

    let shortfall = oracle_summary
        .best_net_amount_out
        .saturating_sub(quote.net_amount_out);
    let shortfall_bps = if oracle_summary.best_net_amount_out == 0 || shortfall == 0 {
        0
    } else {
        U256::mul_div_ceil(
            U256::from_u128(shortfall),
            U256::from_u128(BPS_DENOMINATOR),
            U256::from_u128(oracle_summary.best_net_amount_out),
        )
        .and_then(|v| v.try_into_u128())
        .unwrap_or(BPS_DENOMINATOR)
        .min(BPS_DENOMINATOR) as u32
    };

    Ok(OracleComparison {
        router_quote_id: quote.quote_id,
        router_net_amount_out: quote.net_amount_out,
        oracle_net_amount_out: oracle_summary.best_net_amount_out,
        net_out_shortfall_units: shortfall,
        net_out_shortfall_bps: shortfall_bps,
        tolerance_bps,
        within_tolerance: shortfall_bps <= tolerance_bps,
        oracle_summary,
    })
}

fn enumerate_subsets<F: FnMut(&[usize])>(
    start: usize,
    n: usize,
    k: usize,
    current: &mut Vec<usize>,
    cb: &mut F,
) {
    if current.len() == k {
        cb(current);
        return;
    }
    let remaining_needed = k - current.len();
    for i in start..=(n - remaining_needed) {
        current.push(i);
        enumerate_subsets(i + 1, n, k, current, cb);
        current.pop();
    }
}

fn enumerate_compositions<F: FnMut(&[usize])>(
    remaining_sum: usize,
    parts_left: usize,
    current: &mut Vec<usize>,
    cb: &mut F,
) {
    if parts_left == 1 {
        if remaining_sum >= 1 {
            current.push(remaining_sum);
            cb(current);
            current.pop();
        }
        return;
    }
    let max_val = remaining_sum - (parts_left - 1);
    for v in 1..=max_val {
        current.push(v);
        enumerate_compositions(remaining_sum - v, parts_left - 1, current, cb);
        current.pop();
    }
}

#[allow(dead_code)]
fn _assert_route_path_imported(_: &RoutePath) {}
