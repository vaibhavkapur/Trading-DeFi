use dex_aggregation_engine::io::load_fixture;
use dex_aggregation_engine::{
    AtomicExecutionSimulator, ChainState, ConstantProductState, DexError, EngineConfig, Finality,
    MarketState, PoolState, Router,
};
use std::path::Path;

#[test]
fn stale_and_depleted_pools_are_skipped_with_diagnostics() {
    let fixture = load_fixture(Path::new("data/fixtures/stale_and_depleted.json")).unwrap();
    let market = MarketState::from_fixture(&fixture).unwrap();
    let cfg = EngineConfig::default();

    let quote = Router::new()
        .quote(&market, &fixture.request, &cfg)
        .unwrap();

    // The stale pool had better pricing and 1 bps fee, so skipping it proves staleness enforcement.
    assert_eq!(quote.diagnostics.pools_total, 3);
    assert_eq!(quote.diagnostics.pools_skipped_stale, 1);
    assert_eq!(quote.diagnostics.pools_skipped_depleted, 1);
    assert_eq!(quote.diagnostics.pools_eligible, 1);
    assert_eq!(quote.legs.len(), 1);
    assert_eq!(quote.legs[0].hops[0].pool_id, "fresh-healthy-pool");

    // Requiring Finalized when the only fresh pool is Safe must reject with NoViableRoute.
    let strict_cfg = EngineConfig {
        min_finality: Finality::Finalized,
        ..cfg
    };
    let err = Router::new()
        .quote(&market, &fixture.request, &strict_cfg)
        .unwrap_err();
    assert!(matches!(err, DexError::NoViableRoute { .. }));
}

#[test]
fn partial_route_failure_rolls_back_state_atomically() {
    let fixture = load_fixture(Path::new("data/fixtures/reference_scenario.json")).unwrap();
    let mut market = MarketState::from_fixture(&fixture).unwrap();
    let cfg = EngineConfig::default();

    let quote = Router::new()
        .quote(&market, &fixture.request, &cfg)
        .unwrap();
    assert!(
        quote.legs.len() >= 2,
        "reference scenario should produce a multi-leg split route, got {} legs",
        quote.legs.len()
    );

    // Corrupt/deplete the pool used by the LAST leg AFTER quoting, BEFORE execution!
    let doomed_pool_id = quote.legs.last().unwrap().hops[0].pool_id.clone();
    let pool = market.pools.get_mut(&doomed_pool_id).unwrap();
    match &mut pool.state {
        PoolState::ConstantProduct(cp) => {
            cp.reserve1 = 0;
        }
        PoolState::ConcentratedLiquidity(cl) => {
            cl.active_liquidity = 0;
        }
    }

    let pre_checksum = market.state_checksum();
    let pre_pools_clone = market.pools.clone();
    let exec_chain = market.chain_state.clone();

    let err = AtomicExecutionSimulator::new()
        .execute(
            &mut market,
            &quote,
            &exec_chain,
            &fixture.request.gas_quote,
            &cfg,
        )
        .unwrap_err();

    assert!(
        matches!(err, DexError::PartialRouteFailure { leg_index, .. } if leg_index == quote.legs.len() - 1),
        "expected PartialRouteFailure on last leg, got {err:?}"
    );
    // Atomic rollback invariant: leg 0's pool MUST NOT have been mutated!
    assert_eq!(market.state_checksum(), pre_checksum);
    assert_eq!(market.pools, pre_pools_clone);
}

#[test]
fn stale_reserve_update_between_quote_and_execution_fails_atomically() {
    let fixture = load_fixture(Path::new("data/fixtures/hand_calculated.json")).unwrap();
    let mut market = MarketState::from_fixture(&fixture).unwrap();
    let cfg = EngineConfig {
        quote_ttl_ms: 60_000,
        quote_ttl_blocks: 10,
        max_staleness_ms: 5_000,
        max_block_lag: 2,
        ..EngineConfig::default()
    };

    let quote = Router::new()
        .quote(&market, &fixture.request, &cfg)
        .unwrap();
    let pre_checksum = market.state_checksum();

    // Advance chain time by 10_000ms (still within quote_ttl_ms=60_000, but pool is now stale > 5_000ms).
    let later_chain = ChainState {
        timestamp_ms: market.chain_state.timestamp_ms + 10_000,
        block_number: market.chain_state.block_number + 1,
        ..market.chain_state.clone()
    };

    let err = AtomicExecutionSimulator::new()
        .execute(
            &mut market,
            &quote,
            &later_chain,
            &fixture.request.gas_quote,
            &cfg,
        )
        .unwrap_err();
    assert!(matches!(err, DexError::PartialRouteFailure { .. }));
    assert_eq!(market.state_checksum(), pre_checksum);
}

#[test]
fn quote_expiry_and_min_output_guard_enforced_atomically() {
    let fixture = load_fixture(Path::new("data/fixtures/hand_calculated.json")).unwrap();
    let mut market = MarketState::from_fixture(&fixture).unwrap();
    let cfg = EngineConfig::default();

    let quote = Router::new()
        .quote(&market, &fixture.request, &cfg)
        .unwrap();
    let pre_checksum = market.state_checksum();

    // 1. Expired timestamp
    let expired_time = ChainState {
        timestamp_ms: quote.valid_until_ms + 1,
        ..market.chain_state.clone()
    };
    assert!(matches!(
        AtomicExecutionSimulator::new().execute(
            &mut market,
            &quote,
            &expired_time,
            &fixture.request.gas_quote,
            &cfg,
        ),
        Err(DexError::QuoteExpired { .. })
    ));
    assert_eq!(market.state_checksum(), pre_checksum);

    // 2. Expired block
    let expired_block = ChainState {
        block_number: quote.valid_until_block + 1,
        ..market.chain_state.clone()
    };
    assert!(matches!(
        AtomicExecutionSimulator::new().execute(
            &mut market,
            &quote,
            &expired_block,
            &fixture.request.gas_quote,
            &cfg,
        ),
        Err(DexError::QuoteExpired { .. })
    ));
    assert_eq!(market.state_checksum(), pre_checksum);

    // 3. Adverse reserve move (2% worse WETH reserve) breaches 1% max_slippage_bps min_amount_out
    if let PoolState::ConstantProduct(cp) = &mut market.pools.get_mut("v2-hand-calc").unwrap().state
    {
        cp.reserve1 = cp.reserve1 * 98 / 100;
    }
    let moved_checksum = market.state_checksum();
    let exec_chain = market.chain_state.clone();
    let slip_err = AtomicExecutionSimulator::new()
        .execute(
            &mut market,
            &quote,
            &exec_chain,
            &fixture.request.gas_quote,
            &cfg,
        )
        .unwrap_err();
    assert!(matches!(slip_err, DexError::SlippageExceeded { .. }));
    assert_eq!(market.state_checksum(), moved_checksum);
}

#[test]
fn gas_aware_routing_collapses_split_when_gas_is_expensive() {
    let mut fixture = load_fixture(Path::new("data/fixtures/reference_scenario.json")).unwrap();
    let cfg = EngineConfig::default();

    // Small trade (2,000 USDC) with high gas price (200 gwei): splitting costs extra gas > slippage gain.
    fixture.request.amount_in = 2_000_000_000;
    fixture.request.gas_quote.gas_price_wei = 200_000_000_000;
    let market_high_gas = MarketState::from_fixture(&fixture).unwrap();
    let quote_high_gas = Router::new()
        .quote(&market_high_gas, &fixture.request, &cfg)
        .unwrap();
    assert_eq!(
        quote_high_gas.legs.len(),
        1,
        "high gas on small trade should prefer a single route"
    );

    // Large trade (200,000 USDC) with normal gas (20 gwei): splitting improves net output after gas.
    let large_fixture = load_fixture(Path::new("data/fixtures/reference_scenario.json")).unwrap();
    let market_large = MarketState::from_fixture(&large_fixture).unwrap();
    let quote_large = Router::new()
        .quote(&market_large, &large_fixture.request, &cfg)
        .unwrap();
    assert!(
        quote_large.legs.len() >= 2,
        "large trade should split across multiple venues to maximize net output"
    );
    // Verify split net output strictly beats best single-route net output.
    let single_only_cfg = EngineConfig {
        max_splits: 1,
        ..cfg
    };
    let single_quote = Router::new()
        .quote(&market_large, &large_fixture.request, &single_only_cfg)
        .unwrap();
    assert!(
        quote_large.net_amount_out > single_quote.net_amount_out,
        "split net_out ({}) must beat single-route net_out ({})",
        quote_large.net_amount_out,
        single_quote.net_amount_out
    );
}

#[test]
fn seeded_drift_stress_never_violates_min_out_and_is_reproducible() {
    let fixture = load_fixture(Path::new("data/fixtures/reference_scenario.json")).unwrap();
    let base_market = MarketState::from_fixture(&fixture).unwrap();
    let cfg = EngineConfig::default();
    let router = Router::new();
    let sim = AtomicExecutionSimulator::new();

    // Reproducibility check: two runs produce identical quote_id and JSON.
    let q1 = router.quote(&base_market, &fixture.request, &cfg).unwrap();
    let q2 = router.quote(&base_market, &fixture.request, &cfg).unwrap();
    assert_eq!(q1, q2);

    // Deterministic xorshift64 seeded from cfg.seed simulating 60 reserve-drift scenarios (-2%..+1%).
    let mut rng_state = cfg.seed ^ 0x9E37_79B9_7F4A_7C15;
    let mut succeeded = 0usize;
    let mut reverted = 0usize;

    for _ in 0..60 {
        rng_state ^= rng_state << 13;
        rng_state ^= rng_state >> 7;
        rng_state ^= rng_state << 17;
        // Drift in bps: [-200, +100]
        let drift_bps: i64 = (rng_state % 301) as i64 - 200;

        let mut drifted = base_market.clone();
        for pool in drifted.pools.values_mut() {
            match &mut pool.state {
                PoolState::ConstantProduct(ConstantProductState { reserve1, .. }) => {
                    let factor = (10_000i64 + drift_bps) as u128;
                    *reserve1 = (*reserve1 / 10_000) * factor;
                }
                PoolState::ConcentratedLiquidity(cl) => {
                    // Drift sqrtPriceX96 by ~drift_bps/2 to move spot price proportionally.
                    let half_factor = (20_000i64 + drift_bps) as u64;
                    cl.sqrt_price_x96 = dex_aggregation_engine::math::U256::mul_div_floor(
                        cl.sqrt_price_x96,
                        dex_aggregation_engine::math::U256::from_u64(half_factor),
                        dex_aggregation_engine::math::U256::from_u64(20_000),
                    )
                    .unwrap();
                }
            }
        }

        let pre = drifted.state_checksum();
        let chain = drifted.chain_state.clone();
        match sim.execute(&mut drifted, &q1, &chain, &fixture.request.gas_quote, &cfg) {
            Ok(receipt) => {
                succeeded += 1;
                assert!(
                    receipt.realized_gross_out >= receipt.min_amount_out,
                    "acceptance invariant violated: realized_gross_out < min_amount_out"
                );
                assert_ne!(receipt.pre_state_checksum, receipt.post_state_checksum);
            }
            Err(_) => {
                reverted += 1;
                assert_eq!(drifted.state_checksum(), pre);
            }
        }
    }

    assert!(succeeded > 0, "expected some drifted executions to succeed");
    assert!(reverted > 0, "expected adverse drift executions to revert");
}
