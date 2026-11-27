use crate::adapters::AdapterRegistry;
use crate::domain::{ChainState, EngineConfig, GasQuote, MarketState, SUPPORTED_SCHEMA_VERSION};
use crate::error::{DexError, Result};
use crate::math::amm::{compute_price_impact_bps, gas_cost_in_token_out};
use crate::routing::{check_pool_freshness_and_finality, RouteQuote};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExecutedHop {
    pub pool_id: String,
    pub token_in: String,
    pub token_out: String,
    pub amount_in: u128,
    pub amount_out: u128,
    pub gas_used: u64,
    pub ticks_crossed: u32,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExecutedLeg {
    pub leg_index: usize,
    pub amount_in: u128,
    pub amount_out: u128,
    pub gas_used: u64,
    pub hops: Vec<ExecutedHop>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExecutionReceipt {
    pub schema_version: String,
    pub execution_id: String,
    pub quote_id: String,
    pub request_id: String,
    pub executed_at_ms: u64,
    pub executed_at_block: u64,
    pub finality: String,
    pub amount_in: u128,
    pub quoted_gross_out: u128,
    pub realized_gross_out: u128,
    pub min_amount_out: u128,
    pub realized_gas_units: u64,
    pub realized_gas_cost_out: u128,
    pub realized_net_out: u128,
    pub slippage_vs_quote_bps: u32,
    pub pre_state_checksum: String,
    pub post_state_checksum: String,
    pub legs: Vec<ExecutedLeg>,
}

/// Atomic multi-leg swap execution simulator.
/// Stages all pool mutations in a shadow buffer and commits ONLY if:
/// 1) quote is not expired (time & block),
/// 2) execution finality & pool freshness pass,
/// 3) every leg and hop succeeds without depletion,
/// 4) total realized gross output >= quote.min_amount_out.
/// On any failure, `market` is guaranteed completely unchanged (atomic revert).
#[derive(Debug, Default, Clone)]
pub struct AtomicExecutionSimulator {
    adapters: AdapterRegistry,
}

impl AtomicExecutionSimulator {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn execute(
        &self,
        market: &mut MarketState,
        quote: &RouteQuote,
        exec_chain_state: &ChainState,
        gas_quote: &GasQuote,
        config: &EngineConfig,
    ) -> Result<ExecutionReceipt> {
        config.validate()?;

        // 1. Quote expiry guards (both timestamp and block height).
        if exec_chain_state.timestamp_ms > quote.valid_until_ms {
            return Err(DexError::QuoteExpired {
                quote_id: quote.quote_id.clone(),
                reason: format!(
                    "execution timestamp {}ms > valid_until_ms {}ms",
                    exec_chain_state.timestamp_ms, quote.valid_until_ms
                ),
            });
        }
        if exec_chain_state.block_number > quote.valid_until_block {
            return Err(DexError::QuoteExpired {
                quote_id: quote.quote_id.clone(),
                reason: format!(
                    "execution block {} > valid_until_block {}",
                    exec_chain_state.block_number, quote.valid_until_block
                ),
            });
        }

        // 2. Execution chain finality check.
        if exec_chain_state.finality < config.min_finality {
            return Err(DexError::InsufficientFinality {
                pool_id: "execution_chain_state".into(),
                actual: exec_chain_state.finality.to_string(),
                required: config.min_finality.to_string(),
            });
        }

        let pre_state_checksum = market.state_checksum();

        // 3. Stage pool state for atomic commit/rollback.
        let mut staged_pools = market.pools.clone();
        let mut executed_legs = Vec::with_capacity(quote.legs.len());
        let mut total_gross_out: u128 = 0;
        let mut total_swap_gas: u64 = 0;

        for (leg_index, leg) in quote.legs.iter().enumerate() {
            let mut cur_amount = leg.amount_in;
            let mut leg_hops = Vec::with_capacity(leg.hops.len());
            let mut leg_gas: u64 = 0;

            for (hop_index, hop) in leg.hops.iter().enumerate() {
                let pool = match staged_pools.get(&hop.pool_id) {
                    Some(p) => p.clone(),
                    None => {
                        return Err(DexError::PartialRouteFailure {
                            leg_index,
                            hop_index,
                            pool_id: hop.pool_id.clone(),
                            reason: "pool missing at execution time".into(),
                        });
                    }
                };

                // Re-check pool freshness and finality at execution time!
                if let Err(err) = check_pool_freshness_and_finality(&pool, exec_chain_state, config)
                {
                    return Err(DexError::PartialRouteFailure {
                        leg_index,
                        hop_index,
                        pool_id: hop.pool_id.clone(),
                        reason: err.to_string(),
                    });
                }

                let transition = match self.adapters.quote_and_transition(
                    &pool,
                    &hop.token_in,
                    &hop.token_out,
                    cur_amount,
                    config.allow_partial_fill,
                ) {
                    Ok(t) => t,
                    Err(err) => {
                        return Err(DexError::PartialRouteFailure {
                            leg_index,
                            hop_index,
                            pool_id: hop.pool_id.clone(),
                            reason: err.to_string(),
                        });
                    }
                };

                staged_pools.insert(hop.pool_id.clone(), transition.new_pool_snapshot);
                cur_amount = transition.amount_out;
                leg_gas = leg_gas.saturating_add(transition.gas_used);
                leg_hops.push(ExecutedHop {
                    pool_id: hop.pool_id.clone(),
                    token_in: hop.token_in.clone(),
                    token_out: hop.token_out.clone(),
                    amount_in: transition.amount_in_consumed,
                    amount_out: transition.amount_out,
                    gas_used: transition.gas_used,
                    ticks_crossed: transition.ticks_crossed,
                });
            }

            total_gross_out = total_gross_out
                .checked_add(cur_amount)
                .ok_or_else(|| DexError::Math("realized gross_out overflow".into()))?;
            total_swap_gas = total_swap_gas.saturating_add(leg_gas);
            executed_legs.push(ExecutedLeg {
                leg_index,
                amount_in: leg.amount_in,
                amount_out: cur_amount,
                gas_used: leg_gas,
                hops: leg_hops,
            });
        }

        // 4. Enforce strict minimum-output guard BEFORE committing state!
        if total_gross_out < quote.min_amount_out {
            return Err(DexError::SlippageExceeded {
                actual_out: total_gross_out,
                min_amount_out: quote.min_amount_out,
            });
        }

        let split_overhead = (executed_legs.len().saturating_sub(1) as u64).saturating_mul(6_500);
        let realized_gas_units = gas_quote
            .base_tx_gas
            .saturating_add(total_swap_gas)
            .saturating_add(split_overhead);
        let realized_gas_cost_out =
            gas_cost_in_token_out(realized_gas_units, gas_quote, quote.token_out_decimals)?;
        let realized_net_out = total_gross_out.saturating_sub(realized_gas_cost_out);
        let slippage_vs_quote_bps =
            compute_price_impact_bps(quote.gross_amount_out, total_gross_out);

        // 5. Commit staged state atomically.
        market.pools = staged_pools;
        market.chain_state = exec_chain_state.clone();
        let post_state_checksum = market.state_checksum();

        let execution_id = compute_execution_id(
            &quote.quote_id,
            &pre_state_checksum,
            &post_state_checksum,
            total_gross_out,
            exec_chain_state.block_number,
        );

        Ok(ExecutionReceipt {
            schema_version: SUPPORTED_SCHEMA_VERSION.to_string(),
            execution_id,
            quote_id: quote.quote_id.clone(),
            request_id: quote.request_id.clone(),
            executed_at_ms: exec_chain_state.timestamp_ms,
            executed_at_block: exec_chain_state.block_number,
            finality: exec_chain_state.finality.to_string(),
            amount_in: quote.amount_in,
            quoted_gross_out: quote.gross_amount_out,
            realized_gross_out: total_gross_out,
            min_amount_out: quote.min_amount_out,
            realized_gas_units,
            realized_gas_cost_out,
            realized_net_out,
            slippage_vs_quote_bps,
            pre_state_checksum,
            post_state_checksum,
            legs: executed_legs,
        })
    }
}

fn compute_execution_id(
    quote_id: &str,
    pre_checksum: &str,
    post_checksum: &str,
    realized_out: u128,
    block_number: u64,
) -> String {
    let mut hasher = Sha256::new();
    hasher.update(quote_id.as_bytes());
    hasher.update(b"|");
    hasher.update(pre_checksum.as_bytes());
    hasher.update(b"|");
    hasher.update(post_checksum.as_bytes());
    hasher.update(b"|");
    hasher.update(realized_out.to_string().as_bytes());
    hasher.update(b"|");
    hasher.update(block_number.to_string().as_bytes());
    let digest = hex::encode(hasher.finalize());
    format!("ex-{}", &digest[..16])
}
