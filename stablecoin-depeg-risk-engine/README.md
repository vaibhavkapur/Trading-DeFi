# Stablecoin Depeg Risk Engine

Offline educational and research prototype for monitoring stablecoin peg deviations, AMM liquidity stress, cross-venue dispersion, and issuer reserve attestation freshness using synthetic fixtures.

> **Scope:** Independently developed educational and research prototype using offline synthetic fixtures only. No live capital, funded wallets, customer records, or production credentials.

## Overview

The Stablecoin Depeg Risk Engine monitors stablecoin peg deviations, AMM liquidity stress, cross-venue dispersion, and issuer reserve attestation staleness using transparent multi-source indicators. It separates pure domain accounting from protocol/venue adapters, enforces strict freshness and finality gating (so **no stale price is ever treated as fresh**), runs fixed-seed redemption and contagion stress scenarios, evaluates configurable alerts with persistence/hysteresis, persists auditable runs to SQLite for deterministic replay, and publishes an evidence-linked HTML risk dashboard and REST API.

## Architecture at a Glance

- **Core domain (`src/stablecoin_depeg_risk/domain/`):** Pure, I/O-free normalization (`Decimal` conversion from exact integer boundary units), deviation/depth/dispersion/composite risk indicators, outlier/manipulation quarantine (median + MAD), persistence-gated alert rules, deterministic & seeded Monte Carlo redemption/contagion stress engine, and labelled alert backtester.
- **Adapters (`src/stablecoin_depeg_risk/adapters/`):** Offline fixture provider, SQLite persistence & replay repository (`RiskStorage`), and tabular export adapter (`polars` when installed, deterministic stdlib CSV fallback offline).
- **API & Dashboard (`src/stablecoin_depeg_risk/api/`):** Framework-agnostic `RiskApiController` powering both a zero-dependency `ThreadingHTTPServer` and an optional FastAPI app factory (`create_fastapi_app`), plus a self-contained offline HTML dashboard with clickable alert evidence payloads.

See [docs/architecture.md](docs/architecture.md), [docs/contracts.md](docs/contracts.md), [docs/integration.md](docs/integration.md), and [docs/adr/0001-exact-integer-boundaries-and-freshness-gating.md](docs/adr/0001-exact-integer-boundaries-and-freshness-gating.md).

## Quickstart & Local Setup

Core execution requires **Python 3.9+** only (zero third-party runtime dependencies required for offline validation). Optional `polars` and `fastapi` extras can be installed when online:

```bash
cd stablecoin-depeg-risk-engine

# Optional (when online): install Polars, FastAPI, Uvicorn, pytest, httpx
# pip install -e ".[full]"

# 1. Validate configuration & alert rules
PYTHONPATH=src python3 -m stablecoin_depeg_risk.cli validate-config

# 2. Run the full reproducible offline demo (writes reports/*.json, CSV, SQLite DB, dashboard.html)
python3 scripts/run_demo.py

# 3. Run full test suite & reproducibility check
bash scripts/validate.sh

# 4. Replay a persisted run from SQLite and verify exact determinism
PYTHONPATH=src python3 -m stablecoin_depeg_risk.cli replay --run-id run_8bf4211b258c2e7e

# 5. Start the local HTTP API & evidence-linked dashboard (http://127.0.0.1:8000/)
PYTHONPATH=src python3 -m stablecoin_depeg_risk.cli serve --host 127.0.0.1 --port 8000
```

## Example Measured Demo Output (Synthetic Fixtures)

All metrics below are **measured outputs from running `scripts/run_demo.py` on deterministic synthetic fixtures** (not live market observations):

- **Reference Oracle Verification (`reference_minimal.json`):** 27/27 indicator fields match the independent hand-calculated oracle with `abs_diff = 0.0` (e.g., USDC depth-weighted consensus `$0.9973`, peg deviation `-27.0 bps`, venue spread `20.0 bps`, venue MAD `5.0 bps`, aggregate depth `$96,000,000`, composite risk score `14.488095`, regime `NORMAL`). See [reports/baseline_comparison.json](reports/baseline_comparison.json).
- **Spike vs. Sustained Deviation (`spike_vs_sustained.json`):** Single-window 80 bps spike in `w02_temporary_spike` is suppressed (`0` false alerts); sustained depeg in `w05_sustained_confirmed` and `w06_sustained_deepening` emits `9` evidence-linked alerts, each carrying `source_timestamp`, `evaluation_timestamp`, and raw venue/pool/attestation evidence. SQLite replay confirms `replay_exact_match = true`. See [reports/alerts_output.json](reports/alerts_output.json).
- **Redemption & Contagion Stress (`synthetic_redemption_stress.json`, `seed=20261127`, 200 trials):**
  - Moderate 15% 5-day outflow: `19.60 bps` deterministic depeg (`$0.998040`), MC P99 `20.67 bps`.
  - Severe 35% outflow + 60% rail freeze: `326.52 bps` deterministic depeg (`$0.967348`), MC P99 `606.52 bps`, DAI contagion `-137.14 bps`, USDT contagion `-39.18 bps`.
  - Extreme 95% boundary run + 100% rail freeze: `3133.50 bps` deterministic depeg (`$0.686650`), reserve exhaustion on day `3`, boundary flags `RAIL_COMPLETELY_FROZEN`, `LIQUID_RESERVES_EXHAUSTED`. See [reports/stress_results.json](reports/stress_results.json).
- **Labelled Alert Backtest (`labelled_backtest.json`, 12 windows):**
  - Confusion matrix: `TP = 3`, `FP = 0`, `TN = 9`, `FN = 0`
  - **False-Alert Rate (FPR): `0.00%`**, Precision `100.0%`, Recall `100.0%`, Transient Spikes Suppressed `6`. See [reports/backtest_report.json](reports/backtest_report.json).

## Acceptance Evidence & Reports

- [reports/acceptance.md](reports/acceptance.md) — Every acceptance criterion and required test scenario mapped to measured evidence and explicit untested disclosures.
- [reports/dashboard.html](reports/dashboard.html) — Rendered standalone evidence-linked HTML risk dashboard.
- [reports/demo_run_summary.json](reports/demo_run_summary.json) — Versioned run metadata, diagnostic counters, and backend provenance.
- [docs/runbook.md](docs/runbook.md) — Operator/developer validation, diagnostics, and recovery instructions.

## Key Assumptions and Known Limitations

1. **Synthetic fixtures only:** All prices, pool reserves, attestations, and contagion weights in `data/fixtures/` are synthetic research data designed to test specific failure modes; they are not live market feeds or estimates of real issuer solvency.
2. **Reserve attestation limitations:** Public issuer attestations are delayed point-in-time snapshots with bounded scope. A passing backing ratio or freshness check is **never** a guarantee of solvency or par redemption.
3. **Stylized stress model:** The redemption and contagion stress engine models secondary slippage, fire-sale haircuts, and collateral spillover using configurable stylized equations and fixed-seed Gaussian perturbations; it does not capture endogenous bank-run reflexivity, legal stays, or multi-hop DeFi liquidation cascades.
4. **Offline environment extras:** Optional `polars` and `fastapi` adapters are implemented and documented, while offline validation verified the zero-dependency `stdlib-csv` and `stdlib-http` backends (see [reports/acceptance.md](reports/acceptance.md) for explicit untested items).
5. **Non-production scope:** Live venue API keys, blockchain RPC credentials, funded wallets, and real customer records are excluded. Production deployment requires independent security, legal, operational, and risk review.
