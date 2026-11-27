# ADR-0002: Zero-Dependency Python Core with Optional Polars Adapter

- **Status:** Accepted
- **Date:** 2026-04-01

## Context

`plan.md` suggests `Python, TypeScript optional, Polars` as a proposed engineering target while explicitly stating that technology choices should be adjusted only with documented rationale and retained baseline evidence.

In offline/sandboxed research environments (including standard macOS/Linux Python 3.9+ installations without pre-cached wheels), mandating native third-party packages like `polars` or `scipy` at import time breaks out-of-the-box reproducibility from a clean checkout.

## Decision

1. Implement the entire core library, CLI, adapters, tests, and benchmarks using **Python >=3.9 standard library only** (`dataclasses`, `decimal`, `json`, `hashlib`, `unittest`, `argparse`, `datetime`).
2. Expose `TabularExportAdapter` with an optional `polars` integration (`[project.optional-dependencies] polars = ["polars>=0.20.0,<2.0.0"]`). When `polars` is absent, `polars_available()` returns `False`, `to_rows()` provides stdlib tabular rows, and `to_polars_dataframe()` fails explicitly with `UnsupportedInputError(code="ERR_POLARS_NOT_INSTALLED")`.
3. Record `polars_available` in `runtime_metadata` on every report and explicitly list Polars DataFrame export as untested when `polars` is not installed in the validation environment.

## Consequences

- **Positive:** Any developer with Python >=3.9 can clone, run `unittest`, run `demo`, and reproduce all benchmark and acceptance artifacts in under 1 second with zero downloads.
- **Trade-off:** Large-scale historical panel analytics (millions of blocks) would benefit from installing the optional `[polars]` extra, which is out of scope for the current single-snapshot and stress-scenario prototype.
