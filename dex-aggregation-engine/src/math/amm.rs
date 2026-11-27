use crate::domain::{ConcentratedLiquidityState, ConstantProductState, GasQuote};
use crate::error::{DexError, Result};
use crate::math::{U256, U512};

pub const FEE_DENOMINATOR: u128 = 1_000_000;
pub const BPS_DENOMINATOR: u128 = 10_000;

/// Result of a single constant-product swap calculation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CpSwapOutcome {
    pub amount_in_consumed: u128,
    pub amount_out: u128,
    pub fee_amount: u128,
    pub spot_amount_out: u128,
    pub new_state: ConstantProductState,
}

/// Exact constant-product AMM swap (`x * y = k`) with fee in ppm (`fee_ppm / 1_000_000`).
/// Rounds `amount_out` DOWN so the pool invariant `k' >= k` always holds.
pub fn constant_product_swap(
    pool_id: &str,
    state: &ConstantProductState,
    zero_for_one: bool,
    amount_in: u128,
    fee_ppm: u32,
) -> Result<CpSwapOutcome> {
    if amount_in == 0 {
        return Err(DexError::validation(
            "ZERO_AMOUNT_IN",
            "swap input amount must be > 0",
        ));
    }
    if fee_ppm as u128 >= FEE_DENOMINATOR {
        return Err(DexError::validation(
            "INVALID_FEE",
            format!("fee_ppm {fee_ppm} must be < {FEE_DENOMINATOR}"),
        ));
    }
    let (reserve_in, reserve_out) = if zero_for_one {
        (state.reserve0, state.reserve1)
    } else {
        (state.reserve1, state.reserve0)
    };
    if reserve_in == 0 || reserve_out == 0 {
        return Err(DexError::DepletedLiquidity {
            pool_id: pool_id.to_string(),
            reason: format!("zero reserve (reserve_in={reserve_in}, reserve_out={reserve_out})"),
        });
    }

    let fee_factor = FEE_DENOMINATOR - fee_ppm as u128;
    let amount_in_u = U256::from_u128(amount_in);
    let reserve_in_u = U256::from_u128(reserve_in);
    let reserve_out_u = U256::from_u128(reserve_out);
    let fee_factor_u = U256::from_u128(fee_factor);
    let fee_denom_u = U256::from_u128(FEE_DENOMINATOR);

    // Exact Uniswap V2 formula generalized to ppm:
    // amount_in_with_fee = amount_in * (1_000_000 - fee_ppm)
    // numerator = amount_in_with_fee * reserve_out
    // denominator = reserve_in * 1_000_000 + amount_in_with_fee
    let amount_in_with_fee = amount_in_u.checked_mul(fee_factor_u)?;
    let numerator = amount_in_with_fee.full_mul(reserve_out_u);
    let denom = reserve_in_u
        .full_mul(fee_denom_u)
        .checked_add(U512::from_u256(amount_in_with_fee))?;
    let (amount_out_512, _) = numerator.div_rem(denom)?;
    let amount_out = amount_out_512.try_into_u256()?.try_into_u128()?;

    if amount_out == 0 || amount_out >= reserve_out {
        return Err(DexError::DepletedLiquidity {
            pool_id: pool_id.to_string(),
            reason: format!(
                "computed amount_out={amount_out} unusable against reserve_out={reserve_out}"
            ),
        });
    }

    // Marginal post-fee spot output (before price impact): floor(amount_in * fee_factor * reserve_out / (reserve_in * 1_000_000))
    let spot_denom = reserve_in_u.full_mul(fee_denom_u);
    let (spot_512, _) = numerator.div_rem(spot_denom)?;
    let spot_amount_out = spot_512
        .try_into_u256()
        .and_then(|v| v.try_into_u128())
        .unwrap_or(u128::MAX);

    let fee_amount = U256::mul_div_ceil(amount_in_u, U256::from_u64(fee_ppm as u64), fee_denom_u)?
        .try_into_u128()?;

    let new_reserve_in = reserve_in
        .checked_add(amount_in)
        .ok_or_else(|| DexError::Math("reserve_in overflow".into()))?;
    let new_reserve_out = reserve_out
        .checked_sub(amount_out)
        .ok_or_else(|| DexError::Math("reserve_out underflow".into()))?;

    let new_state = if zero_for_one {
        ConstantProductState {
            reserve0: new_reserve_in,
            reserve1: new_reserve_out,
        }
    } else {
        ConstantProductState {
            reserve0: new_reserve_out,
            reserve1: new_reserve_in,
        }
    };

    Ok(CpSwapOutcome {
        amount_in_consumed: amount_in,
        amount_out,
        fee_amount,
        spot_amount_out,
        new_state,
    })
}

/// Result of a concentrated-liquidity (Uniswap V3 style) swap across zero or more ticks.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ClSwapOutcome {
    pub amount_in_consumed: u128,
    pub amount_out: u128,
    pub fee_amount: u128,
    pub spot_amount_out: u128,
    pub ticks_crossed: u32,
    pub fully_filled: bool,
    pub new_state: ConcentratedLiquidityState,
}

/// Exact Q64.96 concentrated-liquidity swap engine supporting multi-tick crossing.
/// Rounding favors the pool: required input is rounded UP, output delivered is rounded DOWN.
pub fn concentrated_liquidity_swap(
    pool_id: &str,
    state: &ConcentratedLiquidityState,
    zero_for_one: bool,
    amount_in: u128,
    fee_ppm: u32,
    allow_partial_fill: bool,
) -> Result<ClSwapOutcome> {
    if amount_in == 0 {
        return Err(DexError::validation(
            "ZERO_AMOUNT_IN",
            "swap input amount must be > 0",
        ));
    }
    if fee_ppm as u128 >= FEE_DENOMINATOR {
        return Err(DexError::validation(
            "INVALID_FEE",
            format!("fee_ppm {fee_ppm} must be < {FEE_DENOMINATOR}"),
        ));
    }
    if state.sqrt_price_x96.is_zero() {
        return Err(DexError::DepletedLiquidity {
            pool_id: pool_id.to_string(),
            reason: "sqrt_price_x96 is zero".into(),
        });
    }
    if state.active_liquidity == 0 {
        return Err(DexError::DepletedLiquidity {
            pool_id: pool_id.to_string(),
            reason: "active_liquidity is zero at current price".into(),
        });
    }

    let fee_factor = FEE_DENOMINATOR - fee_ppm as u128;
    let fee_factor_u = U256::from_u128(fee_factor);
    let fee_denom_u = U256::from_u128(FEE_DENOMINATOR);

    // Marginal post-fee spot output at initial sqrt_price_x96:
    // P = (sqrt_price_x96)^2 / 2^192 = raw_token1 / raw_token0
    // If zero_for_one: spot_out = amount_in_net * P
    // If one_for_zero: spot_out = amount_in_net / P
    let amount_in_net_initial =
        U256::mul_div_floor(U256::from_u128(amount_in), fee_factor_u, fee_denom_u)?;
    let p_num = state.sqrt_price_x96.full_mul(state.sqrt_price_x96);
    let q192 = U256::Q96.full_mul(U256::Q96);
    let spot_amount_out = if zero_for_one {
        // (amount_in_net * sqrtP^2) / 2^192 -> compute in two safe steps:
        // step1 = floor(amount_in_net * sqrtP / 2^96), step2 = floor(step1 * sqrtP / 2^96)
        // More accurately using U512 when it fits:
        match p_num.checked_mul_u256(amount_in_net_initial) {
            Ok(num) => num
                .div_rem(q192)
                .ok()
                .and_then(|(q, _)| q.try_into_u256().ok())
                .and_then(|v| v.try_into_u128().ok())
                .unwrap_or(u128::MAX),
            Err(_) => {
                let s1 = U256::mul_div_floor(amount_in_net_initial, state.sqrt_price_x96, U256::Q96)?;
                U256::mul_div_floor(s1, state.sqrt_price_x96, U256::Q96)?
                    .try_into_u128()
                    .unwrap_or(u128::MAX)
            }
        }
    } else {
        // (amount_in_net * 2^192) / sqrtP^2
        match q192.checked_mul_u256(amount_in_net_initial) {
            Ok(num) => num
                .div_rem(p_num)
                .ok()
                .and_then(|(q, _)| q.try_into_u256().ok())
                .and_then(|v| v.try_into_u128().ok())
                .unwrap_or(u128::MAX),
            Err(_) => {
                let s1 = U256::mul_div_floor(amount_in_net_initial, U256::Q96, state.sqrt_price_x96)?;
                U256::mul_div_floor(s1, U256::Q96, state.sqrt_price_x96)?
                    .try_into_u128()
                    .unwrap_or(u128::MAX)
            }
        }
    };

    let mut sqrt_p = state.sqrt_price_x96;
    let mut liquidity = state.active_liquidity;
    let mut current_tick = state.current_tick;
    let mut remaining_in = amount_in;
    let mut total_out: u128 = 0;
    let mut total_fee: u128 = 0;
    let mut ticks_crossed: u32 = 0;

    // Ticks are guaranteed sorted ascending by `tick` after validation.
    let ticks = &state.ticks;

    // Bound iterations by tick count + 2 to guarantee termination.
    let max_steps = ticks.len().saturating_add(2);
    for _ in 0..max_steps {
        if remaining_in == 0 {
            break;
        }
        if liquidity == 0 {
            break;
        }

        // Find next initialized tick in swap direction.
        let next_tick_opt = if zero_for_one {
            // Price decreases: highest tick with sqrt_price_x96 < sqrt_p (or <= if not yet crossed).
            ticks.iter().rev().find(|t| t.sqrt_price_x96 < sqrt_p)
        } else {
            // Price increases: lowest tick with sqrt_price_x96 > sqrt_p.
            ticks.iter().find(|t| t.sqrt_price_x96 > sqrt_p)
        };

        let next_tick = match next_tick_opt {
            Some(t) => t,
            None => {
                // No further initialized boundary tick -> liquidity range exhausted.
                break;
            }
        };

        let sqrt_next = next_tick.sqrt_price_x96;
        let liq_u = U256::from_u128(liquidity);
        let rem_net = U256::mul_div_floor(U256::from_u128(remaining_in), fee_factor_u, fee_denom_u)?;

        if rem_net.is_zero() {
            break;
        }

        if zero_for_one {
            // delta_x_max = ceil(L * (sqrt_p - sqrt_next) * Q96 / (sqrt_p * sqrt_next))
            let diff = sqrt_p.checked_sub(sqrt_next)?;
            let num = liq_u.full_mul(diff).checked_mul_u256(U256::Q96)?;
            let den = sqrt_p.full_mul(sqrt_next);
            let dx_max_512 = num.div_ceil(den)?;
            let dx_max = dx_max_512.try_into_u256()?;

            if rem_net >= dx_max {
                // Cross tick boundary.
                let dy = U256::mul_div_floor(liq_u, diff, U256::Q96)?.try_into_u128()?;
                let gross_used = U256::mul_div_ceil(dx_max, fee_denom_u, fee_factor_u)?
                    .try_into_u128()?
                    .min(remaining_in);
                let dx_max_u128 = dx_max.try_into_u128()?;
                let step_fee = gross_used.saturating_sub(dx_max_u128);

                remaining_in = remaining_in.saturating_sub(gross_used);
                total_out = total_out
                    .checked_add(dy)
                    .ok_or_else(|| DexError::Math("CL output overflow".into()))?;
                total_fee = total_fee.saturating_add(step_fee);

                sqrt_p = sqrt_next;
                current_tick = next_tick.tick.saturating_sub(1);
                ticks_crossed = ticks_crossed.saturating_add(1);

                // Moving left across tick subtracts liquidity_net.
                liquidity = apply_liquidity_delta(liquidity, -next_tick.liquidity_net, pool_id)?;
            } else {
                // Partial step within current tick range:
                // sqrt_new = ceil((L * Q96 * sqrt_p) / (L * Q96 + rem_net * sqrt_p))
                let l_q96 = liq_u.full_mul(U256::Q96);
                let num = l_q96.checked_mul_u256(sqrt_p)?;
                let den = l_q96.checked_add(rem_net.full_mul(sqrt_p))?;
                let sqrt_new = num.div_ceil(den)?.try_into_u256()?;
                let sqrt_new = if sqrt_new < sqrt_next {
                    sqrt_next
                } else if sqrt_new > sqrt_p {
                    sqrt_p
                } else {
                    sqrt_new
                };

                let diff_new = sqrt_p.checked_sub(sqrt_new)?;
                let dy = U256::mul_div_floor(liq_u, diff_new, U256::Q96)?.try_into_u128()?;
                let rem_net_u128 = rem_net.try_into_u128()?;
                let step_fee = remaining_in.saturating_sub(rem_net_u128);

                total_out = total_out
                    .checked_add(dy)
                    .ok_or_else(|| DexError::Math("CL output overflow".into()))?;
                total_fee = total_fee.saturating_add(step_fee);
                remaining_in = 0;
                sqrt_p = sqrt_new;
                break;
            }
        } else {
            // one_for_zero: price increases from sqrt_p to sqrt_next.
            // delta_y_max = ceil(L * (sqrt_next - sqrt_p) / Q96)
            let diff = sqrt_next.checked_sub(sqrt_p)?;
            let dy_max = U256::mul_div_ceil(liq_u, diff, U256::Q96)?;

            if rem_net >= dy_max {
                // Cross tick boundary.
                // delta_x = floor(L * (sqrt_next - sqrt_p) * Q96 / (sqrt_p * sqrt_next))
                let num = liq_u.full_mul(diff).checked_mul_u256(U256::Q96)?;
                let den = sqrt_p.full_mul(sqrt_next);
                let (dx_512, _) = num.div_rem(den)?;
                let dx = dx_512.try_into_u256()?.try_into_u128()?;

                let gross_used = U256::mul_div_ceil(dy_max, fee_denom_u, fee_factor_u)?
                    .try_into_u128()?
                    .min(remaining_in);
                let dy_max_u128 = dy_max.try_into_u128()?;
                let step_fee = gross_used.saturating_sub(dy_max_u128);

                remaining_in = remaining_in.saturating_sub(gross_used);
                total_out = total_out
                    .checked_add(dx)
                    .ok_or_else(|| DexError::Math("CL output overflow".into()))?;
                total_fee = total_fee.saturating_add(step_fee);

                sqrt_p = sqrt_next;
                current_tick = next_tick.tick;
                ticks_crossed = ticks_crossed.saturating_add(1);

                // Moving right across tick adds liquidity_net.
                liquidity = apply_liquidity_delta(liquidity, next_tick.liquidity_net, pool_id)?;
            } else {
                // Partial step within current tick range:
                // sqrt_new = sqrt_p + floor(rem_net * Q96 / L)
                let delta_sqrt = U256::mul_div_floor(rem_net, U256::Q96, liq_u)?;
                let sqrt_new = sqrt_p.checked_add(delta_sqrt)?;
                let sqrt_new = if sqrt_new > sqrt_next {
                    sqrt_next
                } else {
                    sqrt_new
                };

                let diff_new = sqrt_new.checked_sub(sqrt_p)?;
                let num = liq_u.full_mul(diff_new).checked_mul_u256(U256::Q96)?;
                let den = sqrt_p.full_mul(sqrt_new);
                let (dx_512, _) = num.div_rem(den)?;
                let dx = dx_512.try_into_u256()?.try_into_u128()?;

                let rem_net_u128 = rem_net.try_into_u128()?;
                let step_fee = remaining_in.saturating_sub(rem_net_u128);

                total_out = total_out
                    .checked_add(dx)
                    .ok_or_else(|| DexError::Math("CL output overflow".into()))?;
                total_fee = total_fee.saturating_add(step_fee);
                remaining_in = 0;
                sqrt_p = sqrt_new;
                break;
            }
        }
    }

    let fully_filled = remaining_in == 0;
    if !fully_filled && !allow_partial_fill {
        return Err(DexError::DepletedLiquidity {
            pool_id: pool_id.to_string(),
            reason: format!(
                "concentrated liquidity exhausted with {remaining_in} of {amount_in} input unfilled after crossing {ticks_crossed} ticks"
            ),
        });
    }
    if total_out == 0 {
        return Err(DexError::DepletedLiquidity {
            pool_id: pool_id.to_string(),
            reason: "swap produced zero output".into(),
        });
    }

    let mut new_state = state.clone();
    new_state.sqrt_price_x96 = sqrt_p;
    new_state.active_liquidity = liquidity;
    new_state.current_tick = current_tick;

    Ok(ClSwapOutcome {
        amount_in_consumed: amount_in.saturating_sub(remaining_in),
        amount_out: total_out,
        fee_amount: total_fee,
        spot_amount_out,
        ticks_crossed,
        fully_filled,
        new_state,
    })
}

fn apply_liquidity_delta(current: u128, delta: i128, pool_id: &str) -> Result<u128> {
    if delta >= 0 {
        current
            .checked_add(delta as u128)
            .ok_or_else(|| DexError::Math(format!("liquidity overflow in pool '{pool_id}'")))
    } else {
        let mag = delta.unsigned_abs();
        current.checked_sub(mag).ok_or_else(|| {
            DexError::DepletedLiquidity {
                pool_id: pool_id.to_string(),
                reason: format!("liquidity underflow ({current} - {mag}) crossing tick"),
            }
        })
    }
}

/// Convert gas units into exact `token_out` base units, rounded UP (conservative against user).
///
/// Formula:
/// `gas_cost_out = ceil(gas_units * gas_price_wei * native_token_price_in_out_e18 * 10^token_out_decimals / (10^native_token_decimals * 10^18))`
pub fn gas_cost_in_token_out(
    gas_units: u64,
    gas_quote: &GasQuote,
    token_out_decimals: u8,
) -> Result<u128> {
    if gas_units == 0 || gas_quote.gas_price_wei == 0 || gas_quote.native_token_price_in_out_e18 == 0
    {
        return Ok(0);
    }
    let gas_native_wei = U256::from_u64(gas_units).checked_mul(U256::from_u128(gas_quote.gas_price_wei))?;
    let scale_out = U256::pow10(token_out_decimals as u32)?;
    let scale_native = U256::pow10(gas_quote.native_token_decimals as u32)?;
    let scale_e18 = U256::pow10(18)?;

    let numerator = gas_native_wei
        .full_mul(U256::from_u128(gas_quote.native_token_price_in_out_e18))
        .checked_mul_u256(scale_out)?;
    let denominator = scale_native.full_mul(scale_e18);
    let cost_512 = numerator.div_ceil(denominator)?;
    cost_512.try_into_u256()?.try_into_u128()
}

/// Computes price impact in basis points (0..=10_000): `floor((spot_out - actual_out) * 10_000 / spot_out)`.
pub fn compute_price_impact_bps(spot_out: u128, actual_out: u128) -> u32 {
    if spot_out == 0 || actual_out >= spot_out {
        return 0;
    }
    let diff = spot_out - actual_out;
    let bps = U256::mul_div_floor(
        U256::from_u128(diff),
        U256::from_u128(BPS_DENOMINATOR),
        U256::from_u128(spot_out),
    )
    .and_then(|v| v.try_into_u128())
    .unwrap_or(BPS_DENOMINATOR);
    bps.min(BPS_DENOMINATOR) as u32
}

/// Applies slippage tolerance (`max_slippage_bps`) to a quoted output to derive a minimum output guard.
pub fn apply_slippage_guard(quoted_out: u128, max_slippage_bps: u32) -> Result<u128> {
    if max_slippage_bps as u128 > BPS_DENOMINATOR {
        return Err(DexError::validation(
            "INVALID_SLIPPAGE_BPS",
            format!("max_slippage_bps {max_slippage_bps} exceeds {BPS_DENOMINATOR}"),
        ));
    }
    let keep = BPS_DENOMINATOR - max_slippage_bps as u128;
    U256::mul_div_floor(
        U256::from_u128(quoted_out),
        U256::from_u128(keep),
        U256::from_u128(BPS_DENOMINATOR),
    )?
    .try_into_u128()
}
