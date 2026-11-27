use crate::domain::{PoolSnapshot, PoolState};
use crate::error::{DexError, Result};
use crate::math::amm::{concentrated_liquidity_swap, constant_product_swap};

/// Standardized result returned by every protocol/venue quote adapter.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AdapterQuote {
    pub pool_id: String,
    pub venue: String,
    pub pool_kind: &'static str,
    pub token_in: String,
    pub token_out: String,
    pub amount_in_consumed: u128,
    pub amount_out: u128,
    pub fee_amount: u128,
    pub spot_amount_out: u128,
    pub gas_used: u64,
    pub ticks_crossed: u32,
    pub new_pool_snapshot: PoolSnapshot,
}

/// Protocol/venue adapter boundary: separates venue-specific state transition mechanics
/// from graph search, optimization, and execution orchestration.
pub trait PoolAdapter {
    fn kind(&self) -> &'static str;

    fn quote_and_transition(
        &self,
        pool: &PoolSnapshot,
        token_in: &str,
        token_out: &str,
        amount_in: u128,
        allow_partial_fill: bool,
    ) -> Result<AdapterQuote>;
}

#[derive(Debug, Default, Clone, Copy)]
pub struct ConstantProductAdapter;

impl PoolAdapter for ConstantProductAdapter {
    fn kind(&self) -> &'static str {
        "constant_product"
    }

    fn quote_and_transition(
        &self,
        pool: &PoolSnapshot,
        token_in: &str,
        token_out: &str,
        amount_in: u128,
        _allow_partial_fill: bool,
    ) -> Result<AdapterQuote> {
        let zero_for_one = pool.supports_pair(token_in, token_out).ok_or_else(|| {
            DexError::validation(
                "UNSUPPORTED_PAIR",
                format!("pool '{}' does not connect '{token_in}' -> '{token_out}'", pool.id),
            )
        })?;
        let cp = match &pool.state {
            PoolState::ConstantProduct(s) => s,
            _ => {
                return Err(DexError::validation(
                    "ADAPTER_MISMATCH",
                    format!("pool '{}' is not constant_product", pool.id),
                ))
            }
        };

        let outcome = constant_product_swap(&pool.id, cp, zero_for_one, amount_in, pool.fee_ppm)?;
        let mut next_pool = pool.clone();
        next_pool.state = PoolState::ConstantProduct(outcome.new_state);

        Ok(AdapterQuote {
            pool_id: pool.id.clone(),
            venue: pool.venue.clone(),
            pool_kind: self.kind(),
            token_in: token_in.to_string(),
            token_out: token_out.to_string(),
            amount_in_consumed: outcome.amount_in_consumed,
            amount_out: outcome.amount_out,
            fee_amount: outcome.fee_amount,
            spot_amount_out: outcome.spot_amount_out,
            gas_used: pool.gas_estimate,
            ticks_crossed: 0,
            new_pool_snapshot: next_pool,
        })
    }
}

#[derive(Debug, Default, Clone, Copy)]
pub struct ConcentratedLiquidityAdapter;

impl PoolAdapter for ConcentratedLiquidityAdapter {
    fn kind(&self) -> &'static str {
        "concentrated_liquidity"
    }

    fn quote_and_transition(
        &self,
        pool: &PoolSnapshot,
        token_in: &str,
        token_out: &str,
        amount_in: u128,
        allow_partial_fill: bool,
    ) -> Result<AdapterQuote> {
        let zero_for_one = pool.supports_pair(token_in, token_out).ok_or_else(|| {
            DexError::validation(
                "UNSUPPORTED_PAIR",
                format!("pool '{}' does not connect '{token_in}' -> '{token_out}'", pool.id),
            )
        })?;
        let cl = match &pool.state {
            PoolState::ConcentratedLiquidity(s) => s,
            _ => {
                return Err(DexError::validation(
                    "ADAPTER_MISMATCH",
                    format!("pool '{}' is not concentrated_liquidity", pool.id),
                ))
            }
        };

        let outcome = concentrated_liquidity_swap(
            &pool.id,
            cl,
            zero_for_one,
            amount_in,
            pool.fee_ppm,
            allow_partial_fill,
        )?;
        let gas_used = pool.gas_estimate.saturating_add(
            (outcome.ticks_crossed as u64).saturating_mul(cl.gas_per_tick_cross),
        );
        let mut next_pool = pool.clone();
        next_pool.state = PoolState::ConcentratedLiquidity(outcome.new_state);

        Ok(AdapterQuote {
            pool_id: pool.id.clone(),
            venue: pool.venue.clone(),
            pool_kind: self.kind(),
            token_in: token_in.to_string(),
            token_out: token_out.to_string(),
            amount_in_consumed: outcome.amount_in_consumed,
            amount_out: outcome.amount_out,
            fee_amount: outcome.fee_amount,
            spot_amount_out: outcome.spot_amount_out,
            gas_used,
            ticks_crossed: outcome.ticks_crossed,
            new_pool_snapshot: next_pool,
        })
    }
}

/// Dispatches pool snapshots to the appropriate protocol adapter without coupling core routing to AMM math.
#[derive(Debug, Default, Clone, Copy)]
pub struct AdapterRegistry {
    cp: ConstantProductAdapter,
    cl: ConcentratedLiquidityAdapter,
}

impl AdapterRegistry {
    pub fn quote_and_transition(
        &self,
        pool: &PoolSnapshot,
        token_in: &str,
        token_out: &str,
        amount_in: u128,
        allow_partial_fill: bool,
    ) -> Result<AdapterQuote> {
        match pool.state {
            PoolState::ConstantProduct(_) => self.cp.quote_and_transition(
                pool,
                token_in,
                token_out,
                amount_in,
                allow_partial_fill,
            ),
            PoolState::ConcentratedLiquidity(_) => self.cl.quote_and_transition(
                pool,
                token_in,
                token_out,
                amount_in,
                allow_partial_fill,
            ),
        }
    }
}
