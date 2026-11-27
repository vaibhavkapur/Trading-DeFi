# Developer & Operator Runbook

## 1. Environment Setup

Requires **Python 3.9+** with zero external runtime packages.

```bash
cd amm-liquidity-management-engine
python3 --version
```

Optional editable install into a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --no-build-isolation --no-deps -e .
```

All commands below also work directly without a virtual environment via `PYTHONPATH=src`.

## 2. Running the End-to-End Demo

Generates raw JSON evidence in `reports/` and prints the reference baseline reconciliation and policy comparison table:

```bash
python3 scripts/run_demo.py
```

Regenerate deterministic synthetic fixtures (verifies identical SHA-256 digests):

```bash
python3 scripts/generate_fixtures.py
```

## 3. CLI Operations

### Validate a fixture against data contracts
```bash
PYTHONPATH=src python3 -m amm_engine.cli validate \
  --fixture data/fixtures/policy_comparison_path.json
```

### Run policy comparison and export versioned JSON report
```bash
PYTHONPATH=src python3 -m amm_engine.cli compare \
  --config config/default_simulation.json \
  --output reports/policy_comparison_report.json
```

### Verify bit-exact deterministic replay
```bash
PYTHONPATH=src python3 -m amm_engine.cli verify-replay \
  --config config/default_simulation.json
```

### Enable structured JSON diagnostic logs
```bash
PYTHONPATH=src python3 -m amm_engine.cli --log-level INFO compare \
  --config config/default_simulation.json
```

## 4. Running the Full Validation Suite

```bash
python3 -m unittest discover -s tests -v
```

## 5. Diagnostics and Failure Recovery

| Symptom / Error Code | Cause | Recovery Action |
|---|---|---|
| Exit code `2` with `MISSING_CONFIG_FILE` or `MISSING_FIXTURE_FILE` | Config or fixture path does not exist | Verify relative path from project root or pass `--fixture <path>` explicitly |
| Exit code `2` with `UNFINALIZED_EVENT` | Swap stream includes `pending`/`safe`/`confirmed` event while `require_finalized=true` | Filter upstream feed to `finalized` blocks, or explicitly set `require_finalized: false` in offline research config |
| Exit code `2` with `TICK_SPACING_MISALIGNED` | Position `tick_lower`/`tick_upper` or policy `half_width_ticks` is not a multiple of `pool.tick_spacing` | Align ticks to `tick_spacing` (e.g., multiples of `10` for 0.05% tier, `60` for 0.30% tier) |
| Exit code `2` with `INSUFFICIENT_INITIAL_CAPITAL` | Token budget cannot mint `>= 1` raw liquidity unit in range | Increase initial capital or widen tick range / verify token decimals scaling |
| `diagnostics.warnings` non-empty | A rebalance left zero mintable liquidity after gas/swap dust | Inspect `rebalances[]` in JSON report and verify pool depth vs position size |
| Replay mismatch (`verify-replay` exit code `1`) | Non-deterministic input mutation or modified fixture | Re-run `scripts/generate_fixtures.py` and verify `fixture_sha256` matches expected hash |
