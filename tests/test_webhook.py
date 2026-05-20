"""Tests for webhook notification."""

from __future__ import annotations

from unittest.mock import patch

from stopliga.models import Config
from stopliga.notifier import (
    NotificationState,
    _configured_notification_providers,
    _extract_webhook_message_id,
    _webhook_request_config,
    build_startup_notification_message,
)


class TestWebhookRequestConfig:
    def test_defaults(self) -> None:
        config = Config(webhook_url="https://hooks.example.com/webhook")
        req_config = _webhook_request_config(config)
        assert req_config.timeout == 10.0
        assert req_config.retries == 2
        assert req_config.verify_tls is True


class TestExtractWebhookMessageId:
    def test_none(self) -> None:
        assert _extract_webhook_message_id(None) is None

    def test_id_field(self) -> None:
        assert _extract_webhook_message_id({"id": "msg_123"}) == "msg_123"

    def test_message_id_field(self) -> None:
        assert _extract_webhook_message_id({"message_id": "456"}) == "456"

    def test_messageId_field(self) -> None:
        assert _extract_webhook_message_id({"messageId": "789"}) == "789"

    def test_int_id(self) -> None:
        assert _extract_webhook_message_id({"id": 42}) == "42"


class TestNotificationProviders:
    def test_webhook_included(self) -> None:
        config = Config(webhook_url="https://hooks.example.com")
        providers = _configured_notification_providers(config)
        assert "Webhook" in providers

    def test_webhook_not_included(self) -> None:
        config = Config()
        providers = _configured_notification_providers(config)
        assert "Webhook" not in providers


class TestStartupNotification:
    def test_includes_providers(self) -> None:
        config = Config(
            webhook_url="https://hooks.example.com",
            run_mode="loop",
            router_type="unifi",
        )
        msg = build_startup_notification_message(config)
        assert msg is not None
        assert "Webhook" in msg
        assert "StopLiga" in msg
