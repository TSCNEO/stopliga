"""Optional HTTP server for health checks and Prometheus metrics.

Controlled by ``STOPLIGA_HTTP_LISTEN`` (e.g. ``0.0.0.0:9090``).
Disabled when unset.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .models import Config
from .state import StateStore


_HEALTHZ_PATH = "/healthz"
_METRICS_PATH = "/metrics"
_DEFAULT_PATH = "/"

STATUS_OK = 200
STATUS_SERVICE_UNAVAILABLE = 503
STATUS_UNAUTHORIZED = 401


def _parse_basic_auth(auth_header: str | None) -> tuple[str, str] | None:
    if not auth_header or not auth_header.startswith("Basic "):
        return None
    try:
        decoded = base64.b64decode(auth_header[6:]).decode("utf-8", errors="replace")
    except (ValueError, binascii.Error):
        return None
    if ":" not in decoded:
        return None
    user, _, password = decoded.partition(":")
    return user, password


def _load_state_safe(state_store: StateStore) -> dict[str, Any]:
    try:
        return state_store.load()
    except Exception:
        return {}


def _compute_metrics(state: dict[str, Any]) -> str:
    sync_total = 0
    sync_failures = 0
    destinations_count = 0
    blocked = 0
    last_success_ts = 0.0

    for key in ("last_success_at",):
        value = state.get(key)
        if isinstance(value, str):
            try:
                from datetime import datetime, timezone

                parsed = datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )
                last_success_ts = parsed.timestamp()
            except (ValueError, OSError):
                pass

    consecutive = state.get("consecutive_failures", 0)
    if isinstance(consecutive, (int, float)) and not isinstance(consecutive, bool):
        sync_total = max(1, int(consecutive))
        sync_failures = int(consecutive)

    dest = state.get("desired_destinations")
    if isinstance(dest, (int, float)) and not isinstance(dest, bool):
        destinations_count = int(dest)

    is_blocked = state.get("last_is_blocked")
    if isinstance(is_blocked, bool) and is_blocked:
        blocked = 1

    return (
        f"# HELP stopliga_sync_total Total sync attempts (inferred from consecutive_failures).\n"
        f"# TYPE stopliga_sync_total counter\n"
        f"stopliga_sync_total {sync_total}\n"
        f"# HELP stopliga_sync_failures_total Consecutive sync failures.\n"
        f"# TYPE stopliga_sync_failures_total gauge\n"
        f"stopliga_sync_failures_total {sync_failures}\n"
        f"# HELP stopliga_destinations_count Current number of blocked IP destinations.\n"
        f"# TYPE stopliga_destinations_count gauge\n"
        f"stopliga_destinations_count {destinations_count}\n"
        f"# HELP stopliga_blocked Whether blocking is currently active (1=yes, 0=no).\n"
        f"# TYPE stopliga_blocked gauge\n"
        f"stopliga_blocked {blocked}\n"
        f"# HELP stopliga_sync_last_timestamp_seconds Timestamp of last successful sync.\n"
        f"# TYPE stopliga_sync_last_timestamp_seconds gauge\n"
        f"stopliga_sync_last_timestamp_seconds {last_success_ts:.3f}\n"
    )


def _build_status_json(state: dict[str, Any], healthy: bool, health_msg: str, health_max_age: int) -> str:
    return json.dumps(
        {
            "healthy": healthy,
            "health_message": health_msg,
            "health_max_age_seconds": health_max_age,
            "status": state.get("status"),
            "last_success_at": state.get("last_success_at"),
            "last_error": state.get("last_error"),
            "last_is_blocked": state.get("last_is_blocked"),
            "desired_destinations": state.get("desired_destinations"),
            "consecutive_failures": state.get("consecutive_failures"),
            "route_name": state.get("route_name"),
            "site": state.get("site"),
        },
        ensure_ascii=False,
        indent=2,
    )


class _RequestHandler(BaseHTTPRequestHandler):
    server_version = "stopliga-http/0.1"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:
        logging.getLogger("stopliga.http").debug(
            "%s - %s", self.client_address[0], format % args
        )

    def _check_auth(self) -> bool:
        basic_auth = self.server.auth  # type: ignore[attr-defined]
        if not basic_auth:
            return True
        credentials = _parse_basic_auth(self.headers.get("Authorization"))
        if credentials is None or f"{credentials[0]}:{credentials[1]}" != basic_auth:
            self.send_response(STATUS_UNAUTHORIZED)
            self.send_header("WWW-Authenticate", 'Basic realm="stopliga"')
            self.end_headers()
            self.wfile.write(b'{"error":"unauthorized"}\n')
            return False
        return True

    def _send_json(self, status: int, payload: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload.encode("utf-8"))

    def _send_text(self, status: int, payload: str, content_type: str = "text/plain") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(payload.encode("utf-8"))

    def do_GET(self) -> None:
        if not self._check_auth():
            return

        path = self.path.rstrip("/") or _DEFAULT_PATH
        state_store: StateStore = self.server.state_store  # type: ignore[attr-defined]
        health_max_age: int = self.server.health_max_age  # type: ignore[attr-defined]
        state = _load_state_safe(state_store)

        if path == _HEALTHZ_PATH:
            healthy, msg = state_store.healthcheck(health_max_age) if state else (False, "no state file")
            self._send_text(
                STATUS_OK if healthy else STATUS_SERVICE_UNAVAILABLE,
                msg + "\n",
            )
        elif path == _METRICS_PATH:
            metrics = _compute_metrics(state)
            self._send_text(
                STATUS_OK,
                metrics,
                content_type="text/plain; version=0.0.4",
            )
        else:
            healthy, msg = state_store.healthcheck(health_max_age) if state else (False, "no state file")
            self._send_json(
                STATUS_OK if healthy else STATUS_SERVICE_UNAVAILABLE,
                _build_status_json(state, healthy, msg, health_max_age),
            )


class StopLigaHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        listen_addr: str,
        state_store: StateStore,
        health_max_age: int,
        auth: str | None = None,
    ) -> None:
        host, _, port_str = listen_addr.rpartition(":")
        if not host:
            host = "0.0.0.0"
        port = int(port_str) if port_str else 9090
        super().__init__((host, port), _RequestHandler)
        self.state_store = state_store  # type: ignore[attr-defined]
        self.health_max_age = health_max_age  # type: ignore[attr-defined]
        self.auth = auth  # type: ignore[attr-defined]


def start_http_server(config: Config, state_store: StateStore) -> StopLigaHTTPServer | None:
    if not config.http_listen:
        return None

    logger = logging.getLogger("stopliga.http")
    server = StopLigaHTTPServer(
        listen_addr=config.http_listen,
        state_store=state_store,
        health_max_age=config.resolved_health_max_age(),
        auth=config.http_basic_auth,
    )

    thread = threading.Thread(target=server.serve_forever, name="stopliga-http", daemon=True)
    thread.start()
    logger.info("http_server_started", listen=config.http_listen)
    return server
