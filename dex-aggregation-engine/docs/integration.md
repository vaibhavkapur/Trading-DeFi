# Integration & Dependency Boundaries

## 1. Adapter Boundary

All venue/protocol quote mechanics sit behind the `PoolAdapter` trait in `src/adapters/mod.rs`:

```rust
pub trait PoolAdapter {
    fn kind(&self) -> &'static str;
    fn quote_and_transition(
        &self,
        pool: &PoolSnapshot,
        token_in: &str,
        token_out: &str,
        amount_in: u128,
        allow_partial_fill: bool,
    ) -> Result<AdapterQuote>;
}
```

Adding a new AMM curve (e.g., StableSwap/Curve invariant, Balancer weighted pool, or RFQ mock venue) requires:
1. Adding a variant to `PoolState` in `src/domain/mod.rs` and its validation rules in `validate_pool`.
2. Implementing `PoolAdapter` in `src/adapters/` with pure exact-integer math in `src/math/`.
3. Registering dispatch in `AdapterRegistry::quote_and_transition`.

No changes are needed in graph discovery (`discover_simple_paths`), split optimization (`Router`), exhaustive oracle (`solve_exhaustive_oracle`), or atomic execution (`AtomicExecutionSimulator`).

## 2. Sibling Repository Interfaces (`Trading-DeFi`)

Sibling project directories at the root of `Trading-DeFi`:
- `cex-dex-execution-simulator/`: can consume `dex-agg quote` or `dex-agg simulate` JSON outputs directly as a DEX execution leg adapter via subprocess or JSON file contract (`schema_version = "1.0.0"`), without copying Rust AMM math into Python.
- `amm-liquidity-management-engine/`: shares the same `ConstantProductState` and `ConcentratedLiquidityState` (`sqrt_price_x96`, `active_liquidity`, `ticks`) domain semantics; state snapshots can be exchanged over the documented JSON schema.
- `on-chain-market-data-platform/`: can feed normalized `PoolSnapshot` arrays with explicit `updated_at_ms`, `updated_at_block`, and `finality` fields directly into `ScenarioFixture` / `MarketState`.

This project intentionally has **zero runtime or build-time coupling** to sibling directories and contains no proprietary code.

## 3. Dependency Licenses & Provenance

All Rust dependencies are pinned via `Cargo.toml` and `Cargo.lock` and verified offline:

| Crate | Version (locked) | License | Purpose |
|---|---|---|---|
| `serde` | `1.0.229` | MIT OR Apache-2.0 | Typed JSON schema serialization/deserialization |
| `serde_json` | `1.0.154` | MIT OR Apache-2.0 | JSON fixture/config/report I/O |
| `thiserror` | `2.0.21` | MIT OR Apache-2.0 | Structured domain error definitions |
| `sha2` | `0.10.9` | MIT OR Apache-2.0 | Deterministic SHA-256 quote, execution, and state checksums |
| `hex` | `0.4.3` | MIT OR Apache-2.0 | Hex encoding for stable IDs and checksums |

Verification script (`scripts/verify_reference.py`) uses **Python 3 standard library only** (`json`, `math`, `pathlib`, `sys`).

## 4. Fixture Provenance

All fixtures in `data/fixtures/` are **100% synthetic educational/research snapshots** authored for this repository. They contain no live wallet addresses, no private keys, no real transaction hashes, no customer records, and no production RPC endpoints.

## 5. Production Scope Boundary

- Live EVM RPC / mempool integration, wallet signing, MEV protection, and on-chain router contracts are **explicitly out of scope and disabled**.
- Solidity testnet deployment (`forge` / `anvil`) is optional per `plan.md` and **not run** in this environment (Foundry is not installed; explicitly documented in `reports/acceptance.md`).
