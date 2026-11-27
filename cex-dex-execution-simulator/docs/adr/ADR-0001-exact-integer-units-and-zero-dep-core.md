# ADR-0001: Exact Integer Token Arithmetic and Zero-Dependency Core Runtime

- **Status:** Accepted
- **Date:** 2026-11-27
- **Project:** `cex-dex-execution-simulator`

## Context

`plan.md` specifies Python (with optional Rust, SimPy, and Polars) and requires:
1. Exact integer token units at boundaries and explicit chain/finality state.
2. Offline reproducibility with deterministic fixtures and an independent hand-calculated reference oracle.
3. Clean execution on a fresh checkout without external network dependencies.

In floating-point (`float`) simulations, IEEE-754 representation errors accumulate across 18-decimal ERC-20 tokens (e.g., wei = $10^{18}$ exceeds `float64`'s 53-bit exact integer precision of ~$9 \times 10^{15}$) and cause silent rounding drift when reconciling inventory or comparing against Solidity AMM formulas. Additionally, requiring third-party wheels (`simpy`, `polars`) for core execution prevents running in strictly offline/air-gapped research environments.

## Decision

1. **Exact integer arithmetic in atomic units:**
   - All token balances, order sizes, AMM reserves, fees, and gas costs are stored and computed strictly as Python arbitrary-precision `int` in atomic token units.
   - Prices are parsed via `Decimal` at input boundaries into exact `1e8` fixed-point integers (`price_e8`).
   - AMM swaps implement the exact integer Uniswap V2 `getAmountOut` / `getAmountIn` formulas.
   - Conservative rounding (`ceil_div` on outflows/fees/gas, integer floor on inflows/outputs) prevents phantom rounding profit.

2. **Zero-dependency stdlib core with optional extras:**
   - Core simulation, scheduling (`stdlib_heap` deterministic priority queue), analytics, CLI, and `unittest` suite depend solely on Python 3.9+ stdlib.
   - `simpy` and `polars` are supported as optional extras in `pyproject.toml` (`[project.optional-dependencies]`) behind clean adapter boundaries (`SimPyEventScheduler`, `to_polars_dataframe`).
   - When optional packages are absent, reports explicitly mark those optional backends as not installed / not run rather than failing core simulation or silently claiming they ran.

## Consequences

- **Positive:** Zero rounding drift across 18-decimal tokens; exact zero-tolerance match against hand-calculated reference oracle; runs offline in milliseconds on any Python 3.9+ checkout.
- **Trade-off:** Tabular analytics return structured JSON/dicts by default unless `polars` is installed; callers wanting SimPy process composition must install the `.[simpy]` extra.
