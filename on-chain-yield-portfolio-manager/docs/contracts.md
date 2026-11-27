# Data Contracts — On-Chain Yield Portfolio Manager

**Schema Version:** `1.0.0`

## 1. Units, Types, and Timestamp Semantics

| Quantity | Representation | Type | Rounding Policy |
|---|---|---|---|
| Token balances, liquidity, supply caps, gas quote costs | Raw integer base units (`amount * 10^decimals`, e.g. `1 USDC = 1_000_000`) | Exact `int` (`>= 0`, `bool` rejected) | Yields `ROUND_FLOOR`; fees/gas `ROUND_CEILING` |
| Interest rates, weights, utilization, haircuts, fees | Integer basis points (`100 bps = 1.00%`, `10_000 bps = 100%`) | Exact `int` | Annualized APY `ROUND_HALF_EVEN` |
| Oracle USD price | Fixed-point USD scaled by `10^8` (`$1.00 = 100_000_000`) | Exact `int` (`> 0`) | Exact at boundary |
| Timestamps | ISO-8601 UTC with explicit timezone (`Z` or `+00:00`) | `str` | Naive timestamps rejected (`ERR_NAIVE_TIMESTAMP`) |
| Finality state | Enum: `"finalized"`, `"safe"`, `"pending"` | `FinalityState` | Non-finalized rejected if `require_finalized=true` |

## 2. Canonical Input Contracts

### 2.1 Run Configuration (`config/*.json`)

```json
{
  "schema_version": "1.0.0",
  "config_id": "default-balanced-v1",
  "horizon_days": 30,
  "compounding_periods_per_year": 365,
  "seed": 20260401,
  "execution_mode": "PAPER_ONLY",
  "approver_signoffs_required": 2,
  "constraints": {
    "max_protocol_weight_bps": 4500,
    "max_market_weight_bps": 3500,
    "min_idle_reserve_bps": 1000,
    "max_idle_reserve_bps": 5000,
    "max_pool_share_bps": 1000,
    "max_utilization_bps": 9000,
    "max_risk_tier": 3,
    "min_allocation_units": 5000000000,
    "require_finalized": true,
    "allow_paused_markets": false,
    "max_oracle_staleness_sec": 3600,
    "min_net_apy_bps": 50
  }
}
```

### 2.2 Lending Market Snapshot & Portfolio (`data/fixtures/*.json`)

- `schema_version`: Must equal `"1.0.0"`.
- `portfolio`:
  - `portfolio_id` (`str`), `as_of_utc` (`ISO-8601 UTC`), `base_asset` (`symbol`, `decimals <= 18`, `contract_address`), `idle_units` (`int >= 0`), `positions[]` (`market_id`, `principal_units`, `accrued_yield_units`, optional `locked_until_utc`).
  - Invariant: `portfolio.total_units = idle_units + sum(principal_units + accrued_yield_units) > 0`.
- `markets[]`:
  - Unique `market_id`, `protocol_id`, `venue_type`, `asset` (must match `portfolio.base_asset` symbol & decimals), `chain` (`chain_id`, `chain_name`, `block_number`, `block_timestamp_utc`, `finality`).
  - Rates & pool state: `supply_apr_bps`, `reward_apr_bps`, `protocol_fee_bps` (`0..10000`), `utilization_bps` (`0..10000`), `kink_utilization_bps`, `slope1_bps`, `slope2_bps`, `total_supply_units`, `total_borrow_units` (`<= total_supply_units`), `reserve_units`, optional `supply_cap_units`.
  - Gas costs (in quote asset base units): `entry_gas_units_quote`, `exit_gas_units_quote`, `rebalance_gas_units_quote`, `compound_gas_units_quote`.
  - `withdrawal`: `paused`, `available_liquidity_units`, optional `max_withdrawal_per_tx_units`, optional `max_withdrawal_per_epoch_units`, `epoch_duration_sec`, `cooldown_sec`, `exit_fee_bps`.
  - `risk`: `protocol_id`, `risk_tier` (`1..5`), `risk_score_bps` (`0..10000`), `audit_status`, `smart_contract_haircut_bps`, `depeg_sensitivity_bps`.
  - `oracle`: `asset_symbol`, `price_usd_e8` (`> 0`), `timestamp_utc`, `source`, `max_staleness_sec`, `is_available`.

### 2.3 Risk Scenario (`data/fixtures/stress_scenarios.json`)

- `scenario_id`, `name`, `description`, `seed`, `horizon_days`, `compounding_periods_per_year`, `redemption_demand_bps` (`0..10000`), `gas_multiplier_bps` (`> 0`).
- Per-market or wildcard (`"*"`) maps: `rate_shocks_bps`, `utilization_shocks_bps`, `liquidity_haircuts_bps`, `principal_loss_bps`.
- Lists: `paused_markets[]`, `missing_oracle_markets[]`.

## 3. Canonical Output Contracts

- **`AllocationPlan`:** Contains exact `total_portfolio_units`, `deployed_units`, `target_idle_units`, `conservation_delta_units` (must be `0`), `rounding_residual_units`, `total_gross_yield_units`, `total_protocol_fee_units`, `total_gas_cost_units`, `total_net_yield_units`, `portfolio_gross_apy_bps`, `portfolio_net_apy_bps`, `portfolio_risk_adjusted_apy_bps`, per-market `entries[]` (with `binding_constraints` and `exclusion_reason`), `protocol_weights_bps`, and `diagnostics`.
- **`StressWithdrawalReport`:** Contains `requested_redemption_units`, `redeemed_from_idle_units`, `redeemed_from_markets_gross_units`, `redeemed_from_markets_net_units`, `total_net_redeemed_units`, `total_exit_fee_units`, `total_gas_cost_units`, `total_principal_loss_units`, `total_unredeemable_units`, `redemption_shortfall_units`, `liquidity_coverage_bps`, `unredeemable_share_bps`, `stressed_portfolio_net_apy_bps`, and per-market `market_results[]` with explicit `reason_codes` (`PAUSED`, `ORACLE_MISSING`, `LIQUIDITY_EXHAUSTED`, `EPOCH_CAP`, `TX_CAP`, `COOLDOWN`, `POSITION_LOCKED`, `PRINCIPAL_LOSS_HAIRCUT`).
- **`PaperProposal`:** Content-addressed `proposal_id` (`prop-<sha256[:16]>`), `status="PENDING_APPROVAL"`, `execution_mode="PAPER_ONLY"`, `live_execution_disabled=true`, `approval_required=true`, `approver_signoffs_required`, `input_digest`, `config_digest`, ordered `actions[]` (`WITHDRAW` -> `DEPOSIT` -> `HOLD`), `policy_checks[]`, `stress_summaries[]`, `warnings[]`, and `disclaimer`.

## 4. Validation & Error Codes

| Error Class | Code | Trigger Condition |
|---|---|---|
| `UnsupportedInputError` | `ERR_SCHEMA_VERSION` | `schema_version != "1.0.0"` |
| `UnsupportedInputError` | `ERR_FINALITY_INSUFFICIENT` | Market finality is not `"finalized"` when `require_finalized=true` |
| `UnsupportedInputError` | `ERR_ASSET_MISMATCH` | Market asset symbol or decimals differ from portfolio base asset |
| `UnsupportedInputError` | `ERR_POLARS_NOT_INSTALLED` | Calling `to_polars_dataframe()` without optional `polars` installed |
| `ValidationError` | `ERR_NEGATIVE_AMOUNT` | Any balance, cap, gas cost, or rate bps is negative |
| `ValidationError` | `ERR_NON_INTEGER_UNIT` | Float or bool passed where an exact integer token unit is required |
| `ValidationError` | `ERR_BORROW_EXCEEDS_SUPPLY` | `total_borrow_units > total_supply_units` |
| `ValidationError` | `ERR_CONSERVATION_VIOLATION` | Internal principal conservation invariant fails |
| `OracleUnavailableError` | `ERR_ORACLE_MISSING` / `ERR_ORACLE_UNAVAILABLE` | Market oracle is `null` or `is_available=false` |
| `OracleUnavailableError` | `ERR_ORACLE_STALE` | Oracle age exceeds `min(constraints.max_oracle_staleness_sec, oracle.max_staleness_sec)` |
| `WithdrawalRestrictedError` | `ERR_WITHDRAWAL_PAUSED` / `ERR_WITHDRAWAL_COOLDOWN` / `ERR_POSITION_LOCKED` | Strict withdrawal check invoked on a paused, cooldown, or locked market |
| `InfeasibleAllocationError` | `ERR_INFEASIBLE_BOUNDS` | `min_idle_reserve_bps > max_idle_reserve_bps` (or rounded unit bounds invert) |
| `InfeasibleAllocationError` | `ERR_INFEASIBLE_CAPACITY` | Feasible deployable capacity across eligible markets is below minimum required deployment |
| `InfeasibleAllocationError` | `ERR_INFEASIBLE_PINNED_POSITIONS` | Existing unwithdrawable positions exceed `max_deployable_units` |
| `ConfigurationError` | `ERR_MISSING_CONFIG` / `ERR_MALFORMED_CONFIG` / `ERR_LIVE_EXECUTION_FORBIDDEN` | Config path missing, invalid JSON/fields, or `execution_mode != "PAPER_ONLY"` |

## 5. Fixture Inventory

- **Valid hand-calculated oracle:** `data/fixtures/reference_hand_calc.json`
- **Valid multi-protocol snapshot:** `data/fixtures/synthetic_lending_markets.json`
- **Raw venue adapter bundle:** `data/fixtures/raw_venue_payloads.json`
- **Deterministic stress scenarios:** `data/fixtures/stress_scenarios.json`
- **Invalid & boundary catalog:** `data/fixtures/invalid_fixtures.json`
