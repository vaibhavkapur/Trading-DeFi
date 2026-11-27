# ADR-0001: Exact Integer Boundary Representation, Strict Freshness Gating, and Offline-First Runtime

- **Status:** Accepted
- **Date:** 2026-11-27
- **Context:** Stablecoin Depeg Risk Engine (`stablecoin-depeg-risk-engine`)

## Context

Stablecoin risk monitoring combines heterogeneous off-chain exchange quotes, on-chain AMM pool reserves (with differing ERC-20 decimal precisions such as 6 for USDC/USDT and 18 for DAI), oracle feeds, and delayed issuer reserve attestations. Three failure modes frequently corrupt naive risk monitors:

1. **Floating-point rounding drift at ingestion boundaries** when parsing large token balances (up to $10^{29}$ wei for 18-decimal stablecoins).
2. **Stale or unfinalized data poisoning consensus prices**, causing false calm during an active depeg or false alerts from reorged/stale feeds.
3. **Environment fragility**, where optional heavy dependencies prevent offline verification and reproducible testing in air-gapped environments.

## Decision

1. **Exact integer units at ingestion boundaries**:
   - Prices enter as integer `price_micro_usd` ($10^{-6}$ USD per token).
   - USD liquidity and reserve totals enter as integer `*_usd_cents` ($10^{-2}$ USD).
   - On-chain token reserves and circulating supply enter as integer base units paired with explicit `decimals` (0–18).
   - Normalization converts integer boundary values using Python `decimal.Decimal` before computing dimensionless ratios and basis-point indicators.

2. **Explicit chain/finality state and strict freshness gating**:
   - Every observation carries `chain_id`, `finality` (`finalized`, `safe`, `unconfirmed`, `reorged`), `source_timestamp`, and `ingest_timestamp`.
   - Observations older than `max_price_age_seconds` / `max_pool_age_seconds` relative to `evaluation_timestamp` (or with negative age / future skew > 5s) are explicitly marked `STALE` and **never** enter fresh consensus calculations.
   - When `require_finalized_onchain = true`, on-chain observations not in `finalized` state are excluded from fresh consensus and logged in diagnostics.

3. **Zero-dependency core with optional Polars & FastAPI adapters**:
   - Core math, normalization, stress simulation, alert evaluation, SQLite persistence, CLI, and a standard-library HTTP API/dashboard run with Python 3.9+ stdlib only.
   - Optional `polars` and `fastapi` adapters are implemented behind clean adapter boundaries (`adapters/dataframe.py` and `api/app.py`) and activate automatically when installed via `pip install -e ".[full]"`. Runtime metadata always records which backend executed.

## Consequences

- **Positive:** Exact unit preservation at boundaries; deterministic replay across platforms; zero silent fallback to stale prices; full offline reproducibility.
- **Trade-off:** Standard-library tabular processing is slower than Polars on multi-million-row historical datasets; production-scale high-frequency ingestion would install the optional `polars` + `fastapi` extras.
