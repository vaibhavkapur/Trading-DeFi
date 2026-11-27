# Operator & Developer Runbook — CEX-DEX Execution Simulator

## 1. Local Setup (Clean Checkout)

No network access or external packages are required for core operation (Python 3.9+):

```bash
cd cex-dex-execution-simulator
python3 --version
```

Optional editable install (if using a virtualenv or optional extras):

```bash
python3 -m pip install --no-build-isolation -e .
# Optional extras (when online):
# python3 -m pip install -e ".[all]"
```

## 2. Standard Commands

### Run Unit, Integration, Boundary & Reproducibility Tests
```bash
python3 -m unittest discover -s tests -v
```

### Validate a Config + Scenario Fixture
```bash
PYTHONPATH=src python3 -m cex_dex_sim validate \
  --fixture data/fixtures/valid/reference_atomic_arb.json \
  --config config/default.json
```

### Run a Single Scenario via CLI
```bash
PYTHONPATH=src python3 -m cex_dex_sim run \
  --fixture data/fixtures/valid/reference_atomic_arb.json \
  --config config/default.json \
  --output reports/single_run.json \
  --quiet
```

### Compare Multiple Scenarios (Timing, Exposure, Shortfall)
```bash
PYTHONPATH=src python3 -m cex_dex_sim compare \
  --fixtures \
    data/fixtures/valid/reference_atomic_arb.json \
    data/fixtures/valid/reorg_with_recovery.json \
    data/fixtures/valid/one_leg_reject.json \
    data/fixtures/valid/delayed_confirmation_and_reorg.json \
    data/fixtures/valid/stale_quotes.json \
  --config config/default.json \
  --output reports/demo_comparison.json
```

### Run Reproducible Demo & Full Acceptance Verification
```bash
python3 scripts/run_demo.py
python3 scripts/run_acceptance.py
```

## 3. Diagnostics & Interpreting Output Counters

Every run emits deterministic counters (`result["counters"]`) and chronological structured logs (`result["structured_logs"]`):

- `stale_quote_rejections > 0`: Intent arrived after `quote_max_age_ms` since latest CEX or DEX snapshot. Inspect `structured_logs` for `intent_rejected_stale_quote` and check `clock_offsets_ms` in config.
- `inventory_rejections > 0`: Available balance on one venue was insufficient to reserve outbound trade size or native gas. Check `inventory_initial` vs. concurrent intent sizes.
- `chain_reorgs > 0`: Included DEX transaction was rolled back prior to finality. Inspect `reconciliations[*].status` (`UNRESOLVED_REORGED` vs. recovered `RECONCILED`) and `pending_settlements`.
- `settlement_timeouts > 0`: Confirmation count did not reach `confirmation_blocks_required` before `settlement_timeout_ms`. Leg remains explicitly `UNRESOLVED_PENDING_FINALITY`.

## 4. Failure Modes & Recovery Steps

| Error Code / Exit | Cause | Recovery Action |
|---|---|---|
| `CONFIG_ERROR` (exit 2) | Missing config path, malformed JSON, or invalid timing parameter (`block_time_ms <= 0`) | Pass a valid config JSON matching `docs/contracts.md` (e.g. `config/default.json`). |
| `DECIMAL_MISMATCH` (exit 2) | Venue snapshot reports token decimals differing from `tokens` registry | Fix decimal metadata in feed adapter/fixture; do **not** disable `enforce_strict_decimals` in production research runs. |
| `INSUFFICIENT_INVENTORY` (exit 2) | Negative initial balance in fixture | Correct `initial_balances` to non-negative atomic integer values. |
| `UNSUPPORTED_INPUT` (exit 2) | Unknown venue, side, `event_type`, `timestamp_unit`, or uninstalled `simpy` backend | Use supported contract values (`docs/contracts.md`) or switch `scheduler_backend` to `"stdlib_heap"`. |

## 5. Replay & Reproducibility Check

To confirm deterministic replay after code or config changes:
1. Run `python3 scripts/run_acceptance.py`.
2. Inspect `reports/reference_baseline.json` (`exact_match: true`, `diffs: {}`) and `reports/acceptance_summary.json` (`deterministic_rerun_match: true`, `stochastic_seed_match: true`).
