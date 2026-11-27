use crate::error::{DexError, Result};
use crate::math::amm::{BPS_DENOMINATOR, FEE_DENOMINATOR};
use crate::math::U256;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};
use std::fmt;

pub const SUPPORTED_SCHEMA_VERSION: &str = "1.0.0";
pub const MAX_TOKEN_DECIMALS: u8 = 36;

/// Explicit chain finality level used to enforce staleness/finality boundaries.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize, Hash)]
#[serde(rename_all = "snake_case")]
pub enum Finality {
    Unconfirmed = 0,
    Latest = 1,
    Safe = 2,
    Finalized = 3,
}

impl fmt::Display for Finality {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Unconfirmed => f.write_str("unconfirmed"),
            Self::Latest => f.write_str("latest"),
            Self::Safe => f.write_str("safe"),
            Self::Finalized => f.write_str("finalized"),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ChainState {
    pub chain_id: u64,
    pub block_number: u64,
    pub timestamp_ms: u64,
    pub finality: Finality,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Token {
    pub id: String,
    pub symbol: String,
    pub decimals: u8,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GasQuote {
    /// Exact integer wei per unit of gas.
    pub gas_price_wei: u128,
    /// Decimals of the native gas token (e.g. 18 for ETH).
    pub native_token_decimals: u8,
    /// Exchange rate: how many whole units of `token_out` equal 1.0 whole native token, scaled by 10^18.
    pub native_token_price_in_out_e18: u128,
    /// Fixed router/transaction base gas overhead before per-pool swap gas.
    pub base_tx_gas: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ConstantProductState {
    #[serde(with = "exact_u128")]
    pub reserve0: u128,
    #[serde(with = "exact_u128")]
    pub reserve1: u128,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TickLiquidity {
    pub tick: i32,
    pub sqrt_price_x96: U256,
    /// Signed net liquidity change when crossing this tick from left (lower price) to right (higher price).
    #[serde(with = "exact_i128")]
    pub liquidity_net: i128,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ConcentratedLiquidityState {
    pub sqrt_price_x96: U256,
    pub current_tick: i32,
    #[serde(with = "exact_u128")]
    pub active_liquidity: u128,
    pub tick_spacing: i32,
    #[serde(default = "default_gas_per_tick_cross")]
    pub gas_per_tick_cross: u64,
    pub ticks: Vec<TickLiquidity>,
}

mod exact_u128 {
    use serde::{de, Deserializer, Serializer};
    use std::fmt;

    pub fn serialize<S: Serializer>(val: &u128, s: S) -> std::result::Result<S::Ok, S::Error> {
        s.serialize_str(&val.to_string())
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> std::result::Result<u128, D::Error> {
        struct Visitor;
        impl<'de> de::Visitor<'de> for Visitor {
            type Value = u128;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("an unsigned 128-bit integer or decimal string")
            }
            fn visit_u64<E: de::Error>(self, v: u64) -> std::result::Result<u128, E> {
                Ok(v as u128)
            }
            fn visit_u128<E: de::Error>(self, v: u128) -> std::result::Result<u128, E> {
                Ok(v)
            }
            fn visit_str<E: de::Error>(self, v: &str) -> std::result::Result<u128, E> {
                v.trim().parse::<u128>().map_err(E::custom)
            }
        }
        d.deserialize_any(Visitor)
    }
}

mod exact_i128 {
    use serde::{de, Deserializer, Serializer};
    use std::fmt;

    pub fn serialize<S: Serializer>(val: &i128, s: S) -> std::result::Result<S::Ok, S::Error> {
        s.serialize_str(&val.to_string())
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> std::result::Result<i128, D::Error> {
        struct Visitor;
        impl<'de> de::Visitor<'de> for Visitor {
            type Value = i128;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("a signed 128-bit integer or decimal string")
            }
            fn visit_i64<E: de::Error>(self, v: i64) -> std::result::Result<i128, E> {
                Ok(v as i128)
            }
            fn visit_u64<E: de::Error>(self, v: u64) -> std::result::Result<i128, E> {
                Ok(v as i128)
            }
            fn visit_i128<E: de::Error>(self, v: i128) -> std::result::Result<i128, E> {
                Ok(v)
            }
            fn visit_str<E: de::Error>(self, v: &str) -> std::result::Result<i128, E> {
                v.trim().parse::<i128>().map_err(E::custom)
            }
        }
        d.deserialize_any(Visitor)
    }
}

fn default_gas_per_tick_cross() -> u64 {
    30_000
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum PoolState {
    ConstantProduct(ConstantProductState),
    ConcentratedLiquidity(ConcentratedLiquidityState),
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PoolSnapshot {
    pub id: String,
    pub venue: String,
    pub token0: String,
    pub token1: String,
    /// Fee in parts-per-million (e.g., 500 = 0.05%, 3000 = 0.30%).
    pub fee_ppm: u32,
    pub gas_estimate: u64,
    pub updated_at_ms: u64,
    pub updated_at_block: u64,
    pub finality: Finality,
    pub state: PoolState,
}

impl PoolSnapshot {
    pub fn supports_pair(&self, token_in: &str, token_out: &str) -> Option<bool> {
        if self.token0 == token_in && self.token1 == token_out {
            Some(true) // zero_for_one
        } else if self.token1 == token_in && self.token0 == token_out {
            Some(false) // one_for_zero
        } else {
            None
        }
    }

    pub fn other_token(&self, token: &str) -> Option<&str> {
        if self.token0 == token {
            Some(&self.token1)
        } else if self.token1 == token {
            Some(&self.token0)
        } else {
            None
        }
    }

    pub fn kind_name(&self) -> &'static str {
        match self.state {
            PoolState::ConstantProduct(_) => "constant_product",
            PoolState::ConcentratedLiquidity(_) => "concentrated_liquidity",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SwapRequest {
    pub request_id: String,
    pub token_in: String,
    pub token_out: String,
    pub amount_in: u128,
    pub max_slippage_bps: u32,
    pub min_amount_out: Option<u128>,
    pub gas_quote: GasQuote,
    pub quote_expiry_ms: Option<u64>,
    pub quote_expiry_block: Option<u64>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EngineConfig {
    pub schema_version: String,
    pub max_hops: usize,
    pub max_candidate_paths: usize,
    pub max_splits: usize,
    pub split_granularity: usize,
    pub max_staleness_ms: u64,
    pub max_block_lag: u64,
    pub min_finality: Finality,
    pub allow_partial_fill: bool,
    pub quote_ttl_ms: u64,
    pub quote_ttl_blocks: u64,
    pub seed: u64,
}

impl Default for EngineConfig {
    fn default() -> Self {
        Self {
            schema_version: SUPPORTED_SCHEMA_VERSION.to_string(),
            max_hops: 3,
            max_candidate_paths: 32,
            max_splits: 4,
            split_granularity: 20,
            max_staleness_ms: 15_000,
            max_block_lag: 3,
            min_finality: Finality::Latest,
            allow_partial_fill: false,
            quote_ttl_ms: 30_000,
            quote_ttl_blocks: 2,
            seed: 42,
        }
    }
}

impl EngineConfig {
    pub fn validate(&self) -> Result<()> {
        if self.schema_version != SUPPORTED_SCHEMA_VERSION {
            return Err(DexError::validation(
                "UNSUPPORTED_SCHEMA_VERSION",
                format!(
                    "config schema_version '{}' != supported '{SUPPORTED_SCHEMA_VERSION}'",
                    self.schema_version
                ),
            ));
        }
        if self.max_hops == 0 || self.max_hops > 6 {
            return Err(DexError::validation(
                "INVALID_MAX_HOPS",
                format!("max_hops {} must be in 1..=6", self.max_hops),
            ));
        }
        if self.max_candidate_paths == 0 || self.max_candidate_paths > 256 {
            return Err(DexError::validation(
                "INVALID_MAX_CANDIDATE_PATHS",
                format!(
                    "max_candidate_paths {} must be in 1..=256",
                    self.max_candidate_paths
                ),
            ));
        }
        if self.max_splits == 0 || self.max_splits > 8 {
            return Err(DexError::validation(
                "INVALID_MAX_SPLITS",
                format!("max_splits {} must be in 1..=8", self.max_splits),
            ));
        }
        if self.split_granularity == 0 || self.split_granularity > 100 {
            return Err(DexError::validation(
                "INVALID_SPLIT_GRANULARITY",
                format!(
                    "split_granularity {} must be in 1..=100",
                    self.split_granularity
                ),
            ));
        }
        Ok(())
    }
}

/// Complete offline market snapshot + swap request fixture.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ScenarioFixture {
    pub schema_version: String,
    pub fixture_id: String,
    pub description: String,
    pub chain_state: ChainState,
    pub tokens: Vec<Token>,
    pub pools: Vec<PoolSnapshot>,
    pub request: SwapRequest,
}

/// Normalized, validated in-memory market state with deterministic ordering (`BTreeMap`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MarketState {
    pub chain_state: ChainState,
    pub tokens: BTreeMap<String, Token>,
    pub pools: BTreeMap<String, PoolSnapshot>,
}

impl MarketState {
    pub fn from_fixture(fixture: &ScenarioFixture) -> Result<Self> {
        validate_fixture(fixture)?;
        let mut tokens = BTreeMap::new();
        for t in &fixture.tokens {
            tokens.insert(t.id.clone(), t.clone());
        }
        let mut pools = BTreeMap::new();
        for p in &fixture.pools {
            pools.insert(p.id.clone(), p.clone());
        }
        Ok(Self {
            chain_state: fixture.chain_state.clone(),
            tokens,
            pools,
        })
    }

    /// Deterministic SHA-256 checksum of all pool states for verifying atomic rollback / mutation.
    pub fn state_checksum(&self) -> String {
        let canonical = serde_json::to_string(&self.pools).expect("BTreeMap serializes");
        let mut hasher = Sha256::new();
        hasher.update(canonical.as_bytes());
        hex::encode(hasher.finalize())
    }
}

pub fn validate_fixture(fixture: &ScenarioFixture) -> Result<()> {
    if fixture.schema_version != SUPPORTED_SCHEMA_VERSION {
        return Err(DexError::validation(
            "UNSUPPORTED_SCHEMA_VERSION",
            format!(
                "fixture schema_version '{}' != supported '{SUPPORTED_SCHEMA_VERSION}'",
                fixture.schema_version
            ),
        ));
    }
    if fixture.fixture_id.trim().is_empty() {
        return Err(DexError::validation(
            "EMPTY_FIXTURE_ID",
            "fixture_id must not be empty",
        ));
    }
    if fixture.tokens.is_empty() {
        return Err(DexError::validation(
            "NO_TOKENS",
            "fixture must declare at least one token",
        ));
    }

    let mut token_ids = HashSet::new();
    for tok in &fixture.tokens {
        if tok.id.trim().is_empty() {
            return Err(DexError::validation("EMPTY_TOKEN_ID", "token id is empty"));
        }
        if tok.decimals > MAX_TOKEN_DECIMALS {
            return Err(DexError::validation(
                "INVALID_DECIMALS",
                format!(
                    "token '{}' decimals {} exceeds max {MAX_TOKEN_DECIMALS}",
                    tok.id, tok.decimals
                ),
            ));
        }
        if !token_ids.insert(tok.id.clone()) {
            return Err(DexError::validation(
                "DUPLICATE_TOKEN",
                format!("duplicate token id '{}'", tok.id),
            ));
        }
    }

    let mut pool_ids = HashSet::new();
    for pool in &fixture.pools {
        validate_pool(pool, &token_ids)?;
        if !pool_ids.insert(pool.id.clone()) {
            return Err(DexError::validation(
                "DUPLICATE_POOL",
                format!("duplicate pool id '{}'", pool.id),
            ));
        }
    }

    validate_request(&fixture.request, &token_ids)?;
    Ok(())
}

pub fn validate_pool(pool: &PoolSnapshot, known_tokens: &HashSet<String>) -> Result<()> {
    if pool.id.trim().is_empty() {
        return Err(DexError::validation("EMPTY_POOL_ID", "pool id is empty"));
    }
    if pool.token0 == pool.token1 {
        return Err(DexError::validation(
            "IDENTICAL_POOL_TOKENS",
            format!("pool '{}' has token0 == token1 ('{}')", pool.id, pool.token0),
        ));
    }
    if !known_tokens.contains(&pool.token0) {
        return Err(DexError::validation(
            "UNKNOWN_TOKEN",
            format!("pool '{}' references unknown token0 '{}'", pool.id, pool.token0),
        ));
    }
    if !known_tokens.contains(&pool.token1) {
        return Err(DexError::validation(
            "UNKNOWN_TOKEN",
            format!("pool '{}' references unknown token1 '{}'", pool.id, pool.token1),
        ));
    }
    if pool.fee_ppm as u128 >= FEE_DENOMINATOR {
        return Err(DexError::validation(
            "INVALID_FEE_PPM",
            format!(
                "pool '{}' fee_ppm {} must be < {FEE_DENOMINATOR}",
                pool.id, pool.fee_ppm
            ),
        ));
    }
    if let PoolState::ConcentratedLiquidity(cl) = &pool.state {
        if cl.tick_spacing <= 0 {
            return Err(DexError::validation(
                "INVALID_TICK_SPACING",
                format!("pool '{}' tick_spacing {} must be > 0", pool.id, cl.tick_spacing),
            ));
        }
        if cl.sqrt_price_x96.is_zero() {
            return Err(DexError::validation(
                "ZERO_SQRT_PRICE",
                format!("pool '{}' sqrt_price_x96 must be > 0", pool.id),
            ));
        }
        for pair in cl.ticks.windows(2) {
            if pair[0].tick >= pair[1].tick || pair[0].sqrt_price_x96 >= pair[1].sqrt_price_x96 {
                return Err(DexError::validation(
                    "UNSORTED_TICKS",
                    format!(
                        "pool '{}' ticks must be strictly ascending in both tick and sqrt_price_x96",
                        pool.id
                    ),
                ));
            }
        }
    }
    Ok(())
}

pub fn validate_request(req: &SwapRequest, known_tokens: &HashSet<String>) -> Result<()> {
    if req.request_id.trim().is_empty() {
        return Err(DexError::validation(
            "EMPTY_REQUEST_ID",
            "request_id must not be empty",
        ));
    }
    if !known_tokens.contains(&req.token_in) {
        return Err(DexError::validation(
            "UNKNOWN_TOKEN_IN",
            format!("unknown token_in '{}'", req.token_in),
        ));
    }
    if !known_tokens.contains(&req.token_out) {
        return Err(DexError::validation(
            "UNKNOWN_TOKEN_OUT",
            format!("unknown token_out '{}'", req.token_out),
        ));
    }
    if req.token_in == req.token_out {
        return Err(DexError::validation(
            "IDENTICAL_SWAP_TOKENS",
            format!("token_in and token_out must differ ('{}')", req.token_in),
        ));
    }
    if req.amount_in == 0 {
        return Err(DexError::validation(
            "ZERO_AMOUNT_IN",
            "amount_in must be greater than zero",
        ));
    }
    if req.max_slippage_bps as u128 > BPS_DENOMINATOR {
        return Err(DexError::validation(
            "INVALID_SLIPPAGE_BPS",
            format!(
                "max_slippage_bps {} exceeds maximum {BPS_DENOMINATOR}",
                req.max_slippage_bps
            ),
        ));
    }
    if req.gas_quote.native_token_decimals > MAX_TOKEN_DECIMALS {
        return Err(DexError::validation(
            "INVALID_NATIVE_DECIMALS",
            format!(
                "native_token_decimals {} exceeds {MAX_TOKEN_DECIMALS}",
                req.gas_quote.native_token_decimals
            ),
        ));
    }
    Ok(())
}
