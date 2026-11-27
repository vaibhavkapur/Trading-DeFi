pub mod oracle;

use crate::adapters::AdapterRegistry;
use crate::domain::{
    ChainState, EngineConfig, GasQuote, MarketState, PoolSnapshot, PoolState, SwapRequest,
    SUPPORTED_SCHEMA_VERSION,
};
use crate::error::{DexError, Result};
use crate::math::amm::{apply_slippage_guard, compute_price_impact_bps, gas_cost_in_token_out};
use crate::math::U256;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub struct HopPlan {
    pub pool_id: String,
    pub token_in: String,
    pub token_out: String,
}

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub struct RoutePath {
    pub hops: Vec<HopPlan>,
}

impl RoutePath {
    pub fn canonical_key(&self) -> String {
        self.hops
            .iter()
            .map(|h| format!("{}({}->{})", h.pool_id, h.token_in, h.token_out))
            .collect::<Vec<_>>()
            .join("|")
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct HopQuote {
    pub pool_id: String,
    pub venue: String,
    pub pool_kind: String,
    pub token_in: String,
    pub token_out: String,
    pub amount_in: u128,
    pub amount_out: u128,
    pub fee_amount: u128,
    pub spot_amount_out: u128,
    pub price_impact_bps: u32,
    pub gas_used: u64,
    pub ticks_crossed: u32,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LegQuote {
    pub weight_bps: u32,
    pub amount_in: u128,
    pub amount_out: u128,
    pub spot_amount_out: u128,
    pub price_impact_bps: u32,
    pub gas_used: u64,
    pub hops: Vec<HopQuote>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GasSummary {
    pub base_tx_gas: u64,
    pub swap_gas: u64,
    pub total_gas_units: u64,
    pub gas_price_wei: u128,
    pub gas_cost_native_wei: String,
    pub gas_cost_out_units: u128,
    pub native_token_decimals: u8,
    pub native_token_price_in_out_e18: u128,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiagnosticEvent {
    pub code: String,
    pub pool_id: Option<String>,
    pub message: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct RoutingDiagnostics {
    pub pools_total: usize,
    pub pools_eligible: usize,
    pub pools_skipped_stale: usize,
    pub pools_skipped_finality: usize,
    pub pools_skipped_depleted: usize,
    pub candidate_paths_discovered: usize,
    pub candidate_paths_quoted: usize,
    pub candidate_paths_failed: usize,
    pub split_plans_evaluated: usize,
    pub events: Vec<DiagnosticEvent>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RouteQuote {
    pub schema_version: String,
    pub quote_id: String,
    pub request_id: String,
    pub token_in: String,
    pub token_out: String,
    pub token_in_decimals: u8,
    pub token_out_decimals: u8,
    pub amount_in: u128,
    pub gross_amount_out: u128,
    pub gas_cost_out_units: u128,
    pub net_amount_out: u128,
    pub min_amount_out: u128,
    pub spot_amount_out: u128,
    pub price_impact_bps: u32,
    pub gas_summary: GasSummary,
    pub quoted_at_ms: u64,
    pub quoted_at_block: u64,
    pub valid_until_ms: u64,
    pub valid_until_block: u64,
    pub legs: Vec<LegQuote>,
    pub diagnostics: RoutingDiagnostics,
    pub pool_state_checksum: String,
}

/// Validates whether a pool snapshot meets finality and staleness bounds against `chain_state`.
pub fn check_pool_freshness_and_finality(
    pool: &PoolSnapshot,
    chain_state: &ChainState,
    config: &EngineConfig,
) -> Result<()> {
    if pool.finality < config.min_finality {
        return Err(DexError::InsufficientFinality {
            pool_id: pool.id.clone(),
            actual: pool.finality.to_string(),
            required: config.min_finality.to_string(),
        });
    }
    if pool.updated_at_ms > chain_state.timestamp_ms {
        return Err(DexError::StalePool {
            pool_id: pool.id.clone(),
            reason: format!(
                "pool timestamp {} is ahead of chain timestamp {}",
                pool.updated_at_ms, chain_state.timestamp_ms
            ),
        });
    }
    let age_ms = chain_state.timestamp_ms - pool.updated_at_ms;
    if age_ms > config.max_staleness_ms {
        return Err(DexError::StalePool {
            pool_id: pool.id.clone(),
            reason: format!(
                "age {age_ms}ms exceeds max_staleness_ms {}ms",
                config.max_staleness_ms
            ),
        });
    }
    if pool.updated_at_block > chain_state.block_number {
        return Err(DexError::StalePool {
            pool_id: pool.id.clone(),
            reason: format!(
                "pool block {} is ahead of chain block {}",
                pool.updated_at_block, chain_state.block_number
            ),
        });
    }
    let block_lag = chain_state.block_number - pool.updated_at_block;
    if block_lag > config.max_block_lag {
        return Err(DexError::StalePool {
            pool_id: pool.id.clone(),
            reason: format!(
                "block lag {block_lag} exceeds max_block_lag {}",
                config.max_block_lag
            ),
        });
    }
    Ok(())
}

pub fn is_pool_depleted(pool: &PoolSnapshot) -> bool {
    match &pool.state {
        PoolState::ConstantProduct(cp) => cp.reserve0 == 0 || cp.reserve1 == 0,
        PoolState::ConcentratedLiquidity(cl) => {
            cl.active_liquidity == 0 || cl.sqrt_price_x96.is_zero()
        }
    }
}

/// Filters market pools by finality, staleness, and non-zero liquidity, recording diagnostics.
pub fn filter_eligible_pools(
    market: &MarketState,
    config: &EngineConfig,
    diagnostics: &mut RoutingDiagnostics,
) -> BTreeMap<String, PoolSnapshot> {
    diagnostics.pools_total = market.pools.len();
    let mut eligible = BTreeMap::new();
    for (id, pool) in &market.pools {
        if let Err(err) = check_pool_freshness_and_finality(pool, &market.chain_state, config) {
            match err {
                DexError::InsufficientFinality { .. } => {
                    diagnostics.pools_skipped_finality += 1;
                    diagnostics.events.push(DiagnosticEvent {
                        code: "POOL_SKIPPED_FINALITY".into(),
                        pool_id: Some(id.clone()),
                        message: err.to_string(),
                    });
                }
                DexError::StalePool { .. } => {
                    diagnostics.pools_skipped_stale += 1;
                    diagnostics.events.push(DiagnosticEvent {
                        code: "POOL_SKIPPED_STALE".into(),
                        pool_id: Some(id.clone()),
                        message: err.to_string(),
                    });
                }
                _ => {}
            }
            continue;
        }
        if is_pool_depleted(pool) {
            diagnostics.pools_skipped_depleted += 1;
            diagnostics.events.push(DiagnosticEvent {
                code: "POOL_SKIPPED_DEPLETED".into(),
                pool_id: Some(id.clone()),
                message: format!("pool '{id}' has zero active liquidity/reserves"),
            });
            continue;
        }
        eligible.insert(id.clone(), pool.clone());
    }
    diagnostics.pools_eligible = eligible.len();
    eligible
}

/// Bounded DFS search discovering all simple paths (no token cycles, no repeated pools) up to `max_hops`.
pub fn discover_simple_paths(
    pools: &BTreeMap<String, PoolSnapshot>,
    token_in: &str,
    token_out: &str,
    max_hops: usize,
) -> Vec<RoutePath> {
    let mut adj: BTreeMap<String, Vec<(&String, &PoolSnapshot)>> = BTreeMap::new();
    for (id, pool) in pools {
        adj.entry(pool.token0.clone()).or_default().push((id, pool));
        adj.entry(pool.token1.clone()).or_default().push((id, pool));
    }

    let mut visited_tokens = HashSet::new();
    let mut used_pools = HashSet::new();
    let mut current_hops = Vec::new();
    let mut results = Vec::new();

    visited_tokens.insert(token_in.to_string());
    dfs_paths(
        &adj,
        token_in,
        token_out,
        max_hops,
        &mut visited_tokens,
        &mut used_pools,
        &mut current_hops,
        &mut results,
    );

    results.sort_by(|a, b| a.canonical_key().cmp(&b.canonical_key()));
    results
}

#[allow(clippy::too_many_arguments)]
fn dfs_paths(
    adj: &BTreeMap<String, Vec<(&String, &PoolSnapshot)>>,
    current: &str,
    target: &str,
    remaining_hops: usize,
    visited_tokens: &mut HashSet<String>,
    used_pools: &mut HashSet<String>,
    current_hops: &mut Vec<HopPlan>,
    results: &mut Vec<RoutePath>,
) {
    if current == target && !current_hops.is_empty() {
        results.push(RoutePath {
            hops: current_hops.clone(),
        });
        return;
    }
    if remaining_hops == 0 {
        return;
    }
    let Some(edges) = adj.get(current) else {
        return;
    };
    for (pool_id, pool) in edges {
        if used_pools.contains(*pool_id) {
            continue;
        }
        let Some(next_token) = pool.other_token(current) else {
            continue;
        };
        if visited_tokens.contains(next_token) {
            continue;
        }
        visited_tokens.insert(next_token.to_string());
        used_pools.insert((*pool_id).clone());
        current_hops.push(HopPlan {
            pool_id: (*pool_id).clone(),
            token_in: current.to_string(),
            token_out: next_token.to_string(),
        });

        dfs_paths(
            adj,
            next_token,
            target,
            remaining_hops - 1,
            visited_tokens,
            used_pools,
            current_hops,
            results,
        );

        current_hops.pop();
        used_pools.remove(*pool_id);
        visited_tokens.remove(next_token);
    }
}

/// Evaluates a single path sequentially against mutable `working_pools`, updating pool states on success.
pub fn evaluate_path_on_state(
    adapters: &AdapterRegistry,
    working_pools: &mut BTreeMap<String, PoolSnapshot>,
    path: &RoutePath,
    amount_in: u128,
    weight_bps: u32,
    allow_partial_fill: bool,
) -> Result<LegQuote> {
    let mut current_amount = amount_in;
    let mut hop_quotes = Vec::with_capacity(path.hops.len());
    let mut leg_gas: u64 = 0;

    // Track cumulative spot output across hops using exact ratio chaining:
    // hop0 produces spot0; subsequent hop i multiplies by (spot_i / current_amount).
    let mut cumulative_spot_out: Option<u128> = None;

    for hop in &path.hops {
        let pool = working_pools
            .get(&hop.pool_id)
            .ok_or_else(|| {
                DexError::validation(
                    "MISSING_POOL",
                    format!("pool '{}' not found in working state", hop.pool_id),
                )
            })?
            .clone();

        let quote = adapters.quote_and_transition(
            &pool,
            &hop.token_in,
            &hop.token_out,
            current_amount,
            allow_partial_fill,
        )?;

        let hop_impact_bps = compute_price_impact_bps(quote.spot_amount_out, quote.amount_out);
        cumulative_spot_out = match cumulative_spot_out {
            None => Some(quote.spot_amount_out),
            Some(prev_spot) => {
                if current_amount == 0 {
                    Some(0)
                } else {
                    let chained = U256::mul_div_floor(
                        U256::from_u128(prev_spot),
                        U256::from_u128(quote.spot_amount_out),
                        U256::from_u128(current_amount),
                    )
                    .and_then(|v| v.try_into_u128())
                    .unwrap_or(u128::MAX);
                    Some(chained)
                }
            }
        };

        leg_gas = leg_gas.saturating_add(quote.gas_used);
        current_amount = quote.amount_out;
        working_pools.insert(hop.pool_id.clone(), quote.new_pool_snapshot);

        hop_quotes.push(HopQuote {
            pool_id: quote.pool_id,
            venue: quote.venue,
            pool_kind: quote.pool_kind.to_string(),
            token_in: quote.token_in,
            token_out: quote.token_out,
            amount_in: quote.amount_in_consumed,
            amount_out: quote.amount_out,
            fee_amount: quote.fee_amount,
            spot_amount_out: quote.spot_amount_out,
            price_impact_bps: hop_impact_bps,
            gas_used: quote.gas_used,
            ticks_crossed: quote.ticks_crossed,
        });
    }

    let spot_out = cumulative_spot_out.unwrap_or(current_amount);
    let leg_impact = compute_price_impact_bps(spot_out, current_amount);

    Ok(LegQuote {
        weight_bps,
        amount_in,
        amount_out: current_amount,
        spot_amount_out: spot_out,
        price_impact_bps: leg_impact,
        gas_used: leg_gas,
        hops: hop_quotes,
    })
}

/// Internal representation of a evaluated split route plan.
#[derive(Debug, Clone)]
pub struct EvaluatedPlan {
    pub legs: Vec<LegQuote>,
    pub gross_amount_out: u128,
    pub spot_amount_out: u128,
    pub swap_gas: u64,
    pub total_gas_units: u64,
    pub gas_cost_out_units: u128,
    pub net_amount_out: u128,
    pub plan_key: String,
}

impl EvaluatedPlan {
    pub fn is_strictly_better_than(&self, other: &Self) -> bool {
        if self.net_amount_out != other.net_amount_out {
            return self.net_amount_out > other.net_amount_out;
        }
        if self.gross_amount_out != other.gross_amount_out {
            return self.gross_amount_out > other.gross_amount_out;
        }
        if self.total_gas_units != other.total_gas_units {
            return self.total_gas_units < other.total_gas_units;
        }
        self.plan_key < other.plan_key
    }
}

/// Evaluates an arbitrary split allocation `(path_index, chunks)` against cloned pool states.
/// Handles shared pools accurately by mutating the cloned pool map sequentially across legs.
pub fn evaluate_split_allocation(
    adapters: &AdapterRegistry,
    eligible_pools: &BTreeMap<String, PoolSnapshot>,
    paths: &[RoutePath],
    allocation: &[(usize, usize)],
    total_chunks: usize,
    total_amount_in: u128,
    gas_quote: &GasQuote,
    token_out_decimals: u8,
    allow_partial_fill: bool,
) -> Result<EvaluatedPlan> {
    let active: Vec<(usize, usize)> = allocation.iter().copied().filter(|&(_, c)| c > 0).collect();
    if active.is_empty() {
        return Err(DexError::validation(
            "EMPTY_ALLOCATION",
            "split allocation has no positive weights",
        ));
    }
    let sum_chunks: usize = active.iter().map(|(_, c)| *c).sum();
    if sum_chunks != total_chunks {
        return Err(DexError::validation(
            "INVALID_ALLOCATION_SUM",
            format!("allocation sum {sum_chunks} != total_chunks {total_chunks}"),
        ));
    }

    let mut working_pools = eligible_pools.clone();
    let mut legs = Vec::with_capacity(active.len());
    let mut assigned_in: u128 = 0;
    let mut gross_out: u128 = 0;
    let mut spot_out: u128 = 0;
    let mut swap_gas: u64 = 0;

    // Sort active legs canonically by path key so shared-pool evaluation is 100% deterministic.
    let mut sorted_active = active;
    sorted_active.sort_by(|a, b| paths[a.0].canonical_key().cmp(&paths[b.0].canonical_key()));

    let active_len = sorted_active.len();
    for (idx, (path_idx, chunks)) in sorted_active.iter().enumerate() {
        let leg_amount_in = if idx + 1 == active_len {
            total_amount_in.saturating_sub(assigned_in)
        } else {
            (total_amount_in / (total_chunks as u128)).saturating_mul(*chunks as u128)
        };
        if leg_amount_in == 0 {
            return Err(DexError::validation(
                "ZERO_LEG_AMOUNT",
                "split chunk rounded to zero input units",
            ));
        }
        assigned_in = assigned_in.saturating_add(leg_amount_in);
        let weight_bps = ((*chunks as u128 * 10_000) / (total_chunks as u128)) as u32;

        let leg = evaluate_path_on_state(
            adapters,
            &mut working_pools,
            &paths[*path_idx],
            leg_amount_in,
            weight_bps,
            allow_partial_fill,
        )?;
        gross_out = gross_out
            .checked_add(leg.amount_out)
            .ok_or_else(|| DexError::Math("gross_amount_out overflow".into()))?;
        spot_out = spot_out.saturating_add(leg.spot_amount_out);
        swap_gas = swap_gas.saturating_add(leg.gas_used);
        legs.push(leg);
    }

    // Per-leg dispatch overhead for multi-leg splits (6,500 gas per extra split leg beyond the first).
    let split_overhead = (legs.len().saturating_sub(1) as u64).saturating_mul(6_500);
    let total_gas_units = gas_quote
        .base_tx_gas
        .saturating_add(swap_gas)
        .saturating_add(split_overhead);
    let gas_cost_out = gas_cost_in_token_out(total_gas_units, gas_quote, token_out_decimals)?;
    let net_out = gross_out.saturating_sub(gas_cost_out);

    let plan_key = sorted_active
        .iter()
        .map(|(p, c)| format!("{}:{}", paths[*p].canonical_key(), c))
        .collect::<Vec<_>>()
        .join("+");

    Ok(EvaluatedPlan {
        legs,
        gross_amount_out: gross_out,
        spot_amount_out: spot_out,
        swap_gas: swap_gas.saturating_add(split_overhead),
        total_gas_units,
        gas_cost_out_units: gas_cost_out,
        net_amount_out: net_out,
        plan_key,
    })
}

/// Core DEX Aggregation Router: bounded graph search + cost-aware split-route optimization.
#[derive(Debug, Default, Clone)]
pub struct Router {
    adapters: AdapterRegistry,
}

impl Router {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn quote(
        &self,
        market: &MarketState,
        request: &SwapRequest,
        config: &EngineConfig,
    ) -> Result<RouteQuote> {
        config.validate()?;
        let known_tokens: HashSet<String> = market.tokens.keys().cloned().collect();
        crate::domain::validate_request(request, &known_tokens)?;

        let token_in = market.tokens.get(&request.token_in).ok_or_else(|| {
            DexError::validation("UNKNOWN_TOKEN_IN", format!("unknown '{}'", request.token_in))
        })?;
        let token_out = market.tokens.get(&request.token_out).ok_or_else(|| {
            DexError::validation(
                "UNKNOWN_TOKEN_OUT",
                format!("unknown '{}'", request.token_out),
            )
        })?;

        let mut diagnostics = RoutingDiagnostics::default();
        let eligible_pools = filter_eligible_pools(market, config, &mut diagnostics);
        if eligible_pools.is_empty() {
            return Err(DexError::NoViableRoute {
                token_in: request.token_in.clone(),
                token_out: request.token_out.clone(),
                reason: format!(
                    "no eligible pools (total={}, stale={}, finality={}, depleted={})",
                    diagnostics.pools_total,
                    diagnostics.pools_skipped_stale,
                    diagnostics.pools_skipped_finality,
                    diagnostics.pools_skipped_depleted
                ),
            });
        }

        let all_paths = discover_simple_paths(
            &eligible_pools,
            &request.token_in,
            &request.token_out,
            config.max_hops,
        );
        diagnostics.candidate_paths_discovered = all_paths.len();
        if all_paths.is_empty() {
            return Err(DexError::NoViableRoute {
                token_in: request.token_in.clone(),
                token_out: request.token_out.clone(),
                reason: format!(
                    "no path within max_hops={} among {} eligible pools",
                    config.max_hops,
                    eligible_pools.len()
                ),
            });
        }

        // Probe every discovered path at both 100% and 1 chunk (1/split_granularity) so narrow V3 pools
        // that exhaust at 100% still remain eligible candidates for split routing.
        let gran = config.split_granularity;
        let probe_amount = (request.amount_in / (gran as u128)).max(1);

        struct RankedCandidate {
            path: RoutePath,
            probe_out: u128,
            full_plan: Option<EvaluatedPlan>,
        }

        let mut ranked: Vec<RankedCandidate> = Vec::new();
        for path in all_paths {
            let full_res = evaluate_split_allocation(
                &self.adapters,
                &eligible_pools,
                std::slice::from_ref(&path),
                &[(0, gran)],
                gran,
                request.amount_in,
                &request.gas_quote,
                token_out.decimals,
                config.allow_partial_fill,
            );
            let probe_res = evaluate_path_on_state(
                &self.adapters,
                &mut eligible_pools.clone(),
                &path,
                probe_amount,
                (10_000 / gran) as u32,
                config.allow_partial_fill,
            );

            match (full_res, probe_res) {
                (Ok(full_plan), Ok(probe_leg)) => {
                    diagnostics.candidate_paths_quoted += 1;
                    ranked.push(RankedCandidate {
                        path,
                        probe_out: probe_leg.amount_out,
                        full_plan: Some(full_plan),
                    });
                }
                (Ok(full_plan), Err(_)) => {
                    diagnostics.candidate_paths_quoted += 1;
                    ranked.push(RankedCandidate {
                        path,
                        probe_out: full_plan.gross_amount_out / (gran as u128),
                        full_plan: Some(full_plan),
                    });
                }
                (Err(_), Ok(probe_leg)) => {
                    // Path cannot absorb 100% alone (e.g., tight CL range) but works for split chunks.
                    diagnostics.candidate_paths_quoted += 1;
                    ranked.push(RankedCandidate {
                        path,
                        probe_out: probe_leg.amount_out,
                        full_plan: None,
                    });
                }
                (Err(err), Err(_)) => {
                    diagnostics.candidate_paths_failed += 1;
                    diagnostics.events.push(DiagnosticEvent {
                        code: "CANDIDATE_PATH_FAILED".into(),
                        pool_id: None,
                        message: format!("{}: {err}", path.canonical_key()),
                    });
                }
            }
        }

        if ranked.is_empty() {
            return Err(DexError::NoViableRoute {
                token_in: request.token_in.clone(),
                token_out: request.token_out.clone(),
                reason: "all discovered paths failed quoting (depleted or dust output)".into(),
            });
        }

        // Deterministic ranking by marginal probe output descending, then full net output, then key.
        ranked.sort_by(|a, b| {
            b.probe_out
                .cmp(&a.probe_out)
                .then_with(|| {
                    let a_net = a.full_plan.as_ref().map_or(0, |p| p.net_amount_out);
                    let b_net = b.full_plan.as_ref().map_or(0, |p| p.net_amount_out);
                    b_net.cmp(&a_net)
                })
                .then_with(|| a.path.canonical_key().cmp(&b.path.canonical_key()))
        });
        ranked.truncate(config.max_candidate_paths);

        let candidate_paths: Vec<RoutePath> = ranked.iter().map(|r| r.path.clone()).collect();
        let mut best_plan: Option<EvaluatedPlan> = None;

        // Stage 1: Best single-path route.
        for r in &ranked {
            if let Some(plan) = &r.full_plan {
                diagnostics.split_plans_evaluated += 1;
                if best_plan
                    .as_ref()
                    .map_or(true, |cur| plan.is_strictly_better_than(cur))
                {
                    best_plan = Some(plan.clone());
                }
            }
        }

        // Stage 2: Exact 2-way split grid over top candidate paths (if max_splits >= 2 and amount >= gran).
        if config.max_splits >= 2 && candidate_paths.len() >= 2 && request.amount_in >= gran as u128
        {
            let top_k = candidate_paths.len().min(10);
            for i in 0..top_k {
                for j in (i + 1)..top_k {
                    for w in 1..gran {
                        diagnostics.split_plans_evaluated += 1;
                        if let Ok(plan) = evaluate_split_allocation(
                            &self.adapters,
                            &eligible_pools,
                            &candidate_paths,
                            &[(i, w), (j, gran - w)],
                            gran,
                            request.amount_in,
                            &request.gas_quote,
                            token_out.decimals,
                            config.allow_partial_fill,
                        ) {
                            if best_plan
                                .as_ref()
                                .map_or(true, |cur| plan.is_strictly_better_than(cur))
                            {
                                best_plan = Some(plan);
                            }
                        }
                    }
                }
            }
        }

        // Stage 3: Multi-way split (up to max_splits) via greedy marginal-output water-filling
        // + coordinate-ascent chunk transfers on exact mutated pool state.
        if config.max_splits >= 2 && candidate_paths.len() >= 2 && request.amount_in >= gran as u128
        {
            let top_m = candidate_paths.len().min(12);
            let mut weights = vec![0usize; top_m];
            let chunk_size = request.amount_in / (gran as u128);
            let mut state_pools = eligible_pools.clone();
            let mut active_count = 0usize;

            let mut waterfill_ok = true;
            for step in 0..gran {
                let this_chunk = if step + 1 == gran {
                    request.amount_in - chunk_size * (gran as u128 - 1)
                } else {
                    chunk_size
                };

                let mut best_step: Option<(usize, u128, BTreeMap<String, PoolSnapshot>)> = None;
                for idx in 0..top_m {
                    if weights[idx] == 0 && active_count >= config.max_splits {
                        continue;
                    }
                    let mut trial_pools = state_pools.clone();
                    if let Ok(leg) = evaluate_path_on_state(
                        &self.adapters,
                        &mut trial_pools,
                        &candidate_paths[idx],
                        this_chunk,
                        (10_000 / gran) as u32,
                        config.allow_partial_fill,
                    ) {
                        // Penalize activating a brand-new leg by its marginal gas cost in token_out.
                        let extra_gas = if weights[idx] == 0 {
                            leg.gas_used.saturating_add(6_500)
                        } else {
                            0
                        };
                        let gas_pen =
                            gas_cost_in_token_out(extra_gas, &request.gas_quote, token_out.decimals)
                                .unwrap_or(0);
                        let marginal_net = leg.amount_out.saturating_sub(gas_pen);

                        let is_better = match &best_step {
                            None => true,
                            Some((prev_idx, prev_net, _)) => {
                                marginal_net > *prev_net
                                    || (marginal_net == *prev_net && idx < *prev_idx)
                            }
                        };
                        if is_better {
                            best_step = Some((idx, marginal_net, trial_pools));
                        }
                    }
                }

                if let Some((chosen_idx, _, next_pools)) = best_step {
                    if weights[chosen_idx] == 0 {
                        active_count += 1;
                    }
                    weights[chosen_idx] += 1;
                    state_pools = next_pools;
                } else {
                    waterfill_ok = false;
                    break;
                }
            }

            if waterfill_ok {
                let mut current_alloc: Vec<(usize, usize)> = weights
                    .iter()
                    .enumerate()
                    .filter(|(_, &w)| w > 0)
                    .map(|(i, &w)| (i, w))
                    .collect();

                diagnostics.split_plans_evaluated += 1;
                if let Ok(mut cur_plan) = evaluate_split_allocation(
                    &self.adapters,
                    &eligible_pools,
                    &candidate_paths,
                    &current_alloc,
                    gran,
                    request.amount_in,
                    &request.gas_quote,
                    token_out.decimals,
                    config.allow_partial_fill,
                ) {
                    // Local search refinement: shift 1 chunk between candidate paths until local optimum.
                    for _ in 0..(gran * 2) {
                        let mut improved = false;
                        'outer: for from_idx in 0..top_m {
                            if weights[from_idx] == 0 {
                                continue;
                            }
                            for to_idx in 0..top_m {
                                if from_idx == to_idx {
                                    continue;
                                }
                                let next_active = weights
                                    .iter()
                                    .enumerate()
                                    .filter(|&(k, &w)| {
                                        let w_new = if k == from_idx {
                                            w - 1
                                        } else if k == to_idx {
                                            w + 1
                                        } else {
                                            w
                                        };
                                        w_new > 0
                                    })
                                    .count();
                                if next_active > config.max_splits {
                                    continue;
                                }
                                weights[from_idx] -= 1;
                                weights[to_idx] += 1;
                                let trial_alloc: Vec<(usize, usize)> = weights
                                    .iter()
                                    .enumerate()
                                    .filter(|(_, &w)| w > 0)
                                    .map(|(i, &w)| (i, w))
                                    .collect();
                                diagnostics.split_plans_evaluated += 1;
                                if let Ok(trial_plan) = evaluate_split_allocation(
                                    &self.adapters,
                                    &eligible_pools,
                                    &candidate_paths,
                                    &trial_alloc,
                                    gran,
                                    request.amount_in,
                                    &request.gas_quote,
                                    token_out.decimals,
                                    config.allow_partial_fill,
                                ) {
                                    if trial_plan.is_strictly_better_than(&cur_plan) {
                                        cur_plan = trial_plan;
                                        current_alloc = trial_alloc;
                                        improved = true;
                                        break 'outer;
                                    }
                                }
                                weights[to_idx] -= 1;
                                weights[from_idx] += 1;
                            }
                        }
                        if !improved {
                            break;
                        }
                    }

                    let _ = current_alloc;
                    if best_plan
                        .as_ref()
                        .map_or(true, |cur| cur_plan.is_strictly_better_than(cur))
                    {
                        best_plan = Some(cur_plan);
                    }
                }
            }
        }

        let plan = best_plan.ok_or_else(|| DexError::NoViableRoute {
            token_in: request.token_in.clone(),
            token_out: request.token_out.clone(),
            reason: "no complete route allocation succeeded".into(),
        })?;

        let min_amount_out = match request.min_amount_out {
            Some(explicit_min) => {
                if plan.gross_amount_out < explicit_min {
                    return Err(DexError::SlippageExceeded {
                        actual_out: plan.gross_amount_out,
                        min_amount_out: explicit_min,
                    });
                }
                explicit_min
            }
            None => apply_slippage_guard(plan.gross_amount_out, request.max_slippage_bps)?,
        };

        let price_impact_bps = compute_price_impact_bps(plan.spot_amount_out, plan.gross_amount_out);
        let gas_cost_native_wei = U256::from_u64(plan.total_gas_units)
            .checked_mul(U256::from_u128(request.gas_quote.gas_price_wei))?
            .to_dec_string();

        let valid_until_ms = request
            .quote_expiry_ms
            .unwrap_or_else(|| market.chain_state.timestamp_ms.saturating_add(config.quote_ttl_ms));
        let valid_until_block = request.quote_expiry_block.unwrap_or_else(|| {
            market
                .chain_state
                .block_number
                .saturating_add(config.quote_ttl_blocks)
        });

        let pool_state_checksum = market.state_checksum();
        let quote_id = compute_quote_id(
            &request.request_id,
            &pool_state_checksum,
            &plan.plan_key,
            plan.gross_amount_out,
            plan.net_amount_out,
            valid_until_ms,
            valid_until_block,
        );

        Ok(RouteQuote {
            schema_version: SUPPORTED_SCHEMA_VERSION.to_string(),
            quote_id,
            request_id: request.request_id.clone(),
            token_in: token_in.id.clone(),
            token_out: token_out.id.clone(),
            token_in_decimals: token_in.decimals,
            token_out_decimals: token_out.decimals,
            amount_in: request.amount_in,
            gross_amount_out: plan.gross_amount_out,
            gas_cost_out_units: plan.gas_cost_out_units,
            net_amount_out: plan.net_amount_out,
            min_amount_out,
            spot_amount_out: plan.spot_amount_out,
            price_impact_bps,
            gas_summary: GasSummary {
                base_tx_gas: request.gas_quote.base_tx_gas,
                swap_gas: plan.swap_gas,
                total_gas_units: plan.total_gas_units,
                gas_price_wei: request.gas_quote.gas_price_wei,
                gas_cost_native_wei,
                gas_cost_out_units: plan.gas_cost_out_units,
                native_token_decimals: request.gas_quote.native_token_decimals,
                native_token_price_in_out_e18: request.gas_quote.native_token_price_in_out_e18,
            },
            quoted_at_ms: market.chain_state.timestamp_ms,
            quoted_at_block: market.chain_state.block_number,
            valid_until_ms,
            valid_until_block,
            legs: plan.legs,
            diagnostics,
            pool_state_checksum,
        })
    }
}

fn compute_quote_id(
    request_id: &str,
    pool_checksum: &str,
    plan_key: &str,
    gross_out: u128,
    net_out: u128,
    valid_until_ms: u64,
    valid_until_block: u64,
) -> String {
    let mut hasher = Sha256::new();
    hasher.update(request_id.as_bytes());
    hasher.update(b"|");
    hasher.update(pool_checksum.as_bytes());
    hasher.update(b"|");
    hasher.update(plan_key.as_bytes());
    hasher.update(b"|");
    hasher.update(gross_out.to_string().as_bytes());
    hasher.update(b"|");
    hasher.update(net_out.to_string().as_bytes());
    hasher.update(b"|");
    hasher.update(valid_until_ms.to_string().as_bytes());
    hasher.update(b"|");
    hasher.update(valid_until_block.to_string().as_bytes());
    let digest = hex::encode(hasher.finalize());
    format!("qt-{}", &digest[..16])
}
