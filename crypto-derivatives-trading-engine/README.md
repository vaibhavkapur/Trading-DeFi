# Crypto Derivatives Trading Engine

Deterministic linear perpetual futures simulation engine with exact `Decimal` accounting, integer token-unit adapter boundaries, scheduled funding accrual, maintenance margin & liquidation transitions, double-entry reconciliation, and SQLite event-sourced replay.

> **Scope notice:** Independently developed educational/research prototype for offline simulation only. No live exchange connectivity, funded wallets, customer data, or credentials are included or supported.

## Core Capabilities

- **Linear Perpetual Accounting**: Open, scale-in (weighted average entry price), partial close (preserving entry price), full close, and position flip with arbitrary `contract_multiplier`, tick/lot validation, and atomic pre-trade initial margin checks.
- **Exact Precision & Finality Boundaries**: Zero binary `float` inputs (`ERR_FLOAT_REJECTED`); collateral enters via exact integer `TokenAmount(asset, raw_units, decimals)` with explicit `FinalityState` (`PENDING`, `CONFIRMED`, `FINALIZED`, `REORGED`).
- **Scheduled Funding & Symmetry**: Strict interval alignment (`timestamp_ms % funding_interval_ms == 0`), idempotent duplicate-funding deduplication on `(symbol, timestamp_ms)`, configurable `mark` or `index` basis, and exact `0.00000000` long/short funding symmetry under `ROUND_HALF_EVEN`.
- **Maintenance Margin & Liquidation State Machine**: Explicit transitions (`HEALTHY -> MARGIN_WARNING -> LIQUIDATING -> LIQUIDATED | INSOLVENT_SHORTFALL`), price-gap bad-debt tracking, and optional insurance fund absorption reconciled to zero discrepancy.
- **Auditable Ledger & SQLite Replay**: Append-only ledger with deterministic SHA-256 `state_hash` and `ledger_hash`, plus `SQLiteAuditStore.replay_run()` verifying exact replay fidelity.

## Quickstart & Setup

Requires **Python 3.9+** only (zero third-party runtime dependencies; uses `decimal`, `sqlite3`, `unittest`, `json`, `hashlib`, `logging`, `argparse`).

```bash
cd crypto-derivatives-trading-engine

# 1. Run the full automated test suite (14 tests)
python3 -m unittest discover -s tests -v

# 2. Run the reproducible offline demo with SQLite persistence & replay
python3 scripts/run_demo.py

# 3. Regenerate all versioned JSON reports and verify oracle + benchmark checks
python3 scripts/generate_reports.py
```

### CLI Usage

```bash
# Run a fixture scenario with explicit config and SQLite audit persistence
PYTHONPATH=src python3 -m crypto_derivatives.cli run \
  --fixture data/fixtures/reference_hand_calc.json \
  --config config/default.json \
  --sqlite reports/cli_audit.sqlite

# Deterministically replay a persisted run and verify exact hash identity
PYTHONPATH=src python3 -m crypto_derivatives.cli replay \
  --sqlite reports/cli_audit.sqlite \
  --run-id run_1d323740ec0bee13
```

## Example Observed Demo Output

Observed on Python `3.9.6` (`macOS-26.5.1-arm64`) using `config/default.json` and synthetic deterministic fixtures:

```text
Scenario: reference_hand_calc
  run_id:         run_1d323740ec0bee13
  state_hash:     dd84acc0514aebad08d48954...
  ledger_hash:    e1321a42adeb943f445f0e3f...
  replay_verified:True
  reconciled:     True (net_funding=0.00000000)
  liquidations:   0 | insurance_shortfall=0.00000000
  - acct_alice: status=HEALTHY wallet=9969.80000000 uPnL=2000.00000000 equity=11969.80000000
  - acct_bob: status=HEALTHY wallet=9995.20000000 uPnL=-2000.00000000 equity=7995.20000000

Scenario: integration_gap_shortfall_dup_funding
  run_id:         run_14b728975f240f3a
  replay_verified:True
  reconciled:     True (net_funding=0.00000000)
  liquidations:   1 | insurance_shortfall=2260.00000000
  - acct_long: status=INSOLVENT_SHORTFALL wallet=0.00000000 uPnL=0.00000000 equity=0.00000000
  - acct_short: status=HEALTHY wallet=20015.00000000 uPnL=8000.00000000 equity=28015.00000000

Scenario: boundary_partial_close_multiplier
  run_id:         run_35e900ab07bb1179
  replay_verified:True
  reconciled:     True (net_funding=0.00000000)
  - acct_mm: status=HEALTHY wallet=10833.48000000 uPnL=2250.00000000 equity=13083.48000000
```

## Project Layout & Documentation

- **Architecture & invariants:** [docs/architecture.md](docs/architecture.md)
- **Data contracts & error codes:** [docs/contracts.md](docs/contracts.md)
- **Ecosystem integration & license inventory:** [docs/integration.md](docs/integration.md)
- **Operator & developer runbook:** [docs/runbook.md](docs/runbook.md)
- **Architecture Decision Record:** [docs/adr/0001-decimal-accounting-and-ledger-architecture.md](docs/adr/0001-decimal-accounting-and-ledger-architecture.md)
- **Acceptance evidence report:** [reports/acceptance.md](reports/acceptance.md)
- **Machine-readable reports:** [reports/acceptance_summary.json](reports/acceptance_summary.json), [reports/reference_baseline.json](reports/reference_baseline.json), [reports/integration_scenarios.json](reports/integration_scenarios.json), [reports/benchmark_results.json](reports/benchmark_results.json)
- **CI validation workflow:** [../.github/workflows/crypto-derivatives-trading-engine.yml](../.github/workflows/crypto-derivatives-trading-engine.yml)

## Assumptions and Known Limitations

- **Linear perpetuals only:** Inverse (coin-margined) and quanto contracts are out of scope and explicitly rejected (`ERR_UNSUPPORTED_CONTRACT_TYPE`).
- **Simplified liquidation mechanics:** Accounts breaching maintenance margin (`equity <= MM`) undergo deterministic full position closure at current mark price with a flat `liquidation_fee_rate`. Tiered margin brackets, partial liquidation ladders, orderbook impact, and auto-deleveraging (ADL) are not modeled.
- **Persistence backend:** SQLite (`sqlite3`) is implemented and verified; PostgreSQL is not tested in this release.
- **Synthetic test inputs:** All benchmark measurements (`30,967.5 events/sec` over `567` events in `18.31 ms` on Apple Silicon / Python `3.9.6`) and acceptance tests operate on synthetic fixtures and fixed-seed simulations rather than live production exchange feeds.
