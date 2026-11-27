# Data Contracts — DEX Aggregation Engine

**Schema version:** `1.0.0` (strictly validated on both `EngineConfig` and `ScenarioFixture`; unsupported versions fail with `UNSUPPORTED_SCHEMA_VERSION`).

## 1. Units and Precision Conventions

| Domain Quantity | Representation | Encoding in JSON | Notes |
|---|---|---|---|
| Token amounts (`amount_in`, `amount_out`, `min_amount_out`) | Exact integer base units (`u128`) | Integer (or decimal string for `PoolState` reserves/liquidity) | Never floating point; scaled by `10^token.decimals` |
| Pool reserves & CL liquidity (`reserve0`, `reserve1`, `active_liquidity`, `liquidity_net`) | `u128` / `i128` | Decimal string (deserializer accepts string or integer) | Prevents IEEE-754 precision loss above $2^{53}$ in JSON tools |
| Concentrated liquidity price (`sqrt_price_x96`) | `U256` ($\sqrt{P} \cdot 2^{96}$) | Decimal string | $P = \text{raw token1} / \text{raw token0}$ |
| Fee tier (`fee_ppm`) | Parts per million (`u32`) | Integer (`0..999_999`) | `100` = 1 bp (0.01%), `500` = 5 bps, `3000` = 30 bps |
| Slippage & price impact | Basis points (`u32`) | Integer (`0..=10_000`) | `50` = 0.50% |
| Gas price (`gas_price_wei`) | Wei per gas unit (`u128`) | Integer | `20_000_000_000` = 20 gwei |
| Native-to-out conversion (`native_token_price_in_out_e18`) | Whole `token_out` per 1.0 native token scaled by $10^{18}$ (`u128`) | Integer | Combined with `native_token_decimals` and `token_out.decimals`; gas cost rounds UP |
| Timestamps (`timestamp_ms`, `updated_at_ms`, `valid_until_ms`) | Unix epoch milliseconds (`u64`) | Integer | Monotonicity checked (`updated_at_ms <= chain_state.timestamp_ms`) |
| Block numbers (`block_number`, `updated_at_block`, `valid_until_block`) | Unsigned block height (`u64`) | Integer | Lag checked (`0 <= block_number - updated_at_block <= max_block_lag`) |
| Chain finality (`finality`) | Enum | `"unconfirmed" \| "latest" \| "safe" \| "finalized"` | Ordered `unconfirmed < latest < safe < finalized` |

## 2. Input Contracts

### 2.1 `EngineConfig` (`config/default.json`)

```json
{
  "schema_version": "1.0.0",
  "max_hops": 3,
  "max_candidate_paths": 32,
  "max_splits": 4,
  "split_granularity": 20,
  "max_staleness_ms": 15000,
  "max_block_lag": 3,
  "min_finality": "latest",
  "allow_partial_fill": false,
  "quote_ttl_ms": 30000,
  "quote_ttl_blocks": 2,
  "seed": 42
}
```

Bounds validated by `EngineConfig::validate()`:
- `max_hops`: `1..=6`
- `max_candidate_paths`: `1..=256`
- `max_splits`: `1..=8`
- `split_granularity`: `1..=100`

### 2.2 `ScenarioFixture` (`data/fixtures/*.json`)

Required top-level fields:
- `schema_version`: `"1.0.0"`
- `fixture_id`: non-empty identifier string
- `description`: human-readable description
- `chain_state`: `{ chain_id, block_number, timestamp_ms, finality }`
- `tokens`: non-empty array of `{ id, symbol, decimals }` (unique `id`, `decimals <= 36`)
- `pools`: array of `PoolSnapshot` with unique `id`, known distinct `token0`/`token1`, `fee_ppm < 1_000_000`, and internally tagged `state`:
  - `{"kind": "constant_product", "reserve0": "...", "reserve1": "..."}`
  - `{"kind": "concentrated_liquidity", "sqrt_price_x96": "...", "current_tick": i32, "active_liquidity": "...", "tick_spacing": i32 (>0), "gas_per_tick_cross": u64, "ticks": [{ tick, sqrt_price_x96, liquidity_net }]}` (strictly ascending ticks and `sqrt_price_x96`)
- `request`: `{ request_id, token_in, token_out, amount_in (>0), max_slippage_bps (<=10_000), min_amount_out (optional), gas_quote, quote_expiry_ms (optional), quote_expiry_block (optional) }`

## 3. Output Contracts

### 3.1 `RouteQuote`
- Stable deterministic identifier: `quote_id` (`qt-<16-hex-sha256>`), derived from `request_id`, `pool_state_checksum`, canonical route allocation key, gross/net output, and expiry bounds.
- Explicit output and cost accounting: `gross_amount_out`, `gas_cost_out_units`, `net_amount_out`, `min_amount_out`, `spot_amount_out`, `price_impact_bps`, and full `gas_summary`.
- Explicit expiry bounds: `quoted_at_ms`, `quoted_at_block`, `valid_until_ms`, `valid_until_block`.
- Structured `legs[]` -> `hops[]` breakdown plus `diagnostics` counters and `events[]`.

### 3.2 `ExecutionReceipt`
- Stable deterministic identifier: `execution_id` (`ex-<16-hex-sha256>`).
- Realized vs quoted accounting: `quoted_gross_out`, `realized_gross_out`, `min_amount_out`, `realized_gas_units`, `realized_gas_cost_out`, `realized_net_out`, `slippage_vs_quote_bps`.
- Audit checksums: `pre_state_checksum` and `post_state_checksum` (SHA-256 of canonical `MarketState::pools`).

### 3.3 `SimulationReport`
Bundles `metadata` (`crate_name`, `crate_version`, `schema_version`, `target_os`, `target_arch`, `offline_mode`), `fixture_id`, `config`, `quote`, `execution`, and optional `oracle_comparison`.

## 4. Validation & Runtime Error Codes

| Error Variant / Code | Trigger Condition | State Effect |
|---|---|---|
| `Validation(UNSUPPORTED_SCHEMA_VERSION)` | `schema_version != "1.0.0"` | Rejected before routing |
| `Validation(ZERO_AMOUNT_IN)` | `amount_in == 0` | Rejected before routing |
| `Validation(IDENTICAL_SWAP_TOKENS)` | `token_in == token_out` | Rejected before routing |
| `Validation(UNKNOWN_TOKEN / DUPLICATE_POOL / UNSORTED_TICKS)` | Malformed fixture or pool topology | Rejected before routing |
| `Validation(INVALID_MAX_HOPS / INVALID_MAX_SPLITS / ...)` | Out-of-bounds `EngineConfig` | Rejected before routing |
| `StalePool` / `InsufficientFinality` | Pool age `> max_staleness_ms`, block lag `> max_block_lag`, future timestamp, or `finality < min_finality` | Pool skipped with diagnostic event; fails if no eligible pools remain |
| `DepletedLiquidity` | Zero reserve/liquidity, tick-range exhaustion, or zero integer output | Pool skipped or leg fails |
| `NoViableRoute` | No eligible path within `max_hops` | Quote fails cleanly |
| `QuoteExpired` | Execution `timestamp_ms > valid_until_ms` or `block_number > valid_until_block` | Atomic no-op (state unchanged) |
| `PartialRouteFailure` | Any leg/hop fails during multi-leg execution (missing, stale, depleted) | Atomic rollback (all pools unchanged) |
| `SlippageExceeded` | `realized_gross_out < min_amount_out` (or explicit request `min_amount_out` unachievable) | Atomic rollback (all pools unchanged) |

## 5. Provided Fixtures

| Fixture | Category | Purpose |
|---|---|---|
| `data/fixtures/hand_calculated.json` | Valid / Reference | Single V2 pool with closed-form hand-calculated output |
| `data/fixtures/reference_scenario.json` | Valid / Reference | 4 tokens, 7 pools (V2 + V3 multi-tick + multi-hop DAI/WBTC) |
| `data/fixtures/small_graph_oracle.json` | Valid / Oracle | 4 tokens, 6 pools verified against exhaustive split-route oracle |
| `data/fixtures/decimal_mismatch.json` | Valid / Boundary | 0, 6, 8, and 18 decimal tokens + cross-decimal gas scaling |
| `data/fixtures/stale_and_depleted.json` | Boundary | Stale cheap pool + depleted pool + healthy fallback pool |
| `data/fixtures/invalid_zero_amount.json` | Invalid | Zero trade size verifying strict input validation |
