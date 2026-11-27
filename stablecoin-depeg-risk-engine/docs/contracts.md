# Data Contracts and Schemas

**Schema Version:** `1.0.0`  
**Scope:** Canonical input schemas, unit conventions, timestamp and finality semantics, validation error codes, and output contracts for `stablecoin-depeg-risk-engine`.

---

## 1. Unit and Timestamp Conventions

| Domain quantity | Canonical boundary representation | Conversion to domain decimal |
|---|---|---|
| Stablecoin price | `price_micro_usd: int` ($10^{-6}$ USD) | `Decimal(price_micro_usd) / Decimal(1_000_000)` |
| USD depth / reserve amounts | `*_usd_cents: int` ($10^{-2}$ USD) | `Decimal(cents) / Decimal(100)` |
| On-chain token reserves / supply | `*_units: int` + `decimals: int` (0–18) | `Decimal(units) / (Decimal(10) ** decimals)` |
| Basis points (outputs) | `float` (1 bp = 0.01% = $10^{-4}$) | `(price - peg_target) / peg_target * 10_000` |
| Timestamps | ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ` or explicit `+00:00`) | Parsed as timezone-aware UTC `datetime` |

**Timestamp semantics:**
- `source_timestamp`: Time emitted by the venue, oracle round, or block timestamp. **All freshness checks and alert evidence reference `source_timestamp`.**
- `ingest_timestamp`: Time received by the adapter. Must be $\ge$ `source_timestamp` (up to 5s clock skew tolerance).
- `evaluation_timestamp`: Logical clock at which indicators and alerts are evaluated. Age = `(evaluation_timestamp - source_timestamp).total_seconds()`.

**Chain finality enum (`ChainFinality`):**
- `finalized`: Irreversible on-chain finality or settled CEX quote (`chain_id = "offchain"`).
- `safe`: Probabilistic finality (excluded when `require_finalized_onchain = true`).
- `unconfirmed`: Mempool/head-block observation (always excluded from consensus when finalized required).
- `reorged`: Orphaned chain observation (always rejected).

---

## 2. Canonical Input Schemas

### 2.1 `RawPriceObservation`
| Field | Type | Constraints |
|---|---|---|
| `observation_id` | `str` | Non-empty unique identifier |
| `stablecoin` | `str` | Uppercase symbol registered in config (e.g. `USDC`, `USDT`, `DAI`) |
| `venue` | `str` | Non-empty venue identifier |
| `venue_type` | `enum` | `cex`, `dex`, `oracle` |
| `price_micro_usd` | `int` | Strictly positive (`> 0`), exact integer (booleans rejected) |
| `quote_depth_usd_cents` | `int` | Non-negative (`>= 0`), exact integer |
| `source_timestamp` | `str` | Timezone-aware ISO-8601 UTC timestamp |
| `ingest_timestamp` | `str` | Timezone-aware ISO-8601 UTC timestamp |
| `chain_id` | `str` | `"offchain"` or chain identifier (e.g. `"ethereum-mainnet"`) |
| `finality` | `enum` | `finalized`, `safe`, `unconfirmed`, `reorged` |
| `block_number` | `int \| null` | Required non-negative integer when `chain_id != "offchain"`, `null` when offchain |

### 2.2 `RawPoolDepthObservation`
| Field | Type | Constraints |
|---|---|---|
| `observation_id` | `str` | Non-empty unique identifier |
| `stablecoin` | `str` | Registered uppercase symbol |
| `venue` | `str` | Non-empty venue identifier |
| `pool_id` | `str` | Non-empty pool address or slug |
| `stablecoin_decimals` | `int` | `0 <= d <= 18` |
| `counter_decimals` | `int` | `0 <= d <= 18` |
| `stablecoin_reserve_units` | `int` | `>= 0`, exact integer |
| `counter_reserve_units` | `int` | `>= 0`, exact integer |
| `usable_depth_2pct_usd_cents` | `int` | `>= 0`, exact integer |
| `source_timestamp` | `str` | Timezone-aware ISO-8601 UTC timestamp |
| `chain_id` | `str` | Non-empty chain identifier |
| `finality` | `enum` | `finalized`, `safe`, `unconfirmed`, `reorged` |
| `block_number` | `int \| null` | Non-negative integer for on-chain pools |

### 2.3 `RawReserveAttestation`
| Field | Type | Constraints |
|---|---|---|
| `attestation_id` | `str` | Non-empty unique identifier |
| `stablecoin` | `str` | Registered uppercase symbol |
| `issuer` | `str` | Non-empty string |
| `auditor` | `str` | Non-empty string |
| `report_timestamp` | `str` | ISO-8601 UTC snapshot date of reserves |
| `published_timestamp` | `str` | ISO-8601 UTC publication timestamp (`>= report_timestamp`) |
| `token_decimals` | `int` | `0 <= d <= 18` |
| `circulating_supply_units` | `int` | Strictly positive (`> 0`) |
| `attested_reserves_usd_cents` | `int` | Non-negative (`>= 0`) |
| `liquid_reserves_usd_cents` | `int` | `0 <= liquid <= attested` |
| `scope_note` | `str` | Explicit limitation/scope disclosure |

### 2.4 `RedemptionStressRequest`
| Field | Type | Constraints |
|---|---|---|
| `scenario_id` | `str` | Non-empty identifier |
| `stablecoin` | `str` | Registered uppercase symbol |
| `redemption_wave_pct` | `float` | `(0.0, 1.0]` |
| `horizon_days` | `int` | `>= 1` and `<= 365` |
| `banking_rail_impairment_pct` | `float` | `[0.0, 1.0]` |
| `secondary_liquidity_shrink_pct` | `float` | `[0.0, 0.99]` |
| `seed` | `int` | Deterministic integer seed |
| `monte_carlo_trials` | `int` | `>= 1` and `<= 50_000` |

---

## 3. Validation Error Codes

All validation failures raise `ContractValidationError` with a structured `error_code` and `field` name (never silent coercion or silent success):

| Error code | Meaning |
|---|---|
| `ERR_MISSING_FIELD` | Required field absent or empty |
| `ERR_INVALID_TYPE` | Non-integer passed for integer boundary field (including `bool`/`float`), or wrong type |
| `ERR_NON_POSITIVE_VALUE` | Value must be `> 0` (e.g., `price_micro_usd`, `circulating_supply_units`) |
| `ERR_NEGATIVE_VALUE` | Value must be `>= 0` (e.g., reserves, depth cents) |
| `ERR_OUT_OF_RANGE` | Value violates domain bounds (e.g., `decimals > 18`, `redemption_wave_pct > 1.0`) |
| `ERR_INVALID_TIMESTAMP` | Malformed or timezone-naive timestamp |
| `ERR_INVALID_ENUM` | Unsupported `venue_type`, `finality`, or `operator` |
| `ERR_UNSUPPORTED_ASSET` | Stablecoin not configured in engine config |
| `ERR_INCONSISTENT_STATE` | Cross-field violation (e.g., `liquid_reserves > attested_reserves`, on-chain missing `block_number`, `published_timestamp < report_timestamp`) |
| `ERR_MISSING_CONFIG` | Configuration file missing, unreadable, or malformed JSON |

---

## 4. Output Contracts

### 4.1 `RiskIndicatorSnapshot`
Includes `snapshot_id` (deterministic SHA-256 prefix), `schema_version`, `stablecoin`, `evaluation_timestamp`, `latest_source_timestamp`, `consensus_price_usd`, `median_price_usd`, `peg_deviation_bps`, `abs_peg_deviation_bps`, `venue_spread_bps`, `venue_mad_bps`, `fresh_venue_count`, `expected_venue_count`, `missing_venues`, `stale_venues`, `quarantined_venues`, `unfinalized_venues`, `venue_coverage_ratio`, `aggregate_depth_usd`, `depth_drawdown_pct`, `max_pool_imbalance_ratio`, `slippage_proxy_bps`, `backing_ratio`, `liquid_reserve_ratio`, `attestation_age_days`, `attestation_caveat`, sub-scores, `composite_risk_score`, `risk_regime` (`NORMAL`, `ELEVATED`, `WARNING`, `CRITICAL`, `DEGRADED_DATA`), and `evidence_refs`.

### 4.2 `RiskAlert`
Every emitted alert contains:
- `alert_id`: deterministic content-addressed ID (`alt_<16-hex>`)
- `rule_id`, `severity` (`INFO`, `WARNING`, `CRITICAL`)
- `stablecoin`, `window_id`
- `source_timestamp`: latest contributing fresh source timestamp (or latest stale timestamp for `INSUFFICIENT_FRESH_QUORUM`)
- `evaluation_timestamp`
- `metric`, `observed_value`, `threshold`, `consecutive_windows`
- `message`
- `evidence`: structured dictionary linking observation IDs, per-venue source timestamps and prices, pool IDs/imbalances, attestation ID/age, and diagnostic flags.

---

## 5. Fixture Catalog

| Fixture file | Category | Purpose |
|---|---|---|
| `data/fixtures/reference_minimal.json` | Valid reference | Minimal deterministic input matching hand-calculated oracle |
| `data/fixtures/reference_expected.json` | Reference oracle | Expected values and explicit numerical tolerances |
| `data/fixtures/edge_cases.json` | Edge & failure | Stale source, manipulated outlier, missing venue, all-stale quorum failure, unfinalized on-chain quote |
| `data/fixtures/spike_vs_sustained.json` | Integration | 1-tick transient spike vs multi-tick sustained depeg |
| `data/fixtures/synthetic_redemption_stress.json` | Stress & boundary | Moderate, severe, and 95% boundary redemption waves + contagion matrix |
| `data/fixtures/labelled_backtest.json` | Evaluation | 12-window labelled dataset for false-alert rate measurement |
