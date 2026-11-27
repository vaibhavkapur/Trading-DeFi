package api

import (
	"encoding/json"
	"fmt"
	"html/template"
	"net/http"
	"strconv"
	"strings"

	"on-chain-market-data-platform/src/domain"
	"on-chain-market-data-platform/src/service"
)

// Server exposes replayable historical query endpoints and a freshness dashboard.
type Server struct {
	indexer *service.Indexer
	mux     *http.ServeMux
}

func NewServer(idx *service.Indexer) *Server {
	s := &Server{
		indexer: idx,
		mux:     http.NewServeMux(),
	}
	s.mux.HandleFunc("/health", s.handleHealth)
	s.mux.HandleFunc("/api/v1/swaps", s.handleSwaps)
	s.mux.HandleFunc("/api/v1/liquidity", s.handleLiquidity)
	s.mux.HandleFunc("/api/v1/blocks", s.handleBlocks)
	s.mux.HandleFunc("/api/v1/reorgs", s.handleReorgs)
	s.mux.HandleFunc("/api/v1/aggregates", s.handleAggregates)
	s.mux.HandleFunc("/api/v1/metrics", s.handleMetrics)
	s.mux.HandleFunc("/dashboard", s.handleDashboard)
	s.mux.HandleFunc("/", s.handleDashboard)
	return s
}

func (s *Server) Handler() http.Handler {
	return s.mux
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	_ = enc.Encode(v)
}

func parseFilter(r *http.Request) (domain.QueryFilter, error) {
	q := r.URL.Query()
	var f domain.QueryFilter
	if v := q.Get("chain_id"); v != "" {
		n, err := strconv.ParseUint(v, 10, 64)
		if err != nil {
			return f, fmt.Errorf("invalid chain_id: %w", err)
		}
		f.ChainID = n
	}
	f.PoolAddress = q.Get("pool")
	f.TokenSymbol = q.Get("token")
	if v := q.Get("from_block"); v != "" {
		n, err := strconv.ParseUint(v, 10, 64)
		if err != nil {
			return f, fmt.Errorf("invalid from_block: %w", err)
		}
		f.FromBlock = n
	}
	if v := q.Get("to_block"); v != "" {
		n, err := strconv.ParseUint(v, 10, 64)
		if err != nil {
			return f, fmt.Errorf("invalid to_block: %w", err)
		}
		f.ToBlock = n
	}
	if v := strings.ToUpper(strings.TrimSpace(q.Get("finality"))); v != "" {
		switch domain.FinalityStatus(v) {
		case domain.FinalityProvisional, domain.FinalitySafe, domain.FinalityFinalized, domain.FinalityOrphaned:
			f.Finality = domain.FinalityStatus(v)
		default:
			return f, fmt.Errorf("invalid finality status %q", v)
		}
	}
	if v := q.Get("include_orphaned"); v == "true" || v == "1" {
		f.IncludeOrphaned = true
	}
	if v := q.Get("offset"); v != "" {
		n, err := strconv.Atoi(v)
		if err != nil || n < 0 {
			return f, fmt.Errorf("invalid offset %q", v)
		}
		f.Offset = n
	}
	if v := q.Get("limit"); v != "" {
		n, err := strconv.Atoi(v)
		if err != nil || n < 0 {
			return f, fmt.Errorf("invalid limit %q", v)
		}
		f.Limit = n
	}
	return f, nil
}

func (s *Server) handleHealth(w http.ResponseWriter, _ *http.Request) {
	fresh, diag, cp := s.indexer.Metrics()
	writeJSON(w, http.StatusOK, map[string]any{
		"status":         "ok",
		"chain_id":       cp.ChainID,
		"canonical_head": fresh.CanonicalHeadNumber,
		"completeness":   fresh.CompletenessRatio,
		"reorgs":         diag.ReorgCount,
	})
}

func (s *Server) handleSwaps(w http.ResponseWriter, r *http.Request) {
	f, err := parseFilter(r)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}
	swaps := s.indexer.QuerySwaps(f)
	writeJSON(w, http.StatusOK, map[string]any{
		"count": len(swaps),
		"items": swaps,
	})
}

func (s *Server) handleLiquidity(w http.ResponseWriter, r *http.Request) {
	f, err := parseFilter(r)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}
	items := s.indexer.QueryLiquidity(f)
	writeJSON(w, http.StatusOK, map[string]any{
		"count": len(items),
		"items": items,
	})
}

func (s *Server) handleBlocks(w http.ResponseWriter, _ *http.Request) {
	blocks := s.indexer.AllBlocks()
	writeJSON(w, http.StatusOK, map[string]any{
		"count": len(blocks),
		"items": blocks,
	})
}

func (s *Server) handleReorgs(w http.ResponseWriter, _ *http.Request) {
	reorgs := s.indexer.Reorgs()
	writeJSON(w, http.StatusOK, map[string]any{
		"count": len(reorgs),
		"items": reorgs,
	})
}

func (s *Server) handleAggregates(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, s.indexer.PoolAggregates())
}

func (s *Server) handleMetrics(w http.ResponseWriter, _ *http.Request) {
	fresh, diag, cp := s.indexer.Metrics()
	writeJSON(w, http.StatusOK, map[string]any{
		"freshness":   fresh,
		"diagnostics": diag,
		"checkpoint":  cp,
	})
}

var dashboardTmpl = template.Must(template.New("dashboard").Parse(`<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>On-Chain Market Data Platform — Freshness Dashboard</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }
  h1, h2 { color: #f8fafc; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; margin-bottom: 24px; }
  .card { background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 14px; }
  .label { font-size: 12px; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.05em; }
  .value { font-size: 22px; font-weight: 600; margin-top: 6px; color: #38bdf8; }
  table { width: 100%; border-collapse: collapse; margin-top: 10px; margin-bottom: 24px; background: #1e293b; border-radius: 8px; overflow: hidden; }
  th, td { padding: 8px 10px; border-bottom: 1px solid #334155; text-align: left; font-size: 13px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  th { background: #0b1220; color: #94a3b8; }
  .badge { padding: 2px 6px; border-radius: 4px; font-size: 11px; font-weight: 600; }
  .FINALIZED { background: #14532d; color: #86efac; }
  .SAFE { background: #1e3a8a; color: #93c5fd; }
  .PROVISIONAL { background: #78350f; color: #fde68a; }
  .ORPHANED { background: #7f1d1d; color: #fca5a5; }
</style>
</head>
<body>
<h1>On-Chain Market Data Platform — Freshness Dashboard</h1>
<div class="grid">
  <div class="card"><div class="label">Chain ID</div><div class="value">{{.Checkpoint.ChainID}}</div></div>
  <div class="card"><div class="label">Canonical Head</div><div class="value">#{{.Freshness.CanonicalHeadNumber}}</div></div>
  <div class="card"><div class="label">Safe / Finalized</div><div class="value">#{{.Freshness.SafeBlockNumber}} / #{{.Freshness.FinalizedBlockNumber}}</div></div>
  <div class="card"><div class="label">Block Lag</div><div class="value">{{.Freshness.BlockLag}}</div></div>
  <div class="card"><div class="label">Completeness</div><div class="value">{{printf "%.2f%%" .CompletenessPct}}</div></div>
  <div class="card"><div class="label">Throughput (blk/s)</div><div class="value">{{printf "%.1f" .Freshness.BlocksPerSecond}}</div></div>
  <div class="card"><div class="label">Canonical Swaps</div><div class="value">{{.Diagnostics.CanonicalSwaps}}</div></div>
  <div class="card"><div class="label">Reorgs / Orphaned Blks</div><div class="value">{{.Diagnostics.ReorgCount}} / {{.Diagnostics.OrphanedBlocks}}</div></div>
</div>

<h2>Recent Canonical Swaps</h2>
<table>
  <thead><tr><th>Block</th><th>Protocol</th><th>In</th><th>Out</th><th>Finality</th><th>Event ID</th></tr></thead>
  <tbody>
  {{range .Swaps}}
    <tr>
      <td>{{.Provenance.BlockNumber}}</td>
      <td>{{.Provenance.Protocol}}</td>
      <td>{{.AmountInDecimal}} {{.TokenInSymbol}}</td>
      <td>{{.AmountOutDecimal}} {{.TokenOutSymbol}}</td>
      <td><span class="badge {{.Provenance.FinalityStatus}}">{{.Provenance.FinalityStatus}}</span></td>
      <td>{{.EventID}}</td>
    </tr>
  {{else}}
    <tr><td colspan="6">No canonical swaps indexed yet.</td></tr>
  {{end}}
  </tbody>
</table>

<h2>Reorganization Audit Log</h2>
<table>
  <thead><tr><th>Reorg ID</th><th>Common Ancestor</th><th>Old Head</th><th>New Head</th><th>Rolled Back Blocks</th><th>Rolled Back Events</th></tr></thead>
  <tbody>
  {{range .Reorgs}}
    <tr>
      <td>{{.ReorgID}}</td>
      <td>#{{.CommonAncestorNum}}</td>
      <td>#{{.OldHeadNumber}}</td>
      <td>#{{.NewHeadNumber}}</td>
      <td>{{.RolledBackBlocks}}</td>
      <td>{{.RolledBackEvents}}</td>
    </tr>
  {{else}}
    <tr><td colspan="6">No reorganizations recorded.</td></tr>
  {{end}}
  </tbody>
</table>
</body>
</html>`))

func (s *Server) handleDashboard(w http.ResponseWriter, _ *http.Request) {
	fresh, diag, cp := s.indexer.Metrics()
	data := struct {
		Freshness       domain.FreshnessMetrics
		Diagnostics     domain.Diagnostics
		Checkpoint      domain.Checkpoint
		CompletenessPct float64
		Swaps           []domain.NormalizedSwap
		Reorgs          []domain.ReorgRecord
	}{
		Freshness:       fresh,
		Diagnostics:     diag,
		Checkpoint:      cp,
		CompletenessPct: fresh.CompletenessRatio * 100.0,
		Swaps:           s.indexer.QuerySwaps(domain.QueryFilter{Limit: 50}),
		Reorgs:          s.indexer.Reorgs(),
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	_ = dashboardTmpl.Execute(w, data)
}
