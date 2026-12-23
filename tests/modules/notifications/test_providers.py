# encoding: utf-8
"""Tests for notification providers."""

from unittest.mock import MagicMock, patch

import pytest

from app.modules.notifications.models import DeletedItem, LibraryFailure, RunResult, SkippedItem
from app.modules.notifications.providers.webhook import WebhookProvider
from app.modules.notifications.providers.discord import DiscordProvider
from app.modules.notifications.providers.email import DEFAULT_TEMPLATE_PATH, EmailProvider
from app.modules.notifications.providers.slack import SlackProvider
from app.modules.notifications.providers.telegram import TelegramProvider


def create_test_result(
    is_dry_run=True,
    deleted_movies=0,
    deleted_shows=0,
    preview_movies=0,
    preview_shows=0,
):
    """Helper to create a test RunResult."""
    result = RunResult(is_dry_run=is_dry_run)

    for i in range(deleted_movies):
        result.add_deleted(
            DeletedItem(f"Movie {i+1}", 2020 + i, "movie", 1000000000 * (i + 1), "Movies", "Radarr")
        )

    for i in range(deleted_shows):
        result.add_deleted(
            DeletedItem(f"Show {i+1}", 2018 + i, "show", 5000000000 * (i + 1), "TV Shows", "Sonarr")
        )

    for i in range(preview_movies):
        result.add_preview(
            DeletedItem(f"Preview Movie {i+1}", 2021 + i, "movie", 2000000000 * (i + 1), "Movies", "Radarr")
        )

    for i in range(preview_shows):
        result.add_preview(
            DeletedItem(f"Preview Show {i+1}", 2019 + i, "show", 3000000000 * (i + 1), "TV Shows", "Sonarr")
        )

    return result


@pytest.mark.unit
class TestWebhookProvider:
    """Tests for WebhookProvider."""

    def test_is_enabled_with_url(self):
        """Test provider is enabled when URL is configured."""
        provider = WebhookProvider({"url": "https://example.com/webhook"})
        assert provider.enabled is True

    def test_is_enabled_without_url(self):
        """Test provider is disabled when URL is not configured."""
        provider = WebhookProvider({})
        assert provider.enabled is False

    def test_is_enabled_with_empty_url(self):
        """Test provider is disabled when URL is empty."""
        provider = WebhookProvider({"url": ""})
        assert provider.enabled is False

    def test_name(self):
        """Test provider name."""
        provider = WebhookProvider({})
        assert provider.name == "webhook"

    @patch("app.modules.notifications.providers.webhook.requests.request")
    def test_send_success(self, mock_request):
        """Test successful webhook send."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_request.return_value = mock_response

        provider = WebhookProvider({"url": "https://example.com/webhook"})
        result = create_test_result(deleted_movies=2, deleted_shows=1)

        success = provider.send(result)

        assert success is True
        mock_request.assert_called_once()

        # Verify the call arguments
        call_kwargs = mock_request.call_args[1]
        assert call_kwargs["method"] == "POST"
        assert call_kwargs["url"] == "https://example.com/webhook"
        assert "json" in call_kwargs

    @patch("app.modules.notifications.providers.webhook.requests.request")
    def test_send_failure(self, mock_request):
        """Test failed webhook send."""
        import requests as req
        mock_request.side_effect = req.exceptions.RequestException("Connection error")

        provider = WebhookProvider({"url": "https://example.com/webhook"})
        result = create_test_result(deleted_movies=1)

        success = provider.send(result)

        assert success is False

    def test_send_disabled(self):
        """Test send returns False when provider is disabled."""
        provider = WebhookProvider({})
        result = create_test_result(deleted_movies=1)

        success = provider.send(result)

        assert success is False

    @patch("app.modules.notifications.providers.webhook.requests.request")
    def test_custom_method(self, mock_request):
        """Test custom HTTP method."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_request.return_value = mock_response

        provider = WebhookProvider({"url": "https://example.com/webhook", "method": "PUT"})
        result = create_test_result(deleted_movies=1)

        provider.send(result)

        call_kwargs = mock_request.call_args[1]
        assert call_kwargs["method"] == "PUT"

    @patch("app.modules.notifications.providers.webhook.requests.request")
    def test_custom_headers(self, mock_request):
        """Test custom headers."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_request.return_value = mock_response

        provider = WebhookProvider({
            "url": "https://example.com/webhook",
            "headers": {"Authorization": "Bearer token123"},
        })
        result = create_test_result(deleted_movies=1)

        provider.send(result)

        call_kwargs = mock_request.call_args[1]
        assert "Authorization" in call_kwargs["headers"]
        assert call_kwargs["headers"]["Authorization"] == "Bearer token123"

    def test_build_payload_structure(self):
        """Test webhook payload structure."""
        provider = WebhookProvider({"url": "https://example.com/webhook"})
        result = create_test_result(
            is_dry_run=True,
            deleted_movies=2,
            deleted_shows=1,
            preview_movies=1,
        )

        payload = provider._build_payload(result)

        assert payload["type"] == "deleterr_run_complete"
        assert payload["is_dry_run"] is True
        assert "timestamp" in payload
        assert "summary" in payload
        assert payload["summary"]["deleted_count"] == 3
        assert "deleted" in payload
        assert len(payload["deleted"]["movies"]) == 2
        assert len(payload["deleted"]["shows"]) == 1
        assert "preview" in payload
        assert len(payload["preview"]["movies"]) == 1


@pytest.mark.unit
class TestDiscordProvider:
    """Tests for DiscordProvider."""

    def test_is_enabled_with_webhook_url(self):
        """Test provider is enabled when webhook URL is configured."""
        provider = DiscordProvider({"webhook_url": "https://discord.com/api/webhooks/..."})
        assert provider.enabled is True

    def test_is_enabled_without_webhook_url(self):
        """Test provider is disabled when webhook URL is not configured."""
        provider = DiscordProvider({})
        assert provider.enabled is False

    def test_name(self):
        """Test provider name."""
        provider = DiscordProvider({})
        assert provider.name == "discord"

    @patch("app.modules.notifications.providers.discord.requests.post")
    def test_send_success(self, mock_post):
        """Test successful Discord send."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_post.return_value = mock_response

        provider = DiscordProvider({"webhook_url": "https://discord.com/api/webhooks/..."})
        result = create_test_result(deleted_movies=2, deleted_shows=1)

        success = provider.send(result)

        assert success is True
        mock_post.assert_called_once()

    @patch("app.modules.notifications.providers.discord.requests.post")
    def test_send_failure(self, mock_post):
        """Test failed Discord send."""
        import requests as req
        mock_post.side_effect = req.exceptions.RequestException("Connection error")

        provider = DiscordProvider({"webhook_url": "https://discord.com/api/webhooks/..."})
        result = create_test_result(deleted_movies=1)

        success = provider.send(result)

        assert success is False

    @patch("app.modules.notifications.providers.discord.requests.post")
    def test_send_http_error_logs_status_and_body(self, mock_post, caplog):
        """Test that HTTP errors log status code and response body, but not the webhook URL."""
        import logging
        import requests as req

        webhook_url = "https://discord.com/api/webhooks/123456/secret-token"

        mock_response = MagicMock()
        mock_response.status_code = 429
        mock_response.text = '{"message": "You are being rate limited.", "retry_after": 1.5}'
        mock_response.raise_for_status.side_effect = req.exceptions.HTTPError(
            f"429 Too Many Requests for url: {webhook_url}",
            response=mock_response,
        )
        mock_post.return_value = mock_response

        provider = DiscordProvider({"webhook_url": webhook_url})
        result = create_test_result(deleted_movies=1)

        with caplog.at_level(logging.ERROR):
            success = provider.send(result)

        assert success is False
        error_messages = [r.message for r in caplog.records if r.levelno >= logging.ERROR]
        assert any(
            "429" in msg and "rate limited" in msg for msg in error_messages
        ), f"Expected status and body in error log, got: {error_messages}"
        # The webhook URL contains a secret and must not be logged
        assert not any("secret-token" in msg for msg in error_messages)

    @patch("app.modules.notifications.providers.discord.requests.post")
    def test_send_http_error_truncates_body(self, mock_post, caplog):
        """Test that long response bodies are truncated in error logs."""
        import logging
        import requests as req

        mock_response = MagicMock()
        mock_response.status_code = 400
        mock_response.text = "x" * 2000
        mock_response.raise_for_status.side_effect = req.exceptions.HTTPError(
            "400 Bad Request", response=mock_response
        )
        mock_post.return_value = mock_response

        provider = DiscordProvider({"webhook_url": "https://discord.com/api/webhooks/..."})
        result = create_test_result(deleted_movies=1)

        with caplog.at_level(logging.ERROR):
            success = provider.send(result)

        assert success is False
        error_messages = [r.message for r in caplog.records if r.levelno >= logging.ERROR]
        assert error_messages, "Expected an error log"
        assert all(len(msg) < 1000 for msg in error_messages)

    @patch("app.modules.notifications.providers.discord.requests.post")
    def test_custom_username(self, mock_post):
        """Test custom username."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_post.return_value = mock_response

        provider = DiscordProvider({
            "webhook_url": "https://discord.com/api/webhooks/...",
            "username": "MyBot",
        })
        result = create_test_result(deleted_movies=1)

        provider.send(result)

        call_kwargs = mock_post.call_args[1]
        assert call_kwargs["json"]["username"] == "MyBot"

    def test_build_payload_embeds(self):
        """Test Discord payload has embeds."""
        provider = DiscordProvider({"webhook_url": "https://discord.com/api/webhooks/..."})
        result = create_test_result(deleted_movies=2, preview_movies=1)

        payload = provider._build_payload(result, "Deleterr", None)

        assert "embeds" in payload
        assert len(payload["embeds"]) >= 1  # At least main embed
        assert payload["username"] == "Deleterr"


@pytest.mark.unit
class TestSlackProvider:
    """Tests for SlackProvider."""

    def test_is_enabled_with_webhook_url(self):
        """Test provider is enabled when webhook URL is configured."""
        provider = SlackProvider({"webhook_url": "https://hooks.slack.com/services/..."})
        assert provider.enabled is True

    def test_is_enabled_without_webhook_url(self):
        """Test provider is disabled when webhook URL is not configured."""
        provider = SlackProvider({})
        assert provider.enabled is False

    def test_name(self):
        """Test provider name."""
        provider = SlackProvider({})
        assert provider.name == "slack"

    @patch("app.modules.notifications.providers.slack.requests.post")
    def test_send_success(self, mock_post):
        """Test successful Slack send."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.text = "ok"
        mock_post.return_value = mock_response

        provider = SlackProvider({"webhook_url": "https://hooks.slack.com/services/..."})
        result = create_test_result(deleted_movies=2)

        success = provider.send(result)

        assert success is True
        mock_post.assert_called_once()

    @patch("app.modules.notifications.providers.slack.requests.post")
    def test_send_not_ok(self, mock_post, caplog):
        """Test Slack send with non-ok response logs an error."""
        import logging

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "invalid_token"
        mock_post.return_value = mock_response

        provider = SlackProvider({"webhook_url": "https://hooks.slack.com/services/..."})
        result = create_test_result(deleted_movies=1)

        with caplog.at_level(logging.ERROR):
            success = provider.send(result)

        assert success is False
        error_messages = [r.message for r in caplog.records if r.levelno >= logging.ERROR]
        assert any(
            "invalid_token" in msg for msg in error_messages
        ), f"Expected error log with response body, got: {error_messages}"

    @patch("app.modules.notifications.providers.slack.requests.post")
    def test_send_http_error_logs_status_without_url(self, mock_post, caplog):
        """Test that HTTP errors log status and body, but not the webhook URL."""
        import logging
        import requests as req

        webhook_url = "https://hooks.slack.com/services/T00/B00/secret-token"

        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_response.text = "no_service"
        mock_response.raise_for_status.side_effect = req.exceptions.HTTPError(
            f"404 Not Found for url: {webhook_url}",
            response=mock_response,
        )
        mock_post.return_value = mock_response

        provider = SlackProvider({"webhook_url": webhook_url})
        result = create_test_result(deleted_movies=1)

        with caplog.at_level(logging.ERROR):
            success = provider.send(result)

        assert success is False
        error_messages = [r.message for r in caplog.records if r.levelno >= logging.ERROR]
        assert any(
            "404" in msg and "no_service" in msg for msg in error_messages
        ), f"Expected status and body in error log, got: {error_messages}"
        # The webhook URL contains a secret and must not be logged
        assert not any("secret-token" in msg for msg in error_messages)

    @patch("app.modules.notifications.providers.slack.requests.post")
    def test_custom_channel(self, mock_post):
        """Test custom channel."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.text = "ok"
        mock_post.return_value = mock_response

        provider = SlackProvider({
            "webhook_url": "https://hooks.slack.com/services/...",
            "channel": "#media-cleanup",
        })
        result = create_test_result(deleted_movies=1)

        provider.send(result)

        call_kwargs = mock_post.call_args[1]
        assert call_kwargs["json"]["channel"] == "#media-cleanup"

    def test_build_payload_blocks(self):
        """Test Slack payload has blocks."""
        provider = SlackProvider({"webhook_url": "https://hooks.slack.com/services/..."})
        result = create_test_result(deleted_movies=2)

        payload = provider._build_payload(result, None, "Deleterr", ":wastebasket:")

        assert "blocks" in payload
        assert len(payload["blocks"]) >= 1
        assert payload["username"] == "Deleterr"


@pytest.mark.unit
class TestTelegramProvider:
    """Tests for TelegramProvider."""

    def test_is_enabled_with_both_required(self):
        """Test provider is enabled when both bot_token and chat_id are configured."""
        provider = TelegramProvider({"bot_token": "123:ABC", "chat_id": "456"})
        assert provider.enabled is True

    def test_is_enabled_without_bot_token(self):
        """Test provider is disabled when bot_token is missing."""
        provider = TelegramProvider({"chat_id": "456"})
        assert provider.enabled is False

    def test_is_enabled_without_chat_id(self):
        """Test provider is disabled when chat_id is missing."""
        provider = TelegramProvider({"bot_token": "123:ABC"})
        assert provider.enabled is False

    def test_name(self):
        """Test provider name."""
        provider = TelegramProvider({})
        assert provider.name == "telegram"

    @patch("app.modules.notifications.providers.telegram.requests.post")
    def test_send_success(self, mock_post):
        """Test successful Telegram send."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"ok": True}
        mock_post.return_value = mock_response

        provider = TelegramProvider({"bot_token": "123:ABC", "chat_id": "456"})
        result = create_test_result(deleted_movies=2)

        success = provider.send(result)

        assert success is True
        mock_post.assert_called_once()

    @patch("app.modules.notifications.providers.telegram.requests.post")
    def test_send_api_error(self, mock_post):
        """Test Telegram send with API error."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"ok": False, "description": "Bad Request"}
        mock_post.return_value = mock_response

        provider = TelegramProvider({"bot_token": "123:ABC", "chat_id": "456"})
        result = create_test_result(deleted_movies=1)

        success = provider.send(result)

        assert success is False

    def test_escape_markdown(self):
        """Test Telegram markdown escaping."""
        provider = TelegramProvider({})

        escaped = provider._escape_markdown("Test (2020) - 5.5 GB")

        # Should escape special characters
        assert "\\(" in escaped
        assert "\\)" in escaped
        assert "\\-" in escaped
        assert "\\." in escaped

    @patch("app.modules.notifications.providers.telegram.requests.get")
    def test_test_connection_success(self, mock_get):
        """Test successful connection test."""
        mock_response = MagicMock()
        mock_response.json.return_value = {"ok": True}
        mock_get.return_value = mock_response

        provider = TelegramProvider({"bot_token": "123:ABC", "chat_id": "456"})

        result = provider.test_connection()

        assert result is True


@pytest.mark.unit
class TestEmailProvider:
    """Tests for EmailProvider."""

    def test_is_enabled_with_required_fields(self):
        """Test provider is enabled when all required fields are configured."""
        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })
        assert provider.enabled is True

    def test_is_enabled_without_smtp_server(self):
        """Test provider is disabled when smtp_server is missing."""
        provider = EmailProvider({
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })
        assert provider.enabled is False

    def test_is_enabled_without_from_address(self):
        """Test provider is disabled when from_address is missing."""
        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "to_addresses": ["user@example.com"],
        })
        assert provider.enabled is False

    def test_is_enabled_without_to_addresses(self):
        """Test provider is disabled when to_addresses is missing."""
        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
        })
        assert provider.enabled is False

    def test_is_enabled_with_empty_to_addresses(self):
        """Test provider is disabled when to_addresses is empty."""
        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": [],
        })
        assert provider.enabled is False

    def test_name(self):
        """Test provider name."""
        provider = EmailProvider({})
        assert provider.name == "email"

    @patch("app.modules.notifications.providers.email.smtplib.SMTP")
    def test_send_success(self, mock_smtp_class):
        """Test successful email send."""
        mock_smtp = MagicMock()
        mock_smtp_class.return_value = mock_smtp

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "smtp_port": 587,
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
            "use_tls": True,
        })
        result = create_test_result(deleted_movies=2, deleted_shows=1)

        success = provider.send(result)

        assert success is True
        mock_smtp.starttls.assert_called_once()
        mock_smtp.sendmail.assert_called_once()
        mock_smtp.quit.assert_called_once()

    @patch("app.modules.notifications.providers.email.smtplib.SMTP")
    def test_send_with_auth(self, mock_smtp_class):
        """Test email send with authentication."""
        mock_smtp = MagicMock()
        mock_smtp_class.return_value = mock_smtp

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "smtp_username": "user",
            "smtp_password": "pass",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })
        result = create_test_result(deleted_movies=1)

        provider.send(result)

        mock_smtp.login.assert_called_once_with("user", "pass")

    @patch("app.modules.notifications.providers.email.smtplib.SMTP_SSL")
    def test_send_with_ssl(self, mock_smtp_ssl_class):
        """Test email send with SSL."""
        mock_smtp = MagicMock()
        mock_smtp_ssl_class.return_value = mock_smtp

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "smtp_port": 465,
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
            "use_ssl": True,
            "use_tls": False,
        })
        result = create_test_result(deleted_movies=1)

        success = provider.send(result)

        assert success is True
        mock_smtp_ssl_class.assert_called_once()

    @patch("app.modules.notifications.providers.email.smtplib.SMTP")
    def test_smtp_connection_uses_timeout(self, mock_smtp_class):
        """Test plain/STARTTLS SMTP connection is created with a timeout."""
        from app.modules.notifications.providers.email import SMTP_TIMEOUT_SECONDS

        mock_smtp = MagicMock()
        mock_smtp_class.return_value = mock_smtp

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "smtp_port": 587,
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })

        provider._create_smtp_connection()

        mock_smtp_class.assert_called_once_with(
            "smtp.example.com", 587, timeout=SMTP_TIMEOUT_SECONDS
        )

    @patch("app.modules.notifications.providers.email.smtplib.SMTP_SSL")
    def test_smtp_ssl_connection_uses_timeout(self, mock_smtp_ssl_class):
        """Test implicit SSL SMTP connection is created with a timeout."""
        from app.modules.notifications.providers.email import SMTP_TIMEOUT_SECONDS

        mock_smtp = MagicMock()
        mock_smtp_ssl_class.return_value = mock_smtp

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "smtp_port": 465,
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
            "use_ssl": True,
            "use_tls": False,
        })

        provider._create_smtp_connection()

        assert mock_smtp_ssl_class.call_count == 1
        _, kwargs = mock_smtp_ssl_class.call_args
        assert kwargs["timeout"] == SMTP_TIMEOUT_SECONDS

    @patch("app.modules.notifications.providers.email.smtplib.SMTP")
    def test_send_failure(self, mock_smtp_class):
        """Test failed email send."""
        mock_smtp_class.side_effect = Exception("Connection failed")

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })
        result = create_test_result(deleted_movies=1)

        success = provider.send(result)

        assert success is False

    def test_send_disabled(self):
        """Test send returns False when provider is disabled."""
        provider = EmailProvider({})
        result = create_test_result(deleted_movies=1)

        success = provider.send(result)

        assert success is False

    def test_build_run_summary_html_contains_items(self):
        """Test that HTML summary contains deleted items."""
        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })
        result = create_test_result(deleted_movies=2, deleted_shows=1)

        html = provider._build_run_summary_html(result)

        assert "Movie 1" in html
        assert "Movie 2" in html
        assert "Show 1" in html
        assert "Deleted Movies" in html
        assert "Deleted TV Shows" in html

    def test_build_run_summary_text_contains_items(self):
        """Test that plain text summary contains deleted items."""
        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })
        result = create_test_result(deleted_movies=1, deleted_shows=1)

        text = provider._build_run_summary_text(result)

        assert "Movie 1" in text
        assert "Show 1" in text

    def test_skipped_planned_titles_are_named_with_the_reason(self):
        result = create_test_result(deleted_movies=1)
        result.add_skipped(SkippedItem("Old Western", 2001, "Films", "exclude.titles", arr_id=1))
        email = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })

        assert "Old Western (2001): exclude.titles" in email._build_run_summary_text(result)
        assert "Old Western (2001): exclude.titles" in email._build_run_summary_html(result)
        discord = DiscordProvider({"webhook_url": "https://discord.example/webhook"})
        assert any(
            "Old Western" in embed.get("description", "")
            for embed in discord._build_payload(result, "deleterr", None)["embeds"]
        )

    @patch("app.modules.notifications.providers.email.smtplib.SMTP")
    def test_send_leaving_soon_success(self, mock_smtp_class):
        """Test successful leaving soon email send."""
        mock_smtp = MagicMock()
        mock_smtp_class.return_value = mock_smtp

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })

        items = [
            DeletedItem("Movie 1", 2020, "movie", 1000000000, "Movies", "Radarr"),
            DeletedItem("Show 1", 2019, "show", 2000000000, "TV Shows", "Sonarr"),
        ]

        success = provider.send_leaving_soon(items)

        assert success is True
        mock_smtp.sendmail.assert_called_once()

    @patch("app.modules.notifications.providers.email.smtplib.SMTP")
    def test_send_leaving_soon_with_context(self, mock_smtp_class):
        """Test leaving soon email with context variables."""
        mock_smtp = MagicMock()
        mock_smtp_class.return_value = mock_smtp

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })

        items = [
            DeletedItem("Movie 1", 2020, "movie", 1000000000, "Movies", "Radarr"),
        ]

        success = provider.send_leaving_soon(
            items,
            context={
                "plex_url": "https://plex.local:32400",
                "seerr_url": "https://seerr.local:5055",
            },
        )

        assert success is True

    def test_build_leaving_soon_context(self):
        """Test building leaving soon context."""
        provider = EmailProvider({})

        items = [
            DeletedItem("Movie 1", 2020, "movie", 1000000000, "Movies", "Radarr"),
            DeletedItem("Movie 2", 2021, "movie", 2000000000, "Movies", "Radarr"),
            DeletedItem("Show 1", 2019, "show", 3000000000, "TV Shows", "Sonarr"),
        ]

        context = provider._build_leaving_soon_context(items, {"plex_url": "http://test"})

        assert len(context["movies"]) == 2
        assert len(context["shows"]) == 1
        assert context["total_count"] == 3
        assert context["movie_count"] == 2
        assert context["show_count"] == 1
        assert context["plex_url"] == "http://test"

    def test_default_template_exists(self):
        """Test the default leaving soon template ships with the application."""
        assert DEFAULT_TEMPLATE_PATH.exists(), (
            f"Default leaving soon template missing at {DEFAULT_TEMPLATE_PATH}. "
            "Without it, every email silently falls back to the built-in HTML."
        )
        assert DEFAULT_TEMPLATE_PATH.read_text(encoding="utf-8").strip()

    def test_default_template_renders_with_full_context(self):
        """Test the default template renders through the provider's real code path."""
        provider = EmailProvider({})

        items = [
            DeletedItem("Movie 1", 2020, "movie", 1000000000, "Movies", "Radarr"),
            DeletedItem("Show 1", 2019, "show", 2000000000, "TV Shows", "Sonarr"),
        ]

        context = provider._build_leaving_soon_context(
            items,
            {
                "plex_url": "https://plex.local:32400",
                "seerr_url": "https://seerr.local:5055",
                "deletion_date_str": "June 20, 2026",
            },
            saved_items=[items[0]],
        )

        html = provider._render_leaving_soon_template(None, context)

        # The shipped template was used, not the built-in fallback
        assert "How to Keep a Title" in html

        # Items, dates, links and totals from the context are rendered
        assert "Movie 1" in html
        assert "Show 1" in html
        assert "2020" in html
        assert "June 20, 2026" in html
        assert "https://plex.local:32400" in html
        assert "https://seerr.local:5055" in html
        assert "2 items" in html

    def test_default_template_renders_with_minimal_context(self):
        """Test the default template renders without optional context variables."""
        provider = EmailProvider({})

        items = [
            DeletedItem("Movie 1", 2020, "movie", 1000000000, "Movies", "Radarr"),
        ]

        context = provider._build_leaving_soon_context(items, {})

        html = provider._render_leaving_soon_template(None, context)

        assert "How to Keep a Title" in html
        assert "Movie 1" in html
        assert "scheduled for deletion on the next cleanup cycle" in html

    @patch("app.modules.notifications.providers.email.smtplib.SMTP")
    def test_test_connection_success(self, mock_smtp_class):
        """Test successful connection test."""
        mock_smtp = MagicMock()
        mock_smtp_class.return_value = mock_smtp

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })

        result = provider.test_connection()

        assert result is True
        mock_smtp.quit.assert_called_once()

    @patch("app.modules.notifications.providers.email.smtplib.SMTP")
    def test_test_connection_failure(self, mock_smtp_class):
        """Test failed connection test."""
        mock_smtp_class.side_effect = Exception("Connection refused")

        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })

        result = provider.test_connection()

        assert result is False


class TestRunFailureRendering:
    """Every provider renders a failed run as a failure, not as an empty success (#293)."""

    def _failed(self, is_dry_run=False):
        return RunResult(is_dry_run=is_dry_run, error="Plex unreachable")

    def test_base_title_and_summary(self):
        provider = WebhookProvider({"url": "http://x"})
        assert provider.build_title(self._failed()) == "Deleterr Run Failed"
        assert provider.build_title(self._failed(is_dry_run=True)) == "[DRY-RUN] Deleterr Run Failed"
        assert provider.build_summary(self._failed()) == "Run failed: Plex unreachable"

    def test_webhook_payload(self):
        payload = WebhookProvider({"url": "http://x"})._build_payload(self._failed())
        assert payload["type"] == "deleterr_run_failed"
        assert payload["error"] == "Plex unreachable"

    def test_discord_payload(self):
        payload = DiscordProvider({"webhook_url": "http://x"})._build_payload(self._failed(), "Deleterr", None)
        embed = payload["embeds"][0]
        assert embed["title"] == "Deleterr Run Failed"
        assert "Plex unreachable" in embed["description"]

    def test_slack_payload(self):
        payload = SlackProvider({"webhook_url": "http://x"})._build_payload(self._failed(), None, "Deleterr", ":wastebasket:")
        text = str(payload["blocks"])
        assert "Deleterr Run Failed" in text
        assert "Plex unreachable" in text
        assert "Deleted 0 items" not in text

    def test_telegram_message(self):
        message = TelegramProvider({"bot_token": "1:A", "chat_id": "2"})._build_message(self._failed())
        assert "Run Failed" in message
        assert "Plex unreachable" in message

    def test_email_subject(self):
        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })
        with patch.object(provider, "_send_email", return_value=True) as mock_send:
            provider.send(self._failed())
        subject, html, text = mock_send.call_args[0]
        assert subject == "Deleterr Run Failed"
        assert "Plex unreachable" in text


class TestPartialRunRendering:
    """Every provider lists the libraries that failed in a partial run (#344)."""

    ERROR = "Unknown sort field <size_on_disk>"

    def _partial(self, deleted=True):
        result = RunResult(is_dry_run=False)
        if deleted:
            result.add_deleted(DeletedItem("Synthetic Movie", 2001, "movie", 1000, "Movies", "Radarr"))
        result.failed_libraries.append(LibraryFailure("Kids Movies", self.ERROR))
        return result

    def test_base_title_and_summary(self):
        provider = WebhookProvider({"url": "http://x"})
        assert provider.build_title(self._partial()) == "Deleterr Run Partially Failed"
        assert provider.build_summary(self._partial()) == "Deleted 1 items, freed 1000.00 B"
        assert provider.build_summary(self._partial(deleted=False)) == "1 library failed this run"
        assert provider.build_failure_lines(self._partial()) == [f"Kids Movies: {self.ERROR}"]

    def test_webhook_payload(self):
        payload = WebhookProvider({"url": "http://x"})._build_payload(self._partial())
        assert payload["failed_libraries"] == [{"library": "Kids Movies", "error": self.ERROR}]

    def test_webhook_payload_without_failures_has_empty_list(self):
        payload = WebhookProvider({"url": "http://x"})._build_payload(RunResult())
        assert payload["failed_libraries"] == []

    def test_discord_payload(self):
        payload = DiscordProvider({"webhook_url": "http://x"})._build_payload(self._partial(), "Deleterr", None)
        embed = payload["embeds"][0]
        assert embed["title"] == "Deleterr Run Partially Failed"
        assert embed["color"] == DiscordProvider.COLOR_WARNING
        failed = [f for f in embed["fields"] if f["name"] == "Failed Libraries"]
        assert failed and f"Kids Movies: {self.ERROR}" in failed[0]["value"]

    def test_slack_payload(self):
        payload = SlackProvider({"webhook_url": "http://x"})._build_payload(
            self._partial(), None, "Deleterr", ":wastebasket:"
        )
        text = str(payload["blocks"])
        assert "Deleterr Run Partially Failed" in text
        assert "Failed Libraries" in text
        assert "Kids Movies: Unknown sort field &lt;size_on_disk&gt;" in text

    def test_telegram_message(self):
        message = TelegramProvider({"bot_token": "1:A", "chat_id": "2"})._build_message(self._partial())
        assert "*Failed Libraries:*" in message
        assert "Kids Movies: Unknown sort field <size\\_on\\_disk\\>" in message

    def test_email_lists_failures_escaped(self):
        provider = EmailProvider({
            "smtp_server": "smtp.example.com",
            "from_address": "test@example.com",
            "to_addresses": ["user@example.com"],
        })
        with patch.object(provider, "_send_email", return_value=True) as mock_send:
            provider.send(self._partial())
        subject, html, text = mock_send.call_args[0]
        assert subject == "Deleterr Run Partially Failed"
        assert "Kids Movies: Unknown sort field &lt;size_on_disk&gt;" in html
        assert f"Kids Movies: {self.ERROR}" in text
