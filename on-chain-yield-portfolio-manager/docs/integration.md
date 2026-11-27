# Integration Notes — On-Chain Yield Portfolio Manager

## 1. Adapter Boundaries

All external protocol and data representations terminate at `src/yield_pm/adapters.py`:

- `MarketSnapshotAdapter`: Abstract interface returning `List[LendingMarketSnapshot]`.
- `SyntheticFixtureAdapter`: Reads canonical `schema_version = "1.0.0"` JSON fixtures for deterministic offline research.
- `AaveV3SyntheticAdapter`: Normalizes Aave v3 reserve fields (`liquidity_rate_ray` in `1e27`, `total_atoken_supply`, `total_variable_debt`, `supply_cap_tokens`) and estimates gas cost in quote-asset base units.
- `CompoundV3SyntheticAdapter`: Normalizes Compound v3 Comet fields (`supply_rate_per_second_wad` in `1e18`, `total_supply_base`, `total_borrow_base`).
- `ERC4626VaultSyntheticAdapter`: Normalizes curated ERC-4626 vaults (`total_assets`, `deployed_assets`, `idle_liquidity`, `max_withdraw_per_epoch`, `exit_fee_bps`).
- `TabularExportAdapter`: Provides standard list-of-dict rows (`to_rows`) and an optional Polars DataFrame bridge (`to_polars_dataframe`) when `polars` is installed.

Core modules (`yield_model.py`, `allocator.py`, `stress.py`, `proposal.py`) never import venue-specific parsing logic or perform filesystem/network I/O.

## 2. Neighboring Projects in `Trading-DeFi`

Sibling project directories at the root of `Trading-DeFi` (each maintains its own standalone implementation and is **not** imported directly so this project remains independently runnable):

| Sibling Project Path | Implementation | Potential Future Adapter Contract |
|---|---|---|
| `on-chain-market-data-platform/` | Standalone Go service & indexer | Could supply canonical finalized market & oracle snapshots via a read-only `MarketSnapshotAdapter` implementation |
| `stablecoin-depeg-risk-engine/` | Standalone Python risk engine | Could supply dynamic `depeg_sensitivity_bps` and stress scenario `principal_loss_bps` overrides |
| `cex-dex-execution-simulator/` | Standalone Python simulator | Could estimate multi-hop swap/rebalance slippage if cross-asset rebalancing is added in a future phase |
| `amm-liquidity-management-engine/` | Standalone Python CLMM engine | Shares exact integer token accounting and zero-dependency stdlib core conventions |

No code is copied from sibling projects, and no dependency on proprietary repositories exists.

## 3. Dependencies & Licenses

| Component | Version / Constraint | License | Required? |
|---|---|---|---|
| Python Standard Library | `>=3.9` (tested on `3.9.6`) | PSF License | Required |
| `polars` | `>=0.20.0,<2.0.0` (locked `1.12.0` in `requirements.lock`) | MIT | Optional (`[polars]` extra) |
| `pytest` | `>=7.4.0,<9.0.0` (locked `8.3.3` in `requirements.lock`) | MIT | Optional (`[dev]` extra; `unittest` works out of the box) |

## 4. Compatibility & Out-of-Scope Boundaries

- **Supported Python:** 3.9+ (uses `from __future__ import annotations` and stdlib `typing`/`decimal`/`dataclasses`).
- **Excluded by design:** Live RPC providers, wallet private keys, transaction signers, mainnet/testnet broadcasting, and customer PII records. Any future production integration requires a separate security, operational, legal, and risk review.
