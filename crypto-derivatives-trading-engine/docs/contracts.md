# Data Contracts — Crypto Derivatives Trading Engine

**Schema Version:** `1.0.0`

## 1. Units, Precision, and Timestamp Semantics

| Quantity | Wire Representation | Domain Representation | Notes |
|---|---|---|---|
| Collateral amounts | Exact integer `raw_units` + integer `decimals` (`0..18`) | `TokenAmount` -> `Decimal` | Eliminates float drift at chain/venue boundaries |
| Prices, quantities, rates | Exact decimal strings (e.g., `"50000.00"`) | `Decimal` | Binary JSON floats are rejected (`ERR_FLOAT_REJECTED`) |
| Accounting ledger amounts | Fixed-scale string (`quote_decimals`, default `8`) | `Decimal` quantized with `ROUND_HALF_EVEN` | Symmetric rounding guarantees exact long/short funding zero-sum |
| Timestamps | Non-negative integer `timestamp_ms` | UTC epoch milliseconds (`int`) | Monotonic non-decreasing ordering enforced by default |
| Identifiers | Deterministic strings (`run_*`, `led_*`, `liq_*`) | SHA-256 derived (`stable_id`) | Reproducible across machines and replays |

## 2. Input Contracts

### 2.1 Engine Configuration (`config/*.json`)
- `schema_version`: Must equal `"1.0.0"`.
- `precision`:
  - `quote_decimals` (`int`, `0..18`, default `8`, must be `>= settlement_decimals`)
  - `settlement_decimals` (`int`, `0..18`, default `6`)
  - `rate_decimals` (`int`, `0..18`, default `10`)
  - `rounding_mode`: One of `ROUND_HALF_EVEN`, `ROUND_HALF_UP`, `ROUND_DOWN`, `ROUND_UP`
- `policy`:
  - `funding_price_basis`: `"mark"` or `"index"`
  - `require_finalized_collateral`: `bool` (default `true`)
  - `enforce_strict_funding_schedule`: `bool` (default `true`; requires `timestamp_ms % funding_interval_ms == 0`)
  - `enforce_monotonic_timestamps`: `bool` (default `true`)
  - `margin_warning_factor`: Decimal string `> 1` (default `"1.25"`)
  - `absorb_bad_debt_via_insurance`: `bool` (default `true`)
  - `reconciliation_tolerance`: Decimal string `>= 0` (default `"0.00000000"`)
- `simulation`: `seed` (`int`), `sqlite_path` (`str`).

### 2.2 Contract Specification (`ContractSpec`)
Required fields:
- `symbol`, `base_asset`, `quote_asset`, `settlement_asset` (non-empty strings)
- `contract_type`: `"linear_perpetual"` (any other value raises `ERR_UNSUPPORTED_CONTRACT_TYPE`)
- `settlement_decimals`: integer in `[0, 18]`
- `contract_multiplier`: Decimal `> 0` (base asset units represented by 1 contract)
- `tick_size`, `lot_size`: Decimal `> 0`
- `initial_margin_rate`, `maintenance_margin_rate`: `0 < MMR < IMR <= 1`
- `maker_fee_rate`, `taker_fee_rate`, `liquidation_fee_rate`: `[0, 1)`
- `funding_interval_ms`: integer `> 0` (e.g., `28800000` for 8h)
- `max_funding_rate`: Decimal in `(0, 1)` (default `"0.01"`)

### 2.3 Canonical Domain Events
All events carry `event_type`, `event_id` (unique non-empty string), and `timestamp_ms` (`int >= 0`):

1. `collateral_transfer`: `account_id`, `direction` (`DEPOSIT` | `WITHDRAWAL`), `asset`, `raw_units` (`int > 0`), `decimals` (`int`), `finality` (`PENDING` | `CONFIRMED` | `FINALIZED` | `REORGED`), `chain_id`, `block_number`, `tx_hash`.
2. `price_tick`: `symbol`, `mark_price` (`> 0`), `index_price` (`> 0`).
3. `trade_fill`: `account_id`, `symbol`, `side` (`BUY` | `SELL`), `quantity` (`> 0`, multiple of `lot_size`), `price` (`> 0`, multiple of `tick_size`), `is_maker` (`bool`).
4. `funding_rate`: `symbol`, `funding_rate` (`|r| <= max_funding_rate`), optional `mark_price`, optional `index_price`.

## 3. Output Contract (`SimulationResult`)

Every completed run emits a versioned JSON object containing:
- Identity & reproducibility metadata: `run_id`, `engine_version`, `schema_version`, `config_hash`, `input_hash`, `state_hash`, `ledger_hash`, `runtime_env`.
- Observability: `counters` (`DiagnosticCounters`), `ledger_entry_count`.
- Domain state: `accounts` (each with `status`, `wallet_balance`, `unrealized_pnl`, `equity`, `total_notional`, `initial_margin_required`, `maintenance_margin_required`, `free_margin`, `margin_ratio`, and per-symbol `positions`), `liquidations`, `insurance_fund_shortfall`.
- Audit proof: `reconciliation` (`passed`, `tolerance`, `net_funding_across_accounts`, `total_bad_debt_absorbed`, and per-account discrepancy breakdowns).

## 4. Validation Errors

| Error Code | Exception Class | Trigger Condition |
|---|---|---|
| `ERR_CONFIG_NOT_FOUND` | `ConfigurationError` | Missing config file path |
| `ERR_CONFIG_INVALID_JSON` | `ConfigurationError` | Malformed config JSON |
| `ERR_UNSUPPORTED_ROUNDING` | `ConfigurationError` | Unknown rounding mode |
| `ERR_FLOAT_REJECTED` | `SchemaValidationError` | Binary float passed for numeric field |
| `ERR_UNSUPPORTED_CONTRACT_TYPE` | `UnsupportedFeatureError` | Non-linear contract (e.g., `inverse_perpetual`) |
| `ERR_NON_MONOTONIC_TIMESTAMP` | `TimestampOrderError` | `timestamp_ms < last_timestamp_ms` |
| `ERR_UNSCHEDULED_FUNDING_TIMESTAMP` | `SchemaValidationError` | `timestamp_ms % funding_interval_ms != 0` |
| `ERR_FUNDING_RATE_OUT_OF_BOUNDS` | `SchemaValidationError` | `|funding_rate| > max_funding_rate` |
| `ERR_LOT_SIZE_ALIGNMENT` | `SchemaValidationError` | Trade quantity not a multiple of `lot_size` |
| `ERR_TICK_SIZE_ALIGNMENT` | `SchemaValidationError` | Trade price not a multiple of `tick_size` |
| `ERR_INSUFFICIENT_INITIAL_MARGIN` | `InsufficientMarginError` | Risk-increasing trade leaves `equity < IMR` (atomic rollback) |
| `ERR_INSUFFICIENT_WITHDRAWABLE_MARGIN` | `InsufficientMarginError` | Withdrawal exceeds free margin or wallet balance |
| `ERR_LIVE_TRADING_DISABLED` | `UnsupportedFeatureError` | Any attempt to call live order submission |

## 5. Reference, Boundary, and Invalid Fixtures

- Valid reference (hand-calculated): `data/fixtures/reference_hand_calc.json`
- Integration (price gap, margin shortfall, pending finality, duplicate funding): `data/fixtures/integration_gap_shortfall_dup_funding.json`
- Boundary (partial close, fractional `0.1` and `10` contract multipliers): `data/fixtures/boundary_partial_close_multiplier.json`
- Invalid fixtures (`data/fixtures/invalid/`): `invalid_inverse_contract.json`, `invalid_float_price.json`, `invalid_non_monotonic.json`, `invalid_unscheduled_funding.json`
