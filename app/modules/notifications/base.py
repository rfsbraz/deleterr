# encoding: utf-8
"""Base class for notification providers."""

from abc import ABC, abstractmethod
from typing import Optional

from app.modules.notifications.models import DeletedItem, RunResult


class BaseNotificationProvider(ABC):
    """Abstract base class for notification providers."""

    def __init__(self, config: dict):
        """Initialize the provider with configuration."""
        self.config = config

    @property
    @abstractmethod
    def name(self) -> str:
        """Return the provider name."""
        pass

    @property
    @abstractmethod
    def enabled(self) -> bool:
        """Return whether the provider is properly configured and enabled."""
        pass

    @abstractmethod
    def send(self, result: RunResult) -> bool:
        """
        Send a notification with the run results.

        Args:
            result: The run result containing deleted and preview items.

        Returns:
            True if notification was sent successfully, False otherwise.
        """
        pass

    @abstractmethod
    def test_connection(self) -> bool:
        """
        Test the provider connection.

        Returns:
            True if connection is successful, False otherwise.
        """
        pass

    @staticmethod
    def format_size(size_bytes: int) -> str:
        """Format bytes as human-readable size."""
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if abs(size_bytes) < 1024.0:
                return f"{size_bytes:.2f} {unit}"
            size_bytes /= 1024.0
        return f"{size_bytes:.2f} PB"

    def build_title(self, result: RunResult) -> str:
        """Build the notification title."""
        if result.is_leaving_soon:
            return "Leaving Soon"
        prefix = "[DRY-RUN] " if result.is_dry_run else ""
        if result.error:
            return f"{prefix}Deleterr Run Failed"
        if result.failed_libraries:
            return f"{prefix}Deleterr Run Partially Failed"
        return f"{prefix}Deleterr Run Complete"

    def build_summary(self, result: RunResult) -> str:
        """Build the summary text."""
        if result.is_leaving_soon:
            if result.moving_to_archive:
                return "The following content is moving to archive"
            return "The following content is scheduled for removal"
        if result.error:
            return f"Run failed: {result.error}"
        if result.failed_libraries and not (result.deleted_items or result.moved_items or result.preview_items):
            count = len(result.failed_libraries)
            return f"{count} {'library' if count == 1 else 'libraries'} failed this run"
        deleted_count = len(result.deleted_items)
        freed_size = self.format_size(result.total_freed_bytes)
        moved_count = len(result.moved_items)
        moved_size = self.format_size(result.total_moved_bytes)

        skipped_count = len(result.skipped_items)
        if result.is_dry_run:
            summary = f"Would delete {deleted_count} items, freeing {freed_size}"
            if moved_count:
                summary += f". Would move {moved_count} items ({moved_size}) to the archive"
            if skipped_count:
                summary += f". Skipped {skipped_count} planned items"
            return summary
        summary = f"Deleted {deleted_count} items, freed {freed_size}"
        if moved_count:
            summary += f". Moved {moved_count} items ({moved_size}) to the archive"
        if skipped_count:
            summary += f". Skipped {skipped_count} planned items"
        return summary

    def build_skipped_lines(self, result: RunResult, max_items: int = 10) -> list[str]:
        """One line per skipped planned title, capped like the other item lists."""
        lines = [item.format_line() for item in result.skipped_items[:max_items]]
        remaining = len(result.skipped_items) - max_items
        if remaining > 0:
            lines.append(f"... and {remaining} more")
        return lines

    def build_failure_lines(self, result: RunResult) -> list[str]:
        """One "library: error" line per failed library."""
        return [f"{failure.name}: {failure.error}" for failure in result.failed_libraries]

    def build_item_list(
        self, items: list[DeletedItem], max_items: int = 10
    ) -> list[str]:
        """Build a list of formatted item strings."""
        lines = []
        for item in items[:max_items]:
            size = self.format_size(item.size_bytes)
            lines.append(f"• {item.format_title()} - {size}")

        if len(items) > max_items:
            remaining = len(items) - max_items
            lines.append(f"... and {remaining} more")

        return lines

    def build_preview_section(
        self, result: RunResult, max_items: int = 5
    ) -> Optional[str]:
        """Build the preview section if there are preview items."""
        if not result.preview_items:
            return None

        preview_count = len(result.preview_items)
        preview_size = self.format_size(result.total_preview_bytes)

        heading = self.preview_heading(result)
        lines = [f"{heading} ({preview_count} items, {preview_size}):"]
        lines.extend(self.build_item_list(result.preview_items, max_items))

        return "\n".join(lines)

    def preview_heading(self, result: RunResult) -> str:
        """Heading for items scheduled on the next run."""
        if result.is_leaving_soon and result.moving_to_archive:
            return "Moving to archive"
        return "Next Scheduled Deletions"

    def preview_date_label(self, result: RunResult) -> str:
        """Label for the date Leaving Soon items will be acted on."""
        if result.moving_to_archive:
            return "Move date"
        return "Removal date"
