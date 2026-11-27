# Integration Boundaries — AMM Liquidity Management Engine

## 1. Adapter Separation

All external formats and offline data generators live under `src/amm_engine/adapters/` and conform to `MarketDataAdapter`:

- `JsonFixtureAdapter`: Reads versioned JSON fixtures from disk and parses integer strings into canonical `PoolConfig`, `TickRange`, `SwapEvent`, and `RebalanceCostModel`.
- `UniswapV3MockAdapter`: Normalizes Uniswap v3-shaped signed swap log records (`amount0`, `amount1`, `blockNumber`, `blockTimestamp`, `finality`) into canonical `SwapEvent` objects without making RPC calls or holding private keys.
- `SyntheticSwapGenerator`: Generates deterministic seeded swap streams and price-targeted swap sequences for offline research.

Core domain modules (`math_clmm.py`, `pool.py`, `policies.py`, `engine.py`) have **zero filesystem, network, or venue-SDK imports**.

## 2. Neighboring `Trading-DeFi` Repository Interfaces

Sibling projects live at the root of `Trading-DeFi` as independent implementations (zero cross-project imports):

| Sibling Project | Potential Future Integration Interface | Recommended Boundary Pattern |
|---|---|---|
| `on-chain-market-data-platform/` | Upstream normalized swap log feed (`event_id`, `block_number`, `timestamp_s`, `finality`, integer `amount0`/`amount1`) | Implement a standalone `MarketDataAdapter` reading versioned Parquet/JSON exports; do not copy core math |
| `dex-aggregation-engine/` | Downstream quote/slippage estimation for rebalance swaps | Optional adapter supplying `RebalanceCostModel` parameters or swap execution quotes |
| `cex-dex-execution-simulator/` | Hedging / delta-neutral LP evaluation (perp hedge leg alongside CLMM position) | Consume `PositionSnapshot` delta (`amount0` exposure) via JSON report export |
| `on-chain-yield-portfolio-manager/` | Portfolio-level allocation across multiple LP pools | Call `compare_policies()` / `run_simulation()` library API or consume `policy_comparison_report.json` |

## 3. Dependencies, Licensing, and Security Scope

- **Runtime dependencies:** None (Python 3.9+ standard library only; see `requirements.lock` and `pyproject.toml`).
- **License:** MIT (original implementation, zero copied third-party source code).
- **Private/proprietary code:** None. Zero dependencies on proprietary code, customer records, API keys, or funded wallets.
- **Production exclusions:** Live RPC providers, transaction signing, nonce/mempool management, and funded wallet execution are explicitly disabled and rejected with `UNSUPPORTED_VENUE` / `UNSUPPORTED_PROTOCOL`.
