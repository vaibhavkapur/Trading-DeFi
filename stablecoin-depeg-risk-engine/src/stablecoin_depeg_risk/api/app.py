"""HTTP REST API and Dashboard server.

Provides both:
1. A zero-dependency ThreadingHTTPServer implementation (always available offline).
2. A FastAPI application factory (`create_fastapi_app`) when optional `fastapi` extra is installed.
"""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from ..adapters.storage import RiskStorage
from ..models import SCHEMA_VERSION
from .dashboard import render_dashboard_html

try:
    from fastapi import FastAPI, HTTPException  # type: ignore
    from fastapi.responses import HTMLResponse  # type: ignore

    FASTAPI_AVAILABLE = True
except ImportError:
    FastAPI = None
    HTTPException = None
    HTMLResponse = None
    FASTAPI_AVAILABLE = False


def active_api_backend() -> str:
    return "fastapi" if FASTAPI_AVAILABLE else "stdlib-http"


class RiskApiController:
    """Framework-agnostic route handlers shared by FastAPI and stdlib HTTP server."""

    def __init__(self, storage: RiskStorage, runtime_metadata: Optional[Dict[str, Any]] = None) -> None:
        self.storage = storage
        self.runtime_metadata = runtime_metadata or {}

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok",
            "schema_version": SCHEMA_VERSION,
            "api_backend": active_api_backend(),
            "runs_recorded": len(self.storage.list_runs()),
        }

    def list_runs(self) -> Dict[str, Any]:
        return {"runs": self.storage.list_runs()}

    def get_run(self, run_id: str) -> Tuple[int, Dict[str, Any]]:
        run = self.storage.get_run(run_id)
        if run is None:
            return 404, {"error_code": "ERR_NOT_FOUND", "message": f"Run '{run_id}' not found."}
        return 200, {
            "run": {k: v for k, v in run.items() if k != "raw_payload"},
            "snapshots": self.storage.get_snapshots(run_id=run_id),
            "alerts": self.storage.get_alerts(run_id=run_id),
            "stress_results": self.storage.get_stress_results(run_id=run_id),
        }

    def get_indicators(
        self, *, stablecoin: Optional[str] = None, run_id: Optional[str] = None
    ) -> Dict[str, Any]:
        snaps = self.storage.get_snapshots(run_id=run_id, stablecoin=stablecoin)
        return {"count": len(snaps), "snapshots": snaps}

    def get_latest_risk(self, stablecoin: str) -> Tuple[int, Dict[str, Any]]:
        snaps = self.storage.get_snapshots(stablecoin=stablecoin.upper())
        if not snaps:
            return 404, {
                "error_code": "ERR_NOT_FOUND",
                "message": f"No snapshots found for stablecoin '{stablecoin.upper()}'.",
            }
        alerts = self.storage.get_alerts(stablecoin=stablecoin.upper())
        return 200, {
            "stablecoin": stablecoin.upper(),
            "latest_snapshot": snaps[-1],
            "alert_count": len(alerts),
            "recent_alerts": alerts[-5:],
        }

    def get_alerts(
        self, *, stablecoin: Optional[str] = None, run_id: Optional[str] = None
    ) -> Dict[str, Any]:
        alerts = self.storage.get_alerts(run_id=run_id, stablecoin=stablecoin)
        return {"count": len(alerts), "alerts": alerts}

    def get_stress_tests(self, *, run_id: Optional[str] = None) -> Dict[str, Any]:
        results = self.storage.get_stress_results(run_id=run_id)
        return {"count": len(results), "stress_results": results}

    def get_backtest(self) -> Tuple[int, Dict[str, Any]]:
        report = self.storage.get_latest_backtest()
        if report is None:
            return 404, {"error_code": "ERR_NOT_FOUND", "message": "No backtest report persisted."}
        return 200, report

    def dashboard_html(self) -> str:
        return render_dashboard_html(
            snapshots=self.storage.get_snapshots(),
            alerts=self.storage.get_alerts(),
            stress_results=self.storage.get_stress_results(),
            backtest_report=self.storage.get_latest_backtest(),
            metadata=self.runtime_metadata,
        )


def create_fastapi_app(
    storage: RiskStorage, runtime_metadata: Optional[Dict[str, Any]] = None
) -> Any:
    """Build a FastAPI application backed by RiskApiController (requires optional fastapi extra)."""
    if not FASTAPI_AVAILABLE or FastAPI is None:
        raise RuntimeError(
            "FastAPI is not installed. Install optional extras with `pip install -e '.[api]'` "
            "or use `create_stdlib_http_server`."
        )
    controller = RiskApiController(storage, runtime_metadata)
    app = FastAPI(
        title="Stablecoin Depeg Risk Engine",
        version="0.1.0",
        description="Transparent multi-source stablecoin depeg risk monitoring and stress testing API.",
    )

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return controller.health()

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> str:
        return controller.dashboard_html()

    @app.get("/api/v1/runs")
    def list_runs() -> Dict[str, Any]:
        return controller.list_runs()

    @app.get("/api/v1/runs/{run_id}")
    def get_run(run_id: str) -> Dict[str, Any]:
        status, body = controller.get_run(run_id)
        if status != 200:
            raise HTTPException(status_code=status, detail=body)
        return body

    @app.get("/api/v1/risk/{stablecoin}")
    def get_latest_risk(stablecoin: str) -> Dict[str, Any]:
        status, body = controller.get_latest_risk(stablecoin)
        if status != 200:
            raise HTTPException(status_code=status, detail=body)
        return body

    @app.get("/api/v1/indicators")
    def get_indicators(
        stablecoin: Optional[str] = None, run_id: Optional[str] = None
    ) -> Dict[str, Any]:
        return controller.get_indicators(stablecoin=stablecoin, run_id=run_id)

    @app.get("/api/v1/alerts")
    def get_alerts(
        stablecoin: Optional[str] = None, run_id: Optional[str] = None
    ) -> Dict[str, Any]:
        return controller.get_alerts(stablecoin=stablecoin, run_id=run_id)

    @app.get("/api/v1/stress-tests")
    def get_stress_tests(run_id: Optional[str] = None) -> Dict[str, Any]:
        return controller.get_stress_tests(run_id=run_id)

    @app.get("/api/v1/backtest")
    def get_backtest() -> Dict[str, Any]:
        status, body = controller.get_backtest()
        if status != 200:
            raise HTTPException(status_code=status, detail=body)
        return body

    return app


def create_stdlib_http_server(
    storage: RiskStorage,
    host: str = "127.0.0.1",
    port: int = 8000,
    runtime_metadata: Optional[Dict[str, Any]] = None,
) -> ThreadingHTTPServer:
    """Create a zero-dependency ThreadingHTTPServer exposing identical REST & dashboard routes."""
    controller = RiskApiController(storage, runtime_metadata)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Keep test/CLI output clean

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            raw = json.dumps(payload, sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, status: int, content: str) -> None:
            raw = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = parse_qs(parsed.query)
            stablecoin = qs.get("stablecoin", [None])[0]
            run_id = qs.get("run_id", [None])[0]

            if path == "/":
                self._send_html(HTTPStatus.OK, controller.dashboard_html())
                return
            if path == "/health":
                self._send_json(HTTPStatus.OK, controller.health())
                return
            if path == "/api/v1/runs":
                self._send_json(HTTPStatus.OK, controller.list_runs())
                return
            if path.startswith("/api/v1/runs/"):
                rid = path.split("/api/v1/runs/", 1)[1]
                status, body = controller.get_run(rid)
                self._send_json(status, body)
                return
            if path.startswith("/api/v1/risk/"):
                coin = path.split("/api/v1/risk/", 1)[1]
                status, body = controller.get_latest_risk(coin)
                self._send_json(status, body)
                return
            if path == "/api/v1/indicators":
                self._send_json(
                    HTTPStatus.OK, controller.get_indicators(stablecoin=stablecoin, run_id=run_id)
                )
                return
            if path == "/api/v1/alerts":
                self._send_json(
                    HTTPStatus.OK, controller.get_alerts(stablecoin=stablecoin, run_id=run_id)
                )
                return
            if path == "/api/v1/stress-tests":
                self._send_json(HTTPStatus.OK, controller.get_stress_tests(run_id=run_id))
                return
            if path == "/api/v1/backtest":
                status, body = controller.get_backtest()
                self._send_json(status, body)
                return
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error_code": "ERR_NOT_FOUND", "message": f"Unknown route '{path}'."},
            )

    return ThreadingHTTPServer((host, port), Handler)
