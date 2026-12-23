# encoding: utf-8
"""Slack webhook notification provider."""

from typing import Optional

import requests

from app import logger
from app.modules.notifications.base import BaseNotificationProvider
from app.modules.notifications.models import RunResult


class SlackProvider(BaseNotificationProvider):
    """Slack webhook notification provider with Block Kit support."""

    @property
    def name(self) -> str:
        return "slack"

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("webhook_url"))

    def send(self, result: RunResult) -> bool:
        """Send notification via Slack webhook."""
        if not self.enabled:
            return False

        try:
            channel = self.config.get("channel")
            username = self.config.get("username", "Deleterr")
            icon_emoji = self.config.get("icon_emoji", ":wastebasket:")

            payload = self._build_payload(result, channel, username, icon_emoji)

            response = requests.post(
                self.config.get("webhook_url"),
                json=payload,
                timeout=30,
            )
            response.raise_for_status()

            # Slack returns "ok" for successful requests
            if response.text != "ok":
                logger.error(
                    f"Slack notification failed: webhook returned HTTP {response.status_code} "
                    f"with unexpected body: {response.text[:500]}"
                )
                return False
            return True

        except requests.exceptions.HTTPError as e:
            # Avoid logging str(e): it includes the webhook URL, which contains a secret
            status = e.response.status_code if e.response is not None else "unknown"
            body = e.response.text[:500] if e.response is not None else ""
            logger.error(f"Slack notification failed: HTTP {status}, response: {body}")
            return False
        except requests.exceptions.RequestException as e:
            logger.error(f"Slack notification failed: {type(e).__name__}: {e}")
            return False

    def test_connection(self) -> bool:
        """Test Slack webhook connection."""
        if not self.enabled:
            return False

        try:
            response = requests.post(
                self.config.get("webhook_url"),
                json={
                    "text": "Deleterr connection test successful!",
                    "username": self.config.get("username", "Deleterr"),
                },
                timeout=30,
            )
            return response.text == "ok"
        except requests.exceptions.RequestException:
            return False

    def _build_failures_block(self, result: RunResult) -> dict:
        """List the failed libraries, escaped so errors cannot inject links or mentions."""
        lines = ["*Failed Libraries:*"]
        for line in self.build_failure_lines(result):
            escaped = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            lines.append(f"• {escaped}")
        text = "\n".join(lines)
        if len(text) > 3000:  # Slack section text limit
            text = text[:2997] + "..."
        return {"type": "section", "text": {"type": "mrkdwn", "text": text}}

    def _build_payload(
        self,
        result: RunResult,
        channel: Optional[str],
        username: str,
        icon_emoji: str,
    ) -> dict:
        """Build the Slack webhook payload with Block Kit."""
        blocks = []

        # Header block
        blocks.append(self._build_header_block(result))

        # Summary block (skip deletion stats for leaving_soon)
        if not result.is_leaving_soon:
            blocks.append(self._build_summary_block(result))

        if result.failed_libraries:
            blocks.append(self._build_failures_block(result))

        # Deleted items section
        if result.deleted_items:
            blocks.append({"type": "divider"})
            blocks.extend(self._build_deleted_blocks(result))

        # Moved items section
        if result.moved_items:
            blocks.append({"type": "divider"})
            blocks.extend(self._build_moved_blocks(result))

        # Preview section
        if result.preview_items:
            blocks.append({"type": "divider"})
            blocks.extend(self._build_preview_blocks(result))

        # Saved items section (for leaving_soon notifications)
        if result.saved_items:
            blocks.append({"type": "divider"})
            blocks.extend(self._build_saved_blocks(result))

        if result.skipped_items:
            blocks.append({"type": "divider"})
            blocks.extend(self._build_skipped_blocks(result))

        # Context/footer
        blocks.append(self._build_context_block(result))

        payload = {
            "username": username,
            "icon_emoji": icon_emoji,
            "blocks": blocks,
        }

        if channel:
            payload["channel"] = channel

        return payload

    def _build_header_block(self, result: RunResult) -> dict:
        """Build the header block."""
        title = self.build_title(result)
        return {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": title,
                "emoji": True,
            },
        }

    def _build_summary_block(self, result: RunResult) -> dict:
        """Build the summary section block."""
        freed_size = self.format_size(result.total_freed_bytes)

        movies_count = len(result.deleted_movies)
        shows_count = len(result.deleted_shows)

        parts = []
        if movies_count:
            parts.append(f"*{movies_count}* movies")
        if shows_count:
            parts.append(f"*{shows_count}* TV shows")

        item_summary = " and ".join(parts) if parts else "0 items"

        if result.is_dry_run:
            text = f"Would delete {item_summary}, freeing *{freed_size}*"
        else:
            text = f"Deleted {item_summary}, freed *{freed_size}*"
        if result.moved_items:
            moved_size = self.format_size(result.total_moved_bytes)
            moved_count = len(result.moved_items)
            if result.is_dry_run:
                text += f". Would move *{moved_count}* items ({moved_size}) to the archive"
            else:
                text += f". Moved *{moved_count}* items ({moved_size}) to the archive"
        if result.skipped_items:
            text += f". Skipped *{len(result.skipped_items)}* planned items"
        if result.error:
            text = self.build_summary(result)

        return {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": text,
            },
        }

    def _build_deleted_blocks(self, result: RunResult) -> list[dict]:
        """Build blocks for deleted items."""
        blocks = []

        # Section header
        blocks.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "*Deleted Items*",
            },
        })

        # Movies
        if result.deleted_movies:
            lines = ["*Movies:*"]
            for item in result.deleted_movies[:5]:
                lines.append(f"• {item.format_title()} - {self.format_size(item.size_bytes)}")
            if len(result.deleted_movies) > 5:
                lines.append(f"_...and {len(result.deleted_movies) - 5} more_")

            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "\n".join(lines),
                },
            })

        # TV Shows
        if result.deleted_shows:
            lines = ["*TV Shows:*"]
            for item in result.deleted_shows[:5]:
                lines.append(f"• {item.format_title()} - {self.format_size(item.size_bytes)}")
            if len(result.deleted_shows) > 5:
                lines.append(f"_...and {len(result.deleted_shows) - 5} more_")

            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "\n".join(lines),
                },
            })

        return blocks

    def _build_moved_blocks(self, result: RunResult) -> list[dict]:
        """Build blocks for items moved to the archive."""
        blocks = []
        heading = "*Would Move to Archive*" if result.is_dry_run else "*Moved to Archive*"
        blocks.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": heading,
            },
        })

        if result.moved_movies:
            lines = ["*Movies:*"]
            for item in result.moved_movies[:5]:
                lines.append(f"• {item.format_title()} - {self.format_size(item.size_bytes)}")
            if len(result.moved_movies) > 5:
                lines.append(f"_...and {len(result.moved_movies) - 5} more_")
            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "\n".join(lines),
                },
            })

        if result.moved_shows:
            lines = ["*TV Shows:*"]
            for item in result.moved_shows[:5]:
                lines.append(f"• {item.format_title()} - {self.format_size(item.size_bytes)}")
            if len(result.moved_shows) > 5:
                lines.append(f"_...and {len(result.moved_shows) - 5} more_")
            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "\n".join(lines),
                },
            })

        return blocks

    def _build_preview_blocks(self, result: RunResult) -> list[dict]:
        """Build blocks for preview items."""
        blocks = []

        preview_size = self.format_size(result.total_preview_bytes)
        preview_count = len(result.preview_items)

        heading = self.preview_heading(result)
        deletion_date_str = getattr(result, "deletion_date_str", None)
        if deletion_date_str:
            header_text = (
                f"*{heading}* ({preview_count} items, {preview_size}) - "
                f"{self.preview_date_label(result)}: *{deletion_date_str}*"
            )
        else:
            header_text = f"*{heading}* ({preview_count} items, {preview_size})"

        blocks.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": header_text,
            },
        })

        use_library_name = getattr(result, "is_leaving_soon", False)
        lines = []
        for item in result.preview_items[:5]:
            title = item.format_title_with_library() if use_library_name else item.format_title()
            lines.append(f"• {title} - {self.format_size(item.size_bytes)}")

        if len(result.preview_items) > 5:
            lines.append(f"_...and {len(result.preview_items) - 5} more_")

        blocks.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "\n".join(lines),
            },
        })

        return blocks

    def _build_saved_blocks(self, result: RunResult) -> list[dict]:
        """Build blocks for items saved from death row."""
        blocks = []

        blocks.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Saved from Deletion* ({len(result.saved_items)} items no longer scheduled for deletion)",
            },
        })

        lines = []
        for item in result.saved_items[:5]:
            lines.append(f"• {item.format_title_with_library()}")

        if len(result.saved_items) > 5:
            lines.append(f"_...and {len(result.saved_items) - 5} more_")

        blocks.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "\n".join(lines),
            },
        })

        return blocks

    def _build_skipped_blocks(self, result: RunResult) -> list[dict]:
        """Build blocks for planned titles that apply left alone."""
        lines = ["*Skipped planned items*"]
        lines.extend(f"• {line}" for line in self.build_skipped_lines(result, max_items=5))
        return [{
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "\n".join(lines),
            },
        }]

    def _build_context_block(self, result: RunResult) -> dict:
        """Build the context/footer block."""
        mode = "Dry Run" if result.is_dry_run else "Live"
        return {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Deleterr • {mode} Mode",
                },
            ],
        }
