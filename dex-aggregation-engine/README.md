# DEX Aggregation Engine

Offline, cost-aware decentralized exchange (DEX) swap routing, split-route optimization, and atomic execution simulator implemented in Rust with exact integer arithmetic and an independent Python arbitrary-precision verifier.

> **Scope & Safety Notice:** This is an educational/research prototype operating strictly on **synthetic offline fixtures and mock pools**. It performs no live RPC calls, holds no funded wallets or credentials, and provides no live execution guarantees.

## Key Capabilities

- **Exact Integer AMM Adapters (`src/adapters/`, `src/math/`):**
  - Constant-product (`x * y = k`) adapter with parts-per-million fee tiers and invariant-preserving floor rounding.
  - Concentrated-liquidity (Q64.96 `sqrtPriceX96`) adapter supporting multi-tick crossing in both directions, tick-crossing gas accounting, and tick-range exhaustion detection.
  - Overflow-safe custom `U256` / `U512` arithmetic (`mul_div_floor`, `mul_div_ceil`) across arbitrary token decimals (`0..=36`).
- **Bounded Graph Search & Gas-Aware Split Optimizer (`src/routing/`):**
  - Deterministic cycle-free DFS up to `max_hops` with staleness, block-lag, finality, and depleted-liquidity filtering + structured diagnostics.
  - Dual probing (100% and 1-chunk) so narrow concentrated-liquidity ranges remain eligible split legs even if they exhaust at 100% of trade size.
  - Sequential cloned-state evaluation across split legs so shared intermediate pools never double-count liquidity.
  - Exact 2-way split grid + multi-way marginal net-output water-filling with local coordinate-ascent refinement maximizing `net_amount_out = gross_amount_out - gas_cost_out_units`.
- **Exhaustive Small-Graph Oracle (`src/routing/oracle.rs`):**
  - Enumerates all simple paths and integer split compositions on small graphs to verify router optimality within stated tolerance (`<= 1 bps`).
- **Atomic Execution Simulator (`src/execution/`):**
  - Enforces quote expiry (`valid_until_ms` & `valid_until_block`), execution-time finality/staleness, per-leg execution validity, and strict minimum-output guards (`realized_gross_out >= min_amount_out`).
  - Commits staged pool transitions only if every leg and guard passes; any partial failure or slippage breach atomically rolls back `MarketState` with SHA-256 checksum verification.

## Directory Layout

```text
dex-aggregation-engine/
├── Cargo.toml / Cargo.lock          # Pinned Rust crate & dependency lockfile
├── config/                          # Versioned EngineConfig files (v1.0.0)
├── data/fixtures/                   # Synthetic valid, boundary, oracle, and invalid fixtures
├── docs/                            # Architecture, contracts, integration, runbook, ADR 0001
├── reports/                         # Acceptance evidence & machine-readable JSON reports
├── scripts/                         # One-command demo runner & Python exact-math verifier
├── src/                             # Rust library + dex-agg CLI
├── tests/                           # Domain, integration, oracle, and CLI test suites
└── plan.md                          # Original implementation plan
```

## Quickstart

```bash
cd dex-aggregation-engine

# 1. Run the full test suite (17 unit, integration, oracle, and CLI tests)
cargo test --offline

# 2. Build the release binary and run the reproducible end-to-end demo + Python verifier
cargo build --release --offline
./scripts/run_demo.sh
```

*(Omit `--offline` on a fresh machine without pre-populated Cargo cache.)*

## Example Measured Output (Synthetic Fixtures)

All results below are **actual measured observations** on `macos/aarch64` (`rustc 1.99.0`, `Python 3.9.6`) executed against **synthetic fixtures** in `data/fixtures/`:

### 1. Full Multi-Venue Split Route (`data/fixtures/reference_scenario.json`, 200,000 USDC -> WETH)

- **Quote ID:** `qt-aeac7960b23ab0a8` | **Execution ID:** `ex-c462cc435feef0ba`
- **Split allocation (4 legs):**
  - `35%` (70,000 USDC) -> `univ3-usdc-weth-500` (5 bps concentrated liquidity): `34.093531087261713139 WETH`
  - `25%` (50,000 USDC) -> `univ2-usdc-dai -> univ2-dai-weth` (2-hop): `24.365501086870258724 WETH`
  - `25%` (50,000 USDC) -> `univ2-usdc-weth` (30 bps V2): `24.318852598970656389 WETH`
  - `15%` (30,000 USDC) -> `sushi-usdc-weth` (30 bps V2): `14.662627213365492087 WETH`
- **Gross Output:** `97440511986468120339` wei (`97.440512 WETH`)
- **Gas Assumptions:** `579,500` total gas (`55,000` base + `505,000` swaps + `19,500` multi-leg dispatch) @ `20 gwei` = `11590000000000000` wei (`0.011590 WETH`)
- **Net Output:** `97428921986468120339` wei (`97.428922 WETH`) | **Min-Out Guard (50 bps):** `96953309426535779737` wei
- **Price Impact:** `233 bps` | **Benchmark Latency (50 release runs):** mean `2,397 us` (min `2,030 us`, max `4,621 us`), 100% deterministic.

### 2. Exhaustive Small-Graph Oracle Check (`data/fixtures/small_graph_oracle.json`, 150,000 USDC -> WETH)

- **Router Net Out:** `71009680896957387329` wei (3 legs, including 1 V3 tick cross)
- **Exhaustive Oracle Net Out (4 paths, 202 allocations):** `71009680896957387329` wei (**0 wei / 0 bps shortfall**, target tolerance `<= 1 bps`)
- **Independent Python Exact-Math Verifier (`scripts/verify_reference.py`):** **0-wei deviation** across all 4 fixture reports (`hand_calculated`, `reference_scenario`, `small_graph_oracle`, `decimal_mismatch`).

## Documentation & Evidence

- [Acceptance Report](reports/acceptance.md) — Criterion-by-criterion mapping to test and benchmark evidence
- [Architecture](docs/architecture.md) — Mermaid component diagram, data flow, invariants, and trade-offs
- [Data Contracts](docs/contracts.md) — Schema `1.0.0`, units, error codes, and fixture catalog
- [Integration & Provenance](docs/integration.md) — Adapter boundaries, sibling interfaces, dependency licenses
- [Operator & Developer Runbook](docs/runbook.md) — CLI commands, replay verification, diagnostics, and recovery
- [ADR 0001](docs/adr/0001-architecture-and-exact-math.md) — Exact math, adapter isolation, and split optimization rationale

## Known Assumptions & Limitations

- **Quantized Split Grid:** Split weights are evaluated on a discrete grid (`1 / split_granularity`, default 5% increments) rather than continuous convex optimization.
- **Static Gas Model:** Per-hop gas estimates, tick-crossing overhead (`30,000` gas/tick), and multi-leg dispatch overhead (`6,500` gas/extra leg) are explicit synthetic assumptions configured per fixture, not live EVM trace gas measurements.
- **Offline Simulation Only:** Optional Solidity testnet deployment (`forge`/`anvil`) was not run (Foundry is not installed) and live on-chain RPC/wallet execution is intentionally excluded.
