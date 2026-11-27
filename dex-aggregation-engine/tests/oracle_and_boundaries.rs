use dex_aggregation_engine::io::load_fixture;
use dex_aggregation_engine::{
    compare_router_to_oracle, ConcentratedLiquidityState, ConstantProductState, EngineConfig,
    Finality, GasQuote, MarketState, PoolSnapshot, PoolState, Router, ScenarioFixture, SwapRequest,
    TickLiquidity, Token, SUPPORTED_SCHEMA_VERSION,
};
use dex_aggregation_engine::math::U256;
use std::path::Path;

#[test]
fn router_matches_exhaustive_oracle_on_small_graph_within_tolerance() {
    let fixture = load_fixture(Path::new("data/fixtures/small_graph_oracle.json")).unwrap();
    let market = MarketState::from_fixture(&fixture).unwrap();
    // Use split_granularity=10 (10% chunks) and max_splits=3 for fast exhaustive enumeration.
    let cfg = EngineConfig {
        max_hops: 3,
        max_splits: 3,
        split_granularity: 10,
        ..EngineConfig::default()
    };

    let cmp = compare_router_to_oracle(&market, &fixture.request, &cfg, 1).unwrap();
    assert!(
        cmp.within_tolerance,
        "router net_out={} vs oracle net_out={} (shortfall {} bps > 1 bps); oracle plan={}",
        cmp.router_net_amount_out,
        cmp.oracle_net_amount_out,
        cmp.net_out_shortfall_bps,
        cmp.oracle_summary.best_plan_key
    );
    assert!(cmp.oracle_summary.paths_enumerated >= 4);
    assert!(cmp.oracle_summary.allocations_evaluated > 50);
}

#[test]
fn router_matches_exhaustive_oracle_on_reference_scenario() {
    let fixture = load_fixture(Path::new("data/fixtures/reference_scenario.json")).unwrap();
    let market = MarketState::from_fixture(&fixture).unwrap();
    let cfg = EngineConfig {
        max_hops: 3,
        max_splits: 3,
        split_granularity: 10,
        ..EngineConfig::default()
    };

    let cmp = compare_router_to_oracle(&market, &fixture.request, &cfg, 1).unwrap();
    assert!(
        cmp.within_tolerance,
        "router net_out={} vs oracle net_out={} (shortfall {} bps)",
        cmp.router_net_amount_out, cmp.oracle_net_amount_out, cmp.net_out_shortfall_bps
    );
}

#[test]
fn narrow_concentrated_pool_used_as_split_leg_even_when_100pct_exhausts_range() {
    // Construct a graph with:
    // 1) A very tight, ultra-low-fee V3 pool that CANNOT absorb 100% of a 100,000 USDC trade alone,
    //    but gives superior pricing on the first ~20-30%.
    // 2) A deep V2 pool that can absorb 100% at higher fee (30 bps).
    let fixture = ScenarioFixture {
        schema_version: SUPPORTED_SCHEMA_VERSION.into(),
        fixture_id: "narrow-v3-split-boundary".into(),
        description: "Narrow V3 pool exhausts at 100% but improves split route".into(),
        chain_state: dex_aggregation_engine::ChainState {
            chain_id: 31337,
            block_number: 500,
            timestamp_ms: 1_730_000_000_000,
            finality: Finality::Finalized,
        },
        tokens: vec![
            Token {
                id: "USDC".into(),
                symbol: "USDC".into(),
                decimals: 6,
            },
            Token {
                id: "WETH".into(),
                symbol: "WETH".into(),
                decimals: 18,
            },
        ],
        pools: vec![
            PoolSnapshot {
                id: "narrow-v3".into(),
                venue: "uniswap_v3_mock".into(),
                token0: "USDC".into(),
                token1: "WETH".into(),
                fee_ppm: 100,
                gas_estimate: 120_000,
                updated_at_ms: 1_730_000_000_000,
                updated_at_block: 500,
                finality: Finality::Finalized,
                state: PoolState::ConcentratedLiquidity(ConcentratedLiquidityState {
                    sqrt_price_x96: U256::from_dec_str("1771595571142957102961017161607276")
                        .unwrap(),
                    current_tick: 200311,
                    active_liquidity: 50_000_000_000_000_000,
                    tick_spacing: 10,
                    gas_per_tick_cross: 30_000,
                    ticks: vec![
                        TickLiquidity {
                            tick: 199500,
                            sqrt_price_x96: U256::from_dec_str(
                                "1701076006110891439028836776111360",
                            )
                            .unwrap(),
                            liquidity_net: 50_000_000_000_000_000,
                        },
                        TickLiquidity {
                            tick: 201500,
                            sqrt_price_x96: U256::from_dec_str(
                                "1880015980147644348329596566497468",
                            )
                            .unwrap(),
                            liquidity_net: -50_000_000_000_000_000,
                        },
                    ],
                }),
            },
            PoolSnapshot {
                id: "deep-v2".into(),
                venue: "uniswap_v2_mock".into(),
                token0: "USDC".into(),
                token1: "WETH".into(),
                fee_ppm: 3000,
                gas_estimate: 95_000,
                updated_at_ms: 1_730_000_000_000,
                updated_at_block: 500,
                finality: Finality::Finalized,
                state: PoolState::ConstantProduct(ConstantProductState {
                    reserve0: 5_000_000_000_000,
                    reserve1: 2_500_000_000_000_000_000_000,
                }),
            },
        ],
        request: SwapRequest {
            request_id: "req-narrow-v3".into(),
            token_in: "USDC".into(),
            token_out: "WETH".into(),
            amount_in: 100_000_000_000, // 100,000 USDC
            max_slippage_bps: 50,
            min_amount_out: None,
            gas_quote: GasQuote {
                gas_price_wei: 10_000_000_000,
                native_token_decimals: 18,
                native_token_price_in_out_e18: 1_000_000_000_000_000_000,
                base_tx_gas: 55_000,
            },
            quote_expiry_ms: None,
            quote_expiry_block: None,
        },
    };

    let market = MarketState::from_fixture(&fixture).unwrap();
    let cfg = EngineConfig {
        split_granularity: 20,
        max_splits: 2,
        ..EngineConfig::default()
    };

    let quote = Router::new()
        .quote(&market, &fixture.request, &cfg)
        .unwrap();

    // The narrow V3 pool must be included as a partial leg alongside deep-v2!
    assert_eq!(quote.legs.len(), 2);
    assert!(quote.legs.iter().any(|l| l.hops[0].pool_id == "narrow-v3"));
    assert!(quote.legs.iter().any(|l| l.hops[0].pool_id == "deep-v2"));

    // Must match exhaustive oracle exactly!
    let cmp = compare_router_to_oracle(&market, &fixture.request, &cfg, 0).unwrap();
    assert!(cmp.within_tolerance);
}
