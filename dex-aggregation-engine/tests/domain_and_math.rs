use dex_aggregation_engine::adapters::{
    ConcentratedLiquidityAdapter, ConstantProductAdapter, PoolAdapter,
};
use dex_aggregation_engine::io::{load_config, load_fixture};
use dex_aggregation_engine::math::amm::{
    apply_slippage_guard, compute_price_impact_bps, gas_cost_in_token_out,
};
use dex_aggregation_engine::math::U256;
use dex_aggregation_engine::{
    ConcentratedLiquidityState, ConstantProductState, DexError, EngineConfig, Finality, GasQuote,
    MarketState, PoolSnapshot, PoolState, Router, TickLiquidity,
};
use std::path::Path;

#[test]
fn u256_arithmetic_and_q96_roundtrip() {
    let a = U256::from_dec_str("1771595571142957102961017161607276").unwrap();
    assert_eq!(a.to_dec_string(), "1771595571142957102961017161607276");
    assert_eq!(U256::Q96.to_dec_string(), "79228162514264337593543950336");

    let q = U256::mul_div_floor(a, U256::from_u64(1_000_000), U256::Q96).unwrap();
    assert_eq!(q.to_dec_string(), "22360679774");

    let ceil_val =
        U256::mul_div_ceil(U256::from_u64(10), U256::from_u64(1), U256::from_u64(3)).unwrap();
    assert_eq!(ceil_val.try_into_u128().unwrap(), 4);

    assert!(matches!(
        U256::from_u64(1).div_rem(U256::ZERO),
        Err(DexError::Math(_))
    ));
}

#[test]
fn hand_calculated_constant_product_reference_exact() {
    let fixture = load_fixture(Path::new("data/fixtures/hand_calculated.json")).unwrap();
    let market = MarketState::from_fixture(&fixture).unwrap();
    let cfg = EngineConfig::default();

    let quote = Router::new()
        .quote(&market, &fixture.request, &cfg)
        .unwrap();

    // Hand calculation:
    // reserve0 = 100_000_000_000 (100,000 USDC, 6 dec)
    // reserve1 = 50_000_000_000_000_000_000 (50 WETH, 18 dec)
    // amount_in = 1_000_000_000 (1,000 USDC), fee_ppm = 3000 -> fee_factor = 997_000
    // amount_in_with_fee = 1_000_000_000 * 997_000 = 997_000_000_000_000
    // numerator = 997_000_000_000_000 * 50_000_000_000_000_000_000
    // denominator = 100_000_000_000 * 1_000_000 + 997_000_000_000_000 = 100_997_000_000_000_000
    // floor(numerator / denominator) = 493_579_017_198_530_649 wei WETH
    let expected_gross: u128 = 493_579_017_198_530_649;
    assert_eq!(quote.gross_amount_out, expected_gross);

    // Gas: base 50_000 + pool 100_000 = 150_000 gas @ 10 gwei = 1_500_000_000_000_000 wei WETH
    let expected_gas_cost: u128 = 1_500_000_000_000_000;
    assert_eq!(quote.gas_cost_out_units, expected_gas_cost);
    assert_eq!(quote.net_amount_out, expected_gross - expected_gas_cost);

    // min_amount_out at 100 bps (1%): floor(expected_gross * 9900 / 10000)
    assert_eq!(
        quote.min_amount_out,
        apply_slippage_guard(expected_gross, 100).unwrap()
    );
    assert_eq!(quote.legs.len(), 1);
    assert!(quote.price_impact_bps > 0 && quote.price_impact_bps <= 105);
}

#[test]
fn concentrated_liquidity_multi_tick_crossing_both_directions() {
    let pool = PoolSnapshot {
        id: "cl-multi-tick".into(),
        venue: "uniswap_v3_mock".into(),
        token0: "USDC".into(),
        token1: "WETH".into(),
        fee_ppm: 500,
        gas_estimate: 120_000,
        updated_at_ms: 1_730_000_000_000,
        updated_at_block: 100,
        finality: Finality::Finalized,
        state: PoolState::ConcentratedLiquidity(ConcentratedLiquidityState {
            sqrt_price_x96: U256::from_dec_str("1771595571142957102961017161607276").unwrap(),
            current_tick: 200311,
            active_liquidity: 200_000_000_000_000_000,
            tick_spacing: 10,
            gas_per_tick_cross: 30_000,
            ticks: vec![
                TickLiquidity {
                    tick: 198000,
                    sqrt_price_x96: U256::from_dec_str("1578052046421592686958038831797100")
                        .unwrap(),
                    liquidity_net: 100_000_000_000_000_000,
                },
                TickLiquidity {
                    tick: 199500,
                    sqrt_price_x96: U256::from_dec_str("1701076006110891439028836776111360")
                        .unwrap(),
                    liquidity_net: 100_000_000_000_000_000,
                },
                TickLiquidity {
                    tick: 201500,
                    sqrt_price_x96: U256::from_dec_str("1880015980147644348329596566497468")
                        .unwrap(),
                    liquidity_net: -100_000_000_000_000_000,
                },
                TickLiquidity {
                    tick: 203000,
                    sqrt_price_x96: U256::from_dec_str("2026579803382756470210483948160000")
                        .unwrap(),
                    liquidity_net: -100_000_000_000_000_000,
                },
            ],
        }),
    };

    let adapter = ConcentratedLiquidityAdapter;

    // zero_for_one large enough to cross tick 199500 into outer band [198000, 199500]
    let q0 = adapter
        .quote_and_transition(&pool, "USDC", "WETH", 500_000_000_000, false)
        .unwrap();
    assert_eq!(q0.ticks_crossed, 1);
    assert_eq!(q0.gas_used, 120_000 + 30_000);
    assert!(q0.amount_out > 0);
    if let PoolState::ConcentratedLiquidity(next) = &q0.new_pool_snapshot.state {
        assert_eq!(next.active_liquidity, 100_000_000_000_000_000);
    } else {
        panic!("expected CL state");
    }

    // one_for_zero large enough to cross tick 201500 into outer band [201500, 203000]
    let q1 = adapter
        .quote_and_transition(&pool, "WETH", "USDC", 300_000_000_000_000_000_000, false)
        .unwrap();
    assert_eq!(q1.ticks_crossed, 1);
    assert!(q1.amount_out > 0);

    // Oversized input exhausts all ticks and fails cleanly when partial fill is disallowed.
    let exhausted = adapter.quote_and_transition(&pool, "USDC", "WETH", 50_000_000_000_000, false);
    assert!(matches!(exhausted, Err(DexError::DepletedLiquidity { .. })));
}

#[test]
fn token_decimal_mismatches_and_gas_scaling() {
    let fixture = load_fixture(Path::new("data/fixtures/decimal_mismatch.json")).unwrap();
    let market = MarketState::from_fixture(&fixture).unwrap();
    let cfg = EngineConfig::default();

    // ZDEC (0 dec) -> USDC (6 dec) -> WBTC (8 dec)
    let quote = Router::new()
        .quote(&market, &fixture.request, &cfg)
        .unwrap();
    assert_eq!(quote.token_in_decimals, 0);
    assert_eq!(quote.token_out_decimals, 8);
    assert!(quote.gross_amount_out > 0);
    assert!(quote.gas_cost_out_units > 0);
    assert!(quote.net_amount_out < quote.gross_amount_out);

    // Verify exact gas scaling across 6-decimal USDC vs 8-decimal WBTC vs 0-decimal ZDEC:
    // 100,000 gas @ 20 gwei = 0.002 ETH. At 2000 USDC/ETH -> 4.000000 USDC = 4_000_000 base units.
    let gq_usdc = GasQuote {
        gas_price_wei: 20_000_000_000,
        native_token_decimals: 18,
        native_token_price_in_out_e18: 2_000_000_000_000_000_000_000,
        base_tx_gas: 0,
    };
    assert_eq!(gas_cost_in_token_out(100_000, &gq_usdc, 6).unwrap(), 4_000_000);
    assert_eq!(gas_cost_in_token_out(100_000, &gq_usdc, 0).unwrap(), 4);
}

#[test]
fn depleted_liquidity_and_dust_inputs_rejected() {
    let adapter = ConstantProductAdapter;
    let empty_pool = PoolSnapshot {
        id: "empty".into(),
        venue: "mock".into(),
        token0: "USDC".into(),
        token1: "WETH".into(),
        fee_ppm: 3000,
        gas_estimate: 95_000,
        updated_at_ms: 1000,
        updated_at_block: 10,
        finality: Finality::Finalized,
        state: PoolState::ConstantProduct(ConstantProductState {
            reserve0: 1_000_000,
            reserve1: 0,
        }),
    };
    assert!(matches!(
        adapter.quote_and_transition(&empty_pool, "USDC", "WETH", 1_000, false),
        Err(DexError::DepletedLiquidity { .. })
    ));

    // Dust trade where integer floor output rounds to 0 must also reject cleanly.
    let skewed_pool = PoolSnapshot {
        id: "skewed".into(),
        venue: "mock".into(),
        token0: "WETH".into(),
        token1: "USDC".into(),
        fee_ppm: 3000,
        gas_estimate: 95_000,
        updated_at_ms: 1000,
        updated_at_block: 10,
        finality: Finality::Finalized,
        state: PoolState::ConstantProduct(ConstantProductState {
            reserve0: 1_000_000_000_000_000_000_000,
            reserve1: 2_000_000_000,
        }),
    };
    assert!(matches!(
        adapter.quote_and_transition(&skewed_pool, "WETH", "USDC", 1, false),
        Err(DexError::DepletedLiquidity { .. })
    ));
}

#[test]
fn validation_errors_and_missing_config_rejected() {
    // Invalid fixture (amount_in = 0)
    let err = load_fixture(Path::new("data/fixtures/invalid_zero_amount.json")).unwrap_err();
    assert!(matches!(
        err,
        DexError::Validation {
            code: "ZERO_AMOUNT_IN",
            ..
        }
    ));

    // Missing config file
    let cfg_err = load_config(Path::new("config/does_not_exist.json")).unwrap_err();
    assert!(matches!(cfg_err, DexError::Io(_)));

    // Invalid config bounds
    let bad_cfg = EngineConfig {
        max_hops: 0,
        ..EngineConfig::default()
    };
    assert!(matches!(
        bad_cfg.validate(),
        Err(DexError::Validation {
            code: "INVALID_MAX_HOPS",
            ..
        })
    ));

    // Price impact edge check
    assert_eq!(compute_price_impact_bps(1000, 950), 500);
    assert_eq!(compute_price_impact_bps(1000, 1000), 0);
}
