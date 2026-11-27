# Data Contracts — CEX-DEX Execution Simulator

**Schema version:** `1.0.0`

All inputs and outputs are versioned JSON documents using exact integer atomic units for token amounts and canonical integer milliseconds for normalized event timestamps.

## 1. Units & Precision Semantics

| Quantity | Representation | Notes |
|---|---|---|
| Token amounts (`*_atomic`) | Non-negative Python `int` | Atomic units: e.g., `1 ETH = 1000000000000000000` (18 decimals), `1 USDC = 1000000` (6 decimals). |
| Prices (input JSON) | Decimal string (e.g. `"2000.50"`) | Parsed strictly to exact `price_e8` (`int`, scaled by `10^8`); rejected if precision exceeds `1e-8` or value `<= 0`. |
| Fees & slippage (`*_bps`) | Non-negative `int` | Basis points where `10_000 = 100%` (e.g., `30` = `0.30%`). |
| Gas price (`gas_price_wei`) | Non-negative `int` | Native token atomic units per gas unit (e.g., `20_000_000_000` = 20 gwei). |
| Timestamps | Non-negative `int` | Raw events accept `timestamp_ms` or `(timestamp, timestamp_unit)` where `timestamp_unit` ∈ `{"s", "ms", "us"}`. Normalized to `canonical_timestamp_ms = venue_timestamp_ms + clock_offsets_ms[venue]`. |

### Rounding Rules

- **CEX BUY gross quote & taker fee:** Rounded **up** (`ceil_div`) so buyer cost is never understated.
- **CEX SELL gross quote:** Rounded **down** (`floor`); taker fee rounded **up** (`ceil_div`).
- **DEX exact-in (`SELL` base):** Uniswap V2 integer floor formula `floor(amount_in * (10000 - fee_bps) * reserve_out / (reserve_in * 10000 + amount_in * (10000 - fee_bps)))`.
- **DEX exact-out (`BUY` base):** Uniswap V2 integer ceiling+1 formula `floor(reserve_in * amount_out * 10000 / ((reserve_out - amount_out) * (10000 - fee_bps))) + 1`.
- **Gas quote conversion:** Rounded **up** (`ceil_div`) from native atomic units to quote atomic units.

## 2. Configuration Schema (`config/*.json`)

Required fields:
- `schema_version` (`"1.0.0"`)
- `config_id` (non-empty string)
- `seed` (integer)
- `scheduler_backend` (`"stdlib_heap"` or `"simpy"`)
- `quote_max_age_ms` (`int >= 0`)
- `confirmation_blocks_required` (`int >= 1`)
- `block_time_ms` (`int > 0`)
- `settlement_timeout_ms` (`int > 0`)
- `venues`: map of `venue_name -> { venue_type: "cex"|"dex", taker_fee_bps?, maker_fee_bps?, lp_fee_bps?, chain_id?, default_gas_units?, withdrawal_settlement_ms? }`

Optional fields: `allow_partial_cex_fills`, `enforce_strict_decimals`, `clock_offsets_ms`, `stochastic`, `description`.

## 3. Scenario Fixture Schema (`data/fixtures/**/*.json`)

Required top-level fields:
- `schema_version`: `"1.0.0"`
- `scenario_id`: stable string identifier
- `tokens`: map of `symbol -> { decimals: int (0..36), chain_id?: int, address?: str }`
- `initial_balances`: map of `venue -> asset_symbol -> int (>= 0)`
- `events`: list of event objects:
  - `event_id` (unique string)
  - `event_type` ∈ `{"cex_book", "dex_pool", "gas_update", "intent", "chain_reorg", "block_tick"}`
  - `venue` (string)
  - `timestamp_ms` (or `timestamp` + `timestamp_unit`)
  - `sequence_no` (optional int for deterministic tie-breaking)
  - `payload` (event-specific JSON object)

## 4. Output Contract (`SimulationResult.to_dict()`)

Top-level fields:
- `schema_version`, `run_id`, `scenario_id`, `config_id`, `seed`, `scheduler_backend`
- `input_sha256`, `config_sha256`, `logical_output_sha256` (hashes logical fields excluding host `runtime_metadata`)
- `summary`: aggregated reconciliation counts, average/max settlement delay, explicit fees & gas, net quote PnL, net execution shortfall, and time-weighted inventory exposure
- `counters`: deterministic diagnostic counters (`events_processed`, `cex_fills`, `cex_rejections`, `dex_swaps_included`, `dex_swaps_finalized`, `chain_reorgs`, `stale_quote_rejections`, `inventory_rejections`, `settlement_timeouts`, etc.)
- `inventory_initial`, `inventory_final`: per `(venue, asset)` buckets `{ available, reserved, pending_in, pending_out, total_settled, projected_total }`
- `reconciliations`: list of per-intent records with `status` ∈ `{ RECONCILED, REJECTED_BOTH_LEGS, UNRESOLVED_ONE_LEG, UNRESOLVED_PENDING_FINALITY, UNRESOLVED_REORGED }`, `cex_leg`, `dex_leg`, `unresolved_reasons`, and exact integer cost breakdown
- `pending_settlements`, `exposure_history`, `venue_quotes`, `structured_logs`, `runtime_metadata`

## 5. Error Codes

| Exception Class | Error Code | Trigger |
|---|---|---|
| `ConfigError` | `CONFIG_ERROR` | Missing config file, malformed JSON, missing required keys, invalid timing params |
| `SchemaValidationError` | `SCHEMA_VALIDATION_ERROR` | Missing fixture keys, duplicate `event_id`, invalid price/decimal precision, missing state before intent |
| `DecimalMismatchError` | `DECIMAL_MISMATCH` | Venue book/pool/gas snapshot reports token decimals differing from `TokenRegistry` |
| `InsufficientInventoryError` | `INSUFFICIENT_INVENTORY` | Negative initial balance or attempt to reserve/debit beyond `available` |
| `InsufficientLiquidityError` | `INSUFFICIENT_LIQUIDITY` | Pool reserve is zero or swap output meets/exceeds output reserve |
| `StaleQuoteError` | `STALE_QUOTE` | Quote age exceeds `quote_max_age_ms` (recorded on rejected intent legs + counter) |
| `UnsupportedInputError` | `UNSUPPORTED_INPUT` | Unsupported `schema_version`, `venue_type`, `event_type`, `timestamp_unit`, `side`, or `scheduler_backend` |

## 6. Fixture Catalog

- **Valid (`data/fixtures/valid/`):**
  - `reference_atomic_arb.json` + `expected_reference_atomic_arb.json` (hand-calculated exact oracle)
  - `one_leg_reject.json` (FOK CEX reject vs. finalized DEX fill)
  - `delayed_confirmation_and_reorg.json` (unrecovered reorg + confirmation timeout)
  - `reorg_with_recovery.json` (reorg rollback + retry after gas spike)
  - `stale_quotes.json` (stale quote reject followed by fresh quote fill)
- **Invalid (`data/fixtures/invalid/`):**
  - `decimal_mismatch.json` (`DECIMAL_MISMATCH`)
  - `negative_inventory.json` (`INSUFFICIENT_INVENTORY`)
  - `unsupported_venue.json` (`UNSUPPORTED_INPUT`)
- **Boundary (`data/fixtures/boundary/`):**
  - `exact_liquidity_exhaustion.json` (IOC book depth cap + thin pool check)
  - `zero_available_inventory.json` (sequential intents exhausting available ETH without going negative)
