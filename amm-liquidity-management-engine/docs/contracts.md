# Data Contracts — AMM Liquidity Management Engine

**Schema version:** `1.0.0` (`amm_engine.models.SCHEMA_VERSION`)

## 1. Units and Numeric Conventions

| Quantity | Representation | Units | Notes |
|---|---|---|---|
| Token amounts (`amount0`, `amount1`, `amount_in`, fees) | `int` (serialized as integer strings in JSON) | Atomic base units (e.g., `10^18` for WETH, `10^6` for USDC, `10^8` for WBTC) | Exact arbitrary-precision integers; never floats |
| Square-root price (`sqrt_price_x96`) | `int` (JSON string) | Q64.96 fixed-point: $\lfloor \sqrt{P_{\text{raw}}} \cdot 2^{96} \rfloor$ | $P_{\text{raw}} = P_{\text{human}} \cdot 10^{\text{dec}_1 - \text{dec}_0}$ |
| Fee growth accumulators | `int` | Q128.128 fixed-point, mod $2^{256}$ | Uniswap v3 modular wrap semantics |
| Fee rate (`fee_pips`) | `int` | Hundredths of a bip ($10^{-6}$) | Valid range `[0, 999999]`; e.g., `0` = 0%, `500` = 0.05%, `3000` = 0.30% |
| Ticks (`tick`, `tick_lower`, `tick_upper`) | `int` | Discrete log-price index ($1.0001^{\text{tick}}$) | Bounds `[-887272, 887272]`; position ticks must align to `tick_spacing` |
| Valuation / P&L / Gas cost | `Decimal` (JSON string) | Human units of `token1` (numeraire) | Marked at current pool `human_price` |
| Timestamps (`timestamp_s`) | `int` | Unix epoch seconds (UTC) | Must be non-negative and monotonically non-decreasing in a swap stream |
| Block numbers (`block_number`) | `int` | Chain block height | Must be non-negative and monotonically non-decreasing |
| Chain finality (`finality`) | Enum string | `finalized`, `safe`, `confirmed`, `pending` | When `pool.require_finalized = true`, any non-`finalized` swap is rejected |

## 2. Canonical Input Schema (Scenario Fixture JSON)

```json
{
  "schema_version": "1.0.0",
  "scenario_id": "string",
  "description": "string",
  "pool": {
    "pool_id": "string (non-empty)",
    "chain_id": 1,
    "venue": "uniswap_v3_sim | uniswap_v3_mock | clmm_offline",
    "token0": {"symbol": "WETH", "decimals": 18, "address": "0x..."},
    "token1": {"symbol": "USDC", "decimals": 6, "address": "0x..."},
    "fee_pips": 500,
    "tick_spacing": 10,
    "initial_sqrt_price_x96": "3543191142285914205922034",
    "background_liquidity": "900000000000000000",
    "require_finalized": true
  },
  "initial_position": {
    "tick_lower": -201520,
    "tick_upper": -199120,
    "liquidity": "optional integer string (exclusive with amount0/amount1)",
    "amount0": "optional integer string",
    "amount1": "optional integer string"
  },
  "cost_model": {
    "gas_units_burn_mint": 280000,
    "gas_units_swap": 120000,
    "gas_price_gwei": "25",
    "native_token_price_in_token1": "2000",
    "rebalance_swap_fee_pips": 500,
    "rebalance_slippage_bps": "2"
  },
  "swaps": [
    {
      "event_id": "unique-non-empty-string",
      "timestamp_s": 1700003600,
      "block_number": 18500300,
      "zero_for_one": true,
      "amount_in": "1000000000000000000",
      "sqrt_price_limit_x96": "0",
      "finality": "finalized"
    }
  ]
}
```

> Note: `pool.initial_price` (human Decimal string) is accepted as an alternative to `pool.initial_sqrt_price_x96` and is deterministically converted at the adapter boundary.

## 3. Canonical Output Contract (`SimulationResult`)

Every simulation returns a `SimulationResult` (serializable via `.to_dict()`) containing:

- `schema_version`: `"1.0.0"`
- `run_id`: Stable identifier `run-<12-hex-chars>` derived from SHA-256 over canonicalized inputs
- `input_hash`: Full SHA-256 hex digest of pool, policy, cost model, initial capital, and swap sequence
- `metrics`: `EvaluationMetrics` (initial value, final inventory value, total fee income, gas cost, swap cost, total rebalance cost, final HODL value, final IL vs HODL, net value, net P&L, net return %, HODL return %, P&L vs HODL, excess return %, time-in-range %, rebalance count, max drawdown %)
- `diagnostics`: `DiagnosticCounters` (`swaps_processed`, `tick_boundary_crossings`, `steps_in_range`, `steps_out_of_range`, `rebalances_executed`, `rebalances_skipped_cooldown`, `zero_fee_swaps`, `warnings`)
- `rebalances`: Ordered list of `RebalanceEvent` records with exact before/after base-unit balances and gas/swap costs
- `snapshots`: Ordered list of `PositionSnapshot` records (step 0 through step N)

## 4. Validation Errors and Stable Error Codes

All validation, config, state, and unsupported-operation failures raise subclasses of `AMMEngineError` with machine-readable JSON serialization (`{"error_code", "message", "details"}`) and CLI exit code `2`:

| Error Class | Code | Trigger Condition |
|---|---|---|
| `AMMValidationError` | `INVALID_TICK_ORDER` | `tick_lower >= tick_upper` |
| `AMMValidationError` | `TICK_SPACING_MISALIGNED` | `tick_lower % tick_spacing != 0` or `tick_upper % tick_spacing != 0` |
| `AMMValidationError` | `TICK_OUT_OF_BOUNDS` | Tick outside `[-887272, 887272]` |
| `AMMValidationError` | `INVALID_FEE_PIPS` | `fee_pips < 0` or `fee_pips >= 1_000_000` |
| `AMMValidationError` | `TOKEN_DECIMALS_OUT_OF_RANGE` | `decimals < 0` or `decimals > 30` |
| `AMMValidationError` | `UNFINALIZED_EVENT` | Non-`finalized` swap when `pool.require_finalized=True` |
| `AMMValidationError` | `INVALID_SWAP_AMOUNT` | `amount_in <= 0` or non-integer |
| `AMMValidationError` | `DUPLICATE_EVENT_ID` | Repeated `event_id` in swap stream |
| `AMMValidationError` | `NON_MONOTONIC_TIMESTAMP` / `NON_MONOTONIC_BLOCK` | Out-of-order swap timestamps or blocks |
| `AMMValidationError` | `INSUFFICIENT_INITIAL_CAPITAL` | Initial budget cannot mint at least 1 unit of liquidity |
| `AMMUnsupportedError` | `UNSUPPORTED_VENUE` / `UNSUPPORTED_PROTOCOL` / `UNSUPPORTED_POLICY_TYPE` | Live RPC venue or unknown protocol/policy |
| `AMMConfigError` | `MISSING_CONFIG_FILE` / `MISSING_FIXTURE_FILE` / `MALFORMED_JSON` | Missing or unreadable config/fixture |

## 5. Fixture Inventory

| Fixture | Category | Purpose |
|---|---|---|
| `data/fixtures/reference_hand_calculated.json` | Valid / Oracle | Hand-calculated 18/18 equal-decimal reference fixture |
| `data/fixtures/boundary_crossing_swaps.json` | Boundary | Multi-swap path crossing below `tick_lower`, above `tick_upper`, and returning |
| `data/fixtures/zero_fee_no_price_change.json` | Integration | Zero-fee price excursion and round-trip verification |
| `data/fixtures/decimal_precision_edge.json` | Boundary | Asymmetric WBTC (8) / USDC (6) decimals with dust and medium swaps |
| `data/fixtures/policy_comparison_path.json` | Evaluation | Seeded (`seed=42`) 120-step WETH/USDC swap stream |
| `data/fixtures/invalid_inputs.json` | Invalid | 8 negative validation cases covering schema, ticks, finality, venue, decimals |
