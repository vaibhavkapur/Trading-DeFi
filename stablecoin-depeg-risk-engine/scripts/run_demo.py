#!/usr/bin/env python3
"""Reproducible end-to-end demo runner for Stablecoin Depeg Risk Engine."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from stablecoin_depeg_risk.cli import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main(["demo"]))
