use thiserror::Error;

/// Canonical error type for validation, quoting, routing, and simulated atomic execution.
#[derive(Debug, Error, Clone, PartialEq, Eq)]
pub enum DexError {
    #[error("validation error [{code}]: {message}")]
    Validation { code: &'static str, message: String },

    #[error("arithmetic overflow or division by zero: {0}")]
    Math(String),

    #[error("pool '{pool_id}' has depleted or insufficient liquidity: {reason}")]
    DepletedLiquidity { pool_id: String, reason: String },

    #[error("pool '{pool_id}' is stale: {reason}")]
    StalePool { pool_id: String, reason: String },

    #[error("pool '{pool_id}' finality {actual} is below required {required}")]
    InsufficientFinality {
        pool_id: String,
        actual: String,
        required: String,
    },

    #[error("no viable route found from '{token_in}' to '{token_out}': {reason}")]
    NoViableRoute {
        token_in: String,
        token_out: String,
        reason: String,
    },

    #[error("quote '{quote_id}' expired: {reason}")]
    QuoteExpired { quote_id: String, reason: String },

    #[error("minimum output guard triggered: actual_out={actual_out} < min_amount_out={min_amount_out}")]
    SlippageExceeded {
        actual_out: u128,
        min_amount_out: u128,
    },

    #[error("partial route execution failure on leg {leg_index} hop {hop_index} (pool '{pool_id}'): {reason}; state atomically rolled back")]
    PartialRouteFailure {
        leg_index: usize,
        hop_index: usize,
        pool_id: String,
        reason: String,
    },

    #[error("I/O or serialization error: {0}")]
    Io(String),
}

impl DexError {
    pub fn validation(code: &'static str, message: impl Into<String>) -> Self {
        Self::Validation {
            code,
            message: message.into(),
        }
    }
}

pub type Result<T> = std::result::Result<T, DexError>;
