"""Tests for the optional HTTP server."""

from __future__ import annotations

import io
import json
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import MagicMock, patch

from stopliga.http_server import (
    _build_status_json,
    _compute_metrics,
    _parse_basic_auth,
    StopLigaHTTPServer,
)


class TestBasicAuth:
    def test_no_header(self) -> None:
        assert _parse_basic_auth(None) is None

    def test_not_basic(self) -> None:
        assert _parse_basic_auth("Bearer token") is None

    def test_valid(self) -> None:
        assert _parse_basic_auth("Basic dXNlcjpwYXNz") == ("user", "pass")

    def test_no_colon(self) -> None:
        assert _parse_basic_auth("Basic dXNlcg==") is None

    def test_invalid_base64(self) -> None:
        assert _parse_basic_auth("Basic !!!") is None


class TestComputeMetrics:
    def test_empty_state(self) -> None:
        result = _compute_metrics({})
        assert "stopliga_sync_total 0" in result
        assert "stopliga_sync_failures_total 0" in result
        assert "stopliga_destinations_count 0" in result
        assert "stopliga_blocked 0" in result

    def test_blocked_state(self) -> None:
        state = {
            "consecutive_failures": 0,
            "desired_destinations": 42,
            "last_is_blocked": True,
        }
        result = _compute_metrics(state)
        assert "stopliga_blocked 1" in result
        assert "stopliga_destinations_count 42" in result

    def test_failures(self) -> None:
        state = {"consecutive_failures": 3}
        result = _compute_metrics(state)
        assert "stopliga_sync_total 3" in result
        assert "stopliga_sync_failures_total 3" in result


class TestBuildStatusJSON:
    def test_basic(self) -> None:
        state = {
            "status": "success",
            "last_success_at": "2026-01-01T00:00:00+00:00",
            "route_name": "StopLiga",
            "site": "default",
        }
        result = _build_status_json(state, True, "healthy", 900)
        payload = json.loads(result)
        assert payload["healthy"] is True
        assert payload["route_name"] == "StopLiga"
        assert payload["health_max_age_seconds"] == 900


class TestServer:
    def test_init(self, tmp_path: Path) -> None:
        from stopliga.state import StateStore

        state_file = tmp_path / "state.json"
        store = StateStore(state_file)
        server = StopLigaHTTPServer(
            listen_addr="127.0.0.1:0",
            state_store=store,
            health_max_age=900,
        )
        assert server.state_store is store
        assert server.health_max_age == 900
        assert server.auth is None
        server.server_close()
