# ADR-0001: Exact Fixed-Point Integer CLMM Core and Strict Adapter Boundary

- **Status:** Accepted
- **Date:** 2026-11-27
- **Context:** Project 27 — AMM Liquidity Management Engine (M1 Foundation)

## Context and Problem Statement

Concentrated-liquidity AMMs (Uniswap v3 style) operate over asymmetric token decimals (e.g., 18-decimal WETH paired with 6-decimal USDC, or 8-decimal WBTC paired with 6-decimal USDC) and enforce strict protocol-favorable rounding at mint, burn, swap, and fee collection boundaries. Using IEEE-754 `float` introduces precision drift, breaks dust-amount edge cases, and causes non-reproducible cross-platform discrepancies. Furthermore, coupling simulation logic to live RPC providers or third-party SDKs undermines offline reproducibility and introduces credential/security risks.

## Decision

1. **Exact integer core:** Implement all pool balances, liquidity deltas, Q64.96 square-root prices (`sqrt_price_x96`), Q128.128 fee accumulators (`fee_growth_*_x128`), and swap steps in pure Python arbitrary-precision `int` arithmetic.
2. **High-precision `Decimal` only at boundaries and oracle:** Use 80-digit `decimal.Decimal` strictly for `tick <-> sqrtPriceX96` conversion (paired with an exact 21-step binary search inverse), human-readable reporting/valuation, and an independent analytical oracle (`analytical_amounts_for_liquidity`, `analytical_impermanent_loss_ratio`) to verify fixed-point deviations.
3. **Zero external runtime dependencies:** Keep the core engine and test suite stdlib-only (Python 3.9+) so any developer or CI runner can reproduce all tests and reports offline from a clean checkout without network installs.
4. **Adapter boundary separation:** Isolate JSON fixture loading, synthetic swap generation, and mock Uniswap v3 log normalization inside `src/amm_engine/adapters/`, enforcing explicit `ChainFinality` checks and rejecting unsupported live venues.

## Consequences

- **Positive:** Bit-exact replay determinism across runs and platforms; < 1 wei deviation against continuous analytical formulas on reference fixtures; zero supply-chain/dependency drift; instantaneous offline test execution.
- **Negative / Trade-offs:** Pure-Python `int` swap replay is slower than compiled Rust/C++ for millions of swaps (acceptable for research prototypes of $10^2$–$10^5$ swaps; a Rust acceleration kernel can later sit behind the exact same contract).
- **Reversibility:** High — all public interfaces operate on typed dataclasses with exact integer fields, allowing a drop-in compiled math backend without changing contracts or fixtures.
