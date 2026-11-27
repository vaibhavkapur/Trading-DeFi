# Architecture — Stablecoin Depeg Risk Engine

## 1. Component Architecture

```mermaid
flowchart LR
    subgraph Adapters["I/O & Adapter Layer (adapters/)"]
        FIX["Mock / Fixture Provider\n(fixtures.py)"]
        SQL["SQLite Storage & Replay\n(storage.py)"]
        DF["Tabular Export Adapter\n(Polars optional / stdlib CSV)"]
    end

    subgraph Domain["Pure Domain Layer (domain/) — Zero I/O"]
        NORM["Normalization & Gating\n(Exact int -> Decimal,\nFreshness & Finality)"]
        IND["Risk Indicators\n(Deviation, Depth, Dispersion,\nMAD Outlier Quarantine, Score)"]
        ALT["Alert Engine\n(Persistence/Hysteresis,\nEvidence Linking)"]
        STR["Redemption & Contagion\nStress Engine\n(Deterministic + Seeded MC)"]
        BT["Labelled Alert Backtester\n(Precision, Recall, FAR)"]
    end

    subgraph Service["Service & Delivery Layer"]
        SVC["RiskEngineService\n(service.py + observability.py)"]
        API["REST API & Dashboard\n(stdlib HTTP / optional FastAPI)"]
        CLI["CLI & Demo Scripts\n(cli.py, run_demo.py)"]
    end

    FIX --> SVC
    SVC --> NORM
    NORM --> IND
    IND --> ALT
    SVC --> STR
    SVC --> BT
    SVC --> SQL
    SVC --> DF
    SQL --> API
    CLI --> SVC
```

## 2. Data Flow and Freshness Invariants

```mermaid
flowchart TD
    RAW["Raw Boundary Inputs\n(int micro-USD, int cents, int token units,\nchain_id, finality, UTC timestamps)"]
    VAL["Schema & Boundary Validation\n(ContractValidationError on bad types/ranges)"]
    GATE{"Finality & Freshness Gate\n(finalized? age <= max_age?)"}
    REJ["Excluded from Consensus\n(STALE / UNFINALIZED logged in evidence)"]
    OUT{"MAD Outlier Quarantine\n(strict minority > max(6*MAD, 75 bps)?)"}
    QUAR["Quarantined as\nMANIPULATED_OUTLIER"]
    QUOR{"Fresh Quorum Met?\n(fresh_count >= min_fresh_venues)"}
    DEG["DEGRADED_DATA Regime\n(consensus_price=None,\nINSUFFICIENT_FRESH_QUORUM alert)"]
    CALC["Compute Indicators & Risk Score\n(Depth-weighted price, spread, imbalance,\nattestation delay caveats)"]
    HYST{"Alert Persistence Gate\n(streak >= min_consecutive_windows?)"}
    SUP["Suppressed Transient Spike\n(counter + audit event)"]
    EMIT["Emit RiskAlert\n(deterministic alert_id, source_timestamp,\nfull raw evidence payload)"]

    RAW --> VAL --> GATE
    GATE -- "No" --> REJ
    GATE -- "Yes" --> OUT
    OUT -- "Yes" --> QUAR
    OUT -- "No" --> QUOR
    QUOR -- "No" --> DEG --> EMIT
    QUOR -- "Yes" --> CALC --> HYST
    HYST -- "No" --> SUP
    HYST -- "Yes" --> EMIT
```

## 3. Core Invariants

1. **No stale price treated as fresh:** Any price with `(evaluation_timestamp - source_timestamp) > max_price_age_seconds` (or future skew `> 5s`) is labeled `STALE` and excluded from consensus calculations. If fresh venues drop below `min_fresh_venues`, consensus degrades explicitly to `DEGRADED_DATA` rather than falling back to stale prices.
2. **Exact integer units at ingestion boundaries:** Token reserves (`0..18` decimals), USD cents, and micro-USD prices enter as strict Python `int` values (booleans and floats rejected) and convert via `decimal.Decimal` to eliminate IEEE-754 boundary drift.
3. **Explicit chain/finality state:** On-chain observations (`chain_id != "offchain"`) require a non-negative `block_number` and explicit `ChainFinality`. Under default policy (`require_finalized_onchain = true`), `safe`, `unconfirmed`, and `reorged` observations never enter consensus.
4. **Pure domain isolation:** Modules under `src/stablecoin_depeg_risk/domain/` perform zero filesystem, database, or network I/O and use isolated `random.Random(seed)` instances for reproducible Monte Carlo stress scenarios.
5. **Evidence-linked deterministic alerts:** Every `RiskAlert` carries a content-addressed `alert_id`, authoritative `source_timestamp`, `evaluation_timestamp`, and raw `evidence` referencing observation IDs, venue quotes, pool states, and reserve attestation metadata.

## 4. Key Trade-Offs

- **MAD Outlier Quarantine vs. Broad Depeg Sensitivity:** Restricting outlier quarantine to strict minorities (`< 50%` of fresh venues) with a `75 bps` floor protects consensus from single-venue spoofing/manipulation while guaranteeing a genuine market-wide depeg is never suppressed.
- **Persistence Hysteresis vs. Alert Latency:** Requiring `min_consecutive_windows = 2` eliminates false alerts from single-window transient noise spikes at the cost of a 1-window detection delay on genuine sustained depegs. Operators can tune `min_consecutive_windows` per rule in `config/alert_rules.json`.
- **Zero-Dependency Core vs. Polars/FastAPI Performance:** Running core logic on Python stdlib guarantees air-gapped reproducibility across Python 3.9–3.12 without installation friction, while optional `polars` and `fastapi` adapters provide a clean upgrade path for higher-throughput workloads.
