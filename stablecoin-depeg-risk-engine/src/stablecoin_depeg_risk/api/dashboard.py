"""Self-contained, offline-capable evidence-linked HTML risk dashboard renderer."""

from __future__ import annotations

import html
import json
from typing import Any, Dict, List, Optional


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _regime_badge(regime: str) -> str:
    colors = {
        "NORMAL": "#16a34a",
        "ELEVATED": "#ca8a04",
        "WARNING": "#ea580c",
        "CRITICAL": "#dc2626",
        "DEGRADED_DATA": "#7c3aed",
    }
    bg = colors.get(regime, "#475569")
    return f'<span class="badge" style="background:{bg}">{_esc(regime)}</span>'


def _build_deviation_svg(snapshots: List[Dict[str, Any]]) -> str:
    if not snapshots:
        return "<p>No indicator snapshots available.</p>"
    width, height = 760, 220
    pad_l, pad_r, pad_t, pad_b = 56, 24, 20, 42
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    vals = [
        float(s["abs_peg_deviation_bps"]) if s.get("abs_peg_deviation_bps") is not None else 0.0
        for s in snapshots
    ]
    max_y = max(200.0, max(vals) * 1.15)
    n = len(snapshots)

    def x_pos(i: int) -> float:
        if n == 1:
            return pad_l + plot_w / 2.0
        return pad_l + (plot_w * i) / (n - 1)

    def y_pos(v: float) -> float:
        return pad_t + plot_h * (1.0 - min(v, max_y) / max_y)

    points = " ".join(f"{x_pos(i):.1f},{y_pos(v):.1f}" for i, v in enumerate(vals))
    warn_y = y_pos(50.0)
    crit_y = y_pos(150.0)

    circles = []
    labels = []
    for i, (snap, v) in enumerate(zip(snapshots, vals)):
        cx, cy = x_pos(i), y_pos(v)
        color = "#dc2626" if v >= 150 else ("#ea580c" if v >= 50 else "#2563eb")
        circles.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.5" fill="{color}">'
            f'<title>{_esc(snap.get("window_id"))}: {v:.2f} bps ({_esc(snap.get("risk_regime"))})</title></circle>'
        )
        labels.append(
            f'<text x="{cx:.1f}" y="{height - 14}" text-anchor="middle" font-size="10" fill="#475569">'
            f'{_esc(snap.get("window_id", f"w{i+1}")[:12])}</text>'
        )

    return f"""
    <svg viewBox="0 0 {width} {height}" width="100%" height="{height}" role="img" aria-label="Peg deviation chart">
      <rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" fill="#f8fafc" stroke="#e2e8f0" />
      <line x1="{pad_l}" y1="{warn_y:.1f}" x2="{width - pad_r}" y2="{warn_y:.1f}" stroke="#ea580c" stroke-dasharray="4 4" stroke-width="1.2"/>
      <text x="{pad_l + 6}" y="{warn_y - 4:.1f}" font-size="10" fill="#ea580c">Warning 50 bps</text>
      <line x1="{pad_l}" y1="{crit_y:.1f}" x2="{width - pad_r}" y2="{crit_y:.1f}" stroke="#dc2626" stroke-dasharray="4 4" stroke-width="1.2"/>
      <text x="{pad_l + 6}" y="{crit_y - 4:.1f}" font-size="10" fill="#dc2626">Critical 150 bps</text>
      <polyline fill="none" stroke="#1d4ed8" stroke-width="2.2" points="{points}" />
      {''.join(circles)}
      {''.join(labels)}
      <text x="12" y="{pad_t + 10}" font-size="10" fill="#475569">{max_y:.0f} bps</text>
      <text x="12" y="{pad_t + plot_h}" font-size="10" fill="#475569">0 bps</text>
    </svg>
    """


def render_dashboard_html(
    *,
    snapshots: List[Dict[str, Any]],
    alerts: List[Dict[str, Any]],
    stress_results: List[Dict[str, Any]],
    backtest_report: Optional[Dict[str, Any]],
    metadata: Optional[Dict[str, Any]] = None,
) -> str:
    """Render a standalone, evidence-linked HTML risk dashboard."""
    latest = snapshots[-1] if snapshots else {}
    latest_regime = str(latest.get("risk_regime", "N/A"))
    latest_score = latest.get("composite_risk_score", "N/A")
    latest_price = latest.get("consensus_price_usd", "N/A")
    latest_dev = latest.get("abs_peg_deviation_bps", "N/A")
    latest_depth = latest.get("aggregate_depth_usd", 0.0)
    bt_far = (
        f"{backtest_report['false_alert_rate'] * 100:.2f}%"
        if backtest_report is not None
        else "N/A"
    )
    bt_prec = (
        f"{backtest_report['precision'] * 100:.1f}% / {backtest_report['recall'] * 100:.1f}%"
        if backtest_report is not None
        else "N/A"
    )

    alert_rows = []
    for a in alerts:
        ev_pretty = _esc(json.dumps(a.get("evidence", {}), indent=2, sort_keys=True))
        alert_rows.append(
            f"""
            <tr>
              <td><code>{_esc(a.get('alert_id'))}</code></td>
              <td>{_esc(a.get('rule_id'))}</td>
              <td>{_regime_badge(str(a.get('severity')))}</td>
              <td>{_esc(a.get('stablecoin'))}</td>
              <td><code>{_esc(a.get('source_timestamp'))}</code></td>
              <td><code>{_esc(a.get('evaluation_timestamp'))}</code></td>
              <td>{_esc(a.get('observed_value'))} (thr {_esc(a.get('threshold'))})</td>
              <td>
                <details>
                  <summary>Inspect evidence</summary>
                  <pre class="evidence-json">{ev_pretty}</pre>
                </details>
              </td>
            </tr>
            """
        )

    snap_rows = []
    for s in snapshots:
        snap_rows.append(
            f"""
            <tr>
              <td><code>{_esc(s.get('window_id'))}</code></td>
              <td><code>{_esc(s.get('evaluation_timestamp'))}</code></td>
              <td><code>{_esc(s.get('latest_source_timestamp'))}</code></td>
              <td>{_esc(s.get('consensus_price_usd'))}</td>
              <td>{_esc(s.get('abs_peg_deviation_bps'))}</td>
              <td>{_esc(s.get('venue_spread_bps'))}</td>
              <td>${float(s.get('aggregate_depth_usd', 0.0)):,.0f}</td>
              <td>{_esc(s.get('max_pool_imbalance_ratio'))}</td>
              <td>{_esc(s.get('composite_risk_score'))}</td>
              <td>{_regime_badge(str(s.get('risk_regime')))}</td>
            </tr>
            """
        )

    stress_rows = []
    for st in stress_results:
        contagion_str = ", ".join(
            f"{c['target_stablecoin']}: -{c['projected_depeg_bps']:.1f} bps (${c['projected_price_usd']:.4f})"
            for c in st.get("contagion_impacts", [])
        )
        flags_str = ", ".join(st.get("boundary_flags", [])) or "None"
        stress_rows.append(
            f"""
            <tr>
              <td><strong>{_esc(st.get('name'))}</strong><br/><code>{_esc(st.get('scenario_id'))}</code></td>
              <td>${float(st.get('total_redemption_demand_usd', 0.0))/1e9:.2f}B</td>
              <td>${float(st.get('queue_overflow_to_secondary_usd', 0.0))/1e9:.2f}B</td>
              <td>{float(st.get('deterministic_depeg_bps', 0.0)):.2f} bps (${float(st.get('deterministic_stressed_price_usd', 1.0)):.4f})</td>
              <td>{float(st.get('mc_p95_depeg_bps', 0.0)):.1f} / {float(st.get('mc_p99_depeg_bps', 0.0)):.1f} bps</td>
              <td>{_esc(st.get('reserve_exhaustion_day') or 'Not exhausted')}</td>
              <td>{_esc(contagion_str)}</td>
              <td><code>{_esc(flags_str)}</code></td>
            </tr>
            """
        )

    bt_html = "<p>No backtest report loaded.</p>"
    if backtest_report is not None:
        bt_rows = []
        for w in backtest_report.get("window_results", []):
            bt_rows.append(
                f"""
                <tr>
                  <td><code>{_esc(w['window_id'])}</code></td>
                  <td>{_esc(w['ground_truth_depeg'])}</td>
                  <td>{_esc(w['alert_triggered'])}</td>
                  <td><strong>{_esc(w['classification'])}</strong></td>
                  <td>{_esc(w.get('abs_peg_deviation_bps'))}</td>
                  <td><code>{_esc(', '.join(w.get('triggered_rule_ids', [])) or '-')}</code></td>
                  <td>{_esc(w.get('regime_note'))}</td>
                </tr>
                """
            )
        bt_html = f"""
        <p>
          Fixture: <code>{_esc(backtest_report['fixture_id'])}</code> |
          TP={backtest_report['true_positives']}, FP={backtest_report['false_positives']},
          TN={backtest_report['true_negatives']}, FN={backtest_report['false_negatives']} |
          <strong>False-Alert Rate (FPR): {backtest_report['false_alert_rate'] * 100:.2f}%</strong> |
          Precision: {backtest_report['precision'] * 100:.1f}% |
          Recall: {backtest_report['recall'] * 100:.1f}% |
          Transient Spikes Suppressed: {backtest_report['suppressed_transient_count']}
        </p>
        <table>
          <thead>
            <tr>
              <th>Window</th><th>Ground Truth Depeg</th><th>Alert Fired</th><th>Outcome</th>
              <th>|Dev| (bps)</th><th>Rules</th><th>Scenario Note</th>
            </tr>
          </thead>
          <tbody>{''.join(bt_rows)}</tbody>
        </table>
        """

    meta_json = _esc(json.dumps(metadata or {}, indent=2, sort_keys=True))
    chart_svg = _build_deviation_svg(snapshots)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Stablecoin Depeg Risk Engine — Evidence-Linked Dashboard</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; background: #f1f5f9; color: #0f172a; }}
    header {{ background: #0f172a; color: #f8fafc; padding: 20px 28px; }}
    header h1 {{ margin: 0 0 6px 0; font-size: 22px; }}
    header p {{ margin: 0; color: #cbd5e1; font-size: 13px; }}
    main {{ max-width: 1200px; margin: 20px auto; padding: 0 20px 40px; }}
    .disclaimer {{ background: #fefce8; border-left: 4px solid #ca8a04; padding: 12px 16px; border-radius: 6px; margin-bottom: 20px; font-size: 13px; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 14px; margin-bottom: 24px; }}
    .kpi {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px; }}
    .kpi .label {{ font-size: 12px; color: #64748b; text-transform: uppercase; letter-spacing: .04em; }}
    .kpi .value {{ font-size: 20px; font-weight: 700; margin-top: 6px; }}
    section {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 20px; margin-bottom: 22px; }}
    h2 {{ margin: 0 0 12px 0; font-size: 17px; border-bottom: 1px solid #e2e8f0; padding-bottom: 8px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; vertical-align: top; }}
    th {{ background: #f8fafc; color: #334155; font-weight: 600; }}
    .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; color: #ffffff; font-size: 11px; font-weight: 600; }}
    code {{ background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 12px; }}
    .evidence-json {{ max-height: 240px; overflow: auto; background: #0f172a; color: #e2e8f0; padding: 10px; border-radius: 6px; font-size: 11px; }}
  </style>
</head>
<body>
  <header>
    <h1>Stablecoin Depeg Risk Engine — Evidence-Linked Risk Dashboard</h1>
    <p>Multi-source peg deviation, liquidity depth, venue dispersion, redemption/contagion stress &amp; alert backtests</p>
  </header>
  <main>
    <div class="disclaimer">
      <strong>Scope &amp; Limitations:</strong> Offline educational/research prototype running on synthetic deterministic fixtures.
      Reserve attestations are point-in-time delayed snapshots and do <strong>not</strong> constitute a guarantee of solvency or redemption.
      No live capital, funded wallets, or production credentials are used.
    </div>

    <div class="kpi-grid">
      <div class="kpi"><div class="label">Latest Risk Regime</div><div class="value">{_regime_badge(latest_regime)}</div></div>
      <div class="kpi"><div class="label">Composite Score</div><div class="value">{_esc(latest_score)} / 100</div></div>
      <div class="kpi"><div class="label">Consensus Price</div><div class="value">${_esc(latest_price)}</div></div>
      <div class="kpi"><div class="label">|Peg Deviation|</div><div class="value">{_esc(latest_dev)} bps</div></div>
      <div class="kpi"><div class="label">Aggregate Depth</div><div class="value">${float(latest_depth):,.0f}</div></div>
      <div class="kpi"><div class="label">Backtest False-Alert Rate</div><div class="value">{_esc(bt_far)}</div></div>
      <div class="kpi"><div class="label">Precision / Recall</div><div class="value">{_esc(bt_prec)}</div></div>
    </div>

    <section>
      <h2>Peg Deviation Timeline (Fresh Consensus Venues)</h2>
      {chart_svg}
    </section>

    <section>
      <h2>Evidence-Linked Alerts ({len(alerts)})</h2>
      <table>
        <thead>
          <tr>
            <th>Alert ID</th><th>Rule</th><th>Severity</th><th>Asset</th>
            <th>Source Timestamp</th><th>Eval Timestamp</th><th>Observed</th><th>Evidence</th>
          </tr>
        </thead>
        <tbody>
          {''.join(alert_rows) if alert_rows else '<tr><td colspan="8">No alerts emitted.</td></tr>'}
        </tbody>
      </table>
    </section>

    <section>
      <h2>Indicator Snapshots ({len(snapshots)})</h2>
      <table>
        <thead>
          <tr>
            <th>Window</th><th>Eval TS</th><th>Latest Source TS</th><th>Consensus USD</th>
            <th>|Dev| bps</th><th>Spread bps</th><th>Depth USD</th><th>Max Imbalance</th>
            <th>Score</th><th>Regime</th>
          </tr>
        </thead>
        <tbody>
          {''.join(snap_rows) if snap_rows else '<tr><td colspan="10">No snapshots recorded.</td></tr>'}
        </tbody>
      </table>
    </section>

    <section>
      <h2>Redemption &amp; Contagion Stress Scenarios ({len(stress_results)})</h2>
      <table>
        <thead>
          <tr>
            <th>Scenario</th><th>Demand</th><th>Secondary Overflow</th><th>Deterministic Stress</th>
            <th>MC P95 / P99</th><th>Reserve Exhaustion Day</th><th>Contagion Spillover</th><th>Boundary Flags</th>
          </tr>
        </thead>
        <tbody>
          {''.join(stress_rows) if stress_rows else '<tr><td colspan="8">No stress tests recorded.</td></tr>'}
        </tbody>
      </table>
    </section>

    <section>
      <h2>Labelled Alert Backtest</h2>
      {bt_html}
    </section>

    <section>
      <h2>Runtime &amp; Configuration Provenance</h2>
      <details>
        <summary>View runtime &amp; configuration metadata</summary>
        <pre class="evidence-json">{meta_json}</pre>
      </details>
    </section>
  </main>
</body>
</html>
"""
