# encoding: utf-8
"""Notification manager that orchestrates all notification providers."""

from datetime import datetime
from typing import Optional

from app import logger
from app.modules.notifications.models import DeletedItem, RunResult


class NotificationManager:
    """Manages and coordinates notification providers."""

    def __init__(self, config):
        """
        Initialize the notification manager.

        Args:
            config: Application configuration object with settings attribute.
        """
        self.config = config
        self.providers = []
        self.leaving_soon_providers = []
        self._notification_config = config.settings.get("notifications", {})
        self._leaving_soon_config = self._notification_config.get("leaving_soon", {})

        # Only initialize providers if notifications are enabled
        if self._notification_config.get("enabled", True):
            self._init_providers()

        # Initialize leaving_soon providers (separate from regular notifications)
        if self._leaving_soon_config:
            self._init_leaving_soon_providers()

    def _init_providers(self) -> None:
        """Initialize configured notification providers."""
        from app.modules.notifications.providers import (
            DiscordProvider,
            EmailProvider,
            SlackProvider,
            TelegramProvider,
            WebhookProvider,
        )

        provider_classes = {
            "discord": DiscordProvider,
            "email": EmailProvider,
            "slack": SlackProvider,
            "telegram": TelegramProvider,
            "webhook": WebhookProvider,
        }

        for name, provider_class in provider_classes.items():
            provider_config = self._notification_config.get(name, {})
            if provider_config:
                provider = provider_class(provider_config)
                if provider.enabled:
                    self.providers.append(provider)
                    logger.debug(f"Initialized {name} notification provider")

    def _init_leaving_soon_providers(self) -> None:
        """Initialize leaving_soon notification providers (separate from regular providers)."""
        from app.modules.notifications.providers import (
            DiscordProvider,
            EmailProvider,
            SlackProvider,
            TelegramProvider,
            WebhookProvider,
        )

        provider_classes = {
            "discord": DiscordProvider,
            "email": EmailProvider,
            "slack": SlackProvider,
            "telegram": TelegramProvider,
            "webhook": WebhookProvider,
        }

        for name, provider_class in provider_classes.items():
            provider_config = self._leaving_soon_config.get(name, {})
            if provider_config:
                provider = provider_class(provider_config)
                if provider.enabled:
                    self.leaving_soon_providers.append(provider)
                    logger.debug(f"Initialized {name} leaving_soon notification provider")

    def is_enabled(self) -> bool:
        """Check if any notification providers are enabled."""
        return bool(self.providers)

    def should_notify(self, result: RunResult) -> bool:
        """
        Determine if a notification should be sent based on config and results.

        Args:
            result: The run result to evaluate.

        Returns:
            True if notification should be sent, False otherwise.
        """
        # Check if we should notify on dry runs
        if result.is_dry_run and not self._notification_config.get(
            "notify_on_dry_run", True
        ):
            logger.debug("Skipping notification: dry run notifications disabled")
            return False

        # Check minimum deletions threshold. Moves count as actions for this check
        # so a move-only run still notifies under the default of 0.
        min_deletions = self._notification_config.get("min_deletions_to_notify", 0)
        action_count = len(result.deleted_items) + len(result.moved_items)
        if action_count < min_deletions:
            logger.debug(
                f"Skipping notification: {action_count} deletions < {min_deletions} minimum"
            )
            return False

        # Check if there's any content to report
        include_preview = self._notification_config.get("include_preview", True)
        has_actions = bool(result.deleted_items or result.moved_items)
        has_preview = include_preview and bool(result.preview_items)
        has_skipped = bool(result.skipped_items)

        if not has_actions and not has_preview and not has_skipped:
            logger.debug("Skipping notification: no content to report")
            return False

        return True

    def send_run_summary(self, result: RunResult) -> bool:
        """
        Send run summary to all configured providers.

        Args:
            result: The run result containing deleted and preview items.

        Returns:
            True if at least one provider succeeded, False otherwise.
        """
        if not self.is_enabled():
            logger.debug("Notifications disabled or no providers configured")
            return False

        if self.should_notify(result):
            return self._send_to_providers(result)

        if result.failed_libraries:
            # Failed libraries are always reported, even when the summary is filtered out
            logger.debug("Run summary filtered out, sending failed libraries only")
            return self._send_to_providers(RunResult(
                is_dry_run=result.is_dry_run,
                start_time=result.start_time,
                end_time=result.end_time,
                failed_libraries=result.failed_libraries,
            ))

        return False

    def send_run_failure(self, error: str, is_dry_run: bool) -> bool:
        """
        Notify all configured providers that a run crashed.

        Failures are always sent, regardless of the dry run and minimum
        deletion filters, since a crashed run has nothing else to report.

        Returns:
            True if at least one provider succeeded, False otherwise.
        """
        if not self.is_enabled():
            return False

        now = datetime.now()
        result = RunResult(is_dry_run=is_dry_run, error=error, start_time=now, end_time=now)
        return self._send_to_providers(result)

    def _send_to_providers(self, result: RunResult) -> bool:
        """Send a result to every provider, returning True if any succeeded."""
        success_count = 0
        for provider in self.providers:
            try:
                if provider.send(result):
                    success_count += 1
                    logger.info(f"Sent notification via {provider.name}")
                else:
                    logger.warning(f"Failed to send notification via {provider.name}")
            except Exception as e:
                logger.error(f"Error sending notification via {provider.name}: {e}")

        return success_count > 0

    def test_connections(self) -> dict[str, bool]:
        """
        Test connections to all configured providers.

        Returns:
            Dictionary mapping provider names to connection status.
        """
        results = {}
        for provider in self.providers:
            try:
                results[provider.name] = provider.test_connection()
            except Exception as e:
                logger.error(f"Error testing {provider.name} connection: {e}")
                results[provider.name] = False
        return results

    def is_leaving_soon_enabled(self) -> bool:
        """Check if any leaving_soon notification providers are enabled."""
        return bool(self.leaving_soon_providers)

    def send_leaving_soon(
        self,
        items: list[DeletedItem],
        plex_url: Optional[str] = None,
        seerr_url: Optional[str] = None,
        deletion_date: Optional[datetime] = None,
        saved_items: Optional[list[DeletedItem]] = None,
        moving_to_archive: bool = False,
    ) -> bool:
        """
        Send leaving soon notifications to all configured leaving_soon providers.

        This is separate from the regular run summary notifications - it's designed
        for user-facing "watch before deletion" alerts.

        Args:
            items: List of items scheduled for deletion (preview items)
            plex_url: Optional base Plex URL for "Watch Now" links
            seerr_url: Optional Seerr/Overseerr URL for "Request Again" links
            deletion_date: Optional datetime when items will be deleted
            saved_items: Optional list of items saved from death row

        Returns:
            True if at least one provider succeeded, False otherwise.
        """
        if not self.is_leaving_soon_enabled():
            logger.debug("Leaving soon notifications disabled or no providers configured")
            return False

        if not items and not saved_items:
            logger.debug("No items to send in leaving soon notification")
            return False

        # Build context for templates
        context = {}
        if plex_url:
            context["plex_url"] = plex_url
        if seerr_url:
            # Provide both seerr_url and overseerr_url for template backward compatibility
            context["seerr_url"] = seerr_url
            context["overseerr_url"] = seerr_url
        if deletion_date:
            context["deletion_date"] = deletion_date
            context["deletion_date_str"] = deletion_date.strftime("%B %d, %Y").replace(" 0", " ")
        context["moving_to_archive"] = moving_to_archive

        # Get template and subject from config
        template_path = self._leaving_soon_config.get("template")
        default_subject = (
            "Leaving Soon - Content moving to archive"
            if moving_to_archive
            else "Leaving Soon - Content scheduled for removal"
        )
        subject = self._leaving_soon_config.get("subject", default_subject)

        success_count = 0
        for provider in self.leaving_soon_providers:
            try:
                # Email provider has special send_leaving_soon method
                if hasattr(provider, "send_leaving_soon"):
                    if provider.send_leaving_soon(
                        items,
                        template_path=template_path,
                        subject=subject,
                        context=context,
                        saved_items=saved_items,
                    ):
                        success_count += 1
                        logger.info(f"Sent leaving soon notification via {provider.name}")
                    else:
                        logger.warning(
                            f"Failed to send leaving soon notification via {provider.name}"
                        )
                else:
                    # For other providers, create a RunResult with preview items
                    # and attach deletion_date for providers that support it
                    result = RunResult(is_dry_run=False, is_leaving_soon=True)
                    result.moving_to_archive = moving_to_archive
                    result.deletion_date = deletion_date
                    result.deletion_date_str = context.get("deletion_date_str")
                    for item in items:
                        result.add_preview(item)
                    if saved_items:
                        result.saved_items = saved_items
                    if provider.send(result):
                        success_count += 1
                        logger.info(f"Sent leaving soon notification via {provider.name}")
                    else:
                        logger.warning(
                            f"Failed to send leaving soon notification via {provider.name}"
                        )
            except Exception as e:
                logger.error(f"Error sending leaving soon notification via {provider.name}: {e}")

        return success_count > 0
