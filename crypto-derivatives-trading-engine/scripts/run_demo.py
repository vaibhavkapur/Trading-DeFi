#!/usr/bin/env python3
"""Reproducible end-to-end demo for the Crypto Derivatives Trading Engine."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from crypto_derivatives.cli import run_fixture_simulation  # noqa: E402


def main() -> int:
    config_path = PROJECT_ROOT / "config" / "default.json"
    fixtures = [
        PROJECT_ROOT / "data" / "fixtures" / "reference_hand_calc.json",
        PROJECT_ROOT / "data" / "fixtures" / "integration_gap_shortfall_dup_funding.json",
        PROJECT_ROOT / "data" / "fixtures" / "boundary_partial_close_multiplier.json",
    ]
    sqlite_path = PROJECT_ROOT / "reports" / "demo_audit.sqlite"
    if sqlite_path.exists():
        sqlite_path.unlink()

    print("=== Crypto Derivatives Trading Engine — Reproducible Offline Demo ===\n")
    for fixture in fixtures:
        out = run_fixture_simulation(
            fixture_path=fixture,
            config_path=config_path,
            sqlite_path=str(sqlite_path),
        )
        print(f"Scenario: {out['scenario_id']}")
        print(f"  run_id:         {out['run_id']}")
        print(f"  state_hash:     {out['state_hash'][:24]}...")
        print(f"  ledger_hash:    {out['ledger_hash'][:24]}...")
        print(f"  replay_verified:{out['replay_verified']}")
        print(f"  reconciled:     {out['reconciliation']['passed']} (net_funding={out['reconciliation']['net_funding_across_accounts']})")
        print(f"  liquidations:   {len(out['liquidations'])} | insurance_shortfall={out['insurance_fund_shortfall']}")
        for acct_id, snap in sorted(out["accounts"].items()):
            print(
                f"  - {acct_id}: status={snap['status']} wallet={snap['wallet_balance']} "
                f"uPnL={snap['unrealized_pnl']} equity={snap['equity']}"
            )
        print()

    print(f"Audit SQLite ledger persisted to: {sqlite_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
