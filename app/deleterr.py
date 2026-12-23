# encoding: utf-8

import argparse
import atexit
import importlib.metadata
import locale
import os
import sys
import time
from datetime import datetime, timedelta

from app.modules.radarr import DRadarr
from app.modules.sonarr import DSonarr
from app.modules.plex import PlexMediaServer

from app import logger
from app.config import hang_on_error, load_config
from app.constants import COLLECTION_GROUP_KEY, PLEX_RATING_KEY
from app.media_cleaner import (
    COLLECTIONS_UNAVAILABLE,
    ConfigurationError,
    MediaCleaner,
    PartialDeletionError,
    WatchDataError,
    archive_delete_library,
    collection_info,
    keeps_arr_entry,
    moves_to_archive,
    parse_leaving_soon_duration,
    take_batch,
    whole_groups_only,
)
from app.modules.imdb import ImdbError
from app.modules.mdblist import MdblistError
from app.modules.plex_watchlist import PlexWatchlistError
from app.modules.trakt import TraktError
from app.modules.notifications import NotificationManager, RunResult, DeletedItem, LibraryFailure, SkippedItem
from app.modules.tautulli import TautulliApiError
from app.state import (
    StateManager,
    leaving_soon_state_key,
    previous_leaving_soon_state_keys,
)
from app.utils import print_readable_freed_space

# Lock file for single instance detection
LOCK_FILE = "/config/.deleterr.lock"
_lock_file_handle = None

# A run tags items a few minutes after it starts, so the run one duration later
# starts a few minutes short of it. Capped at half the duration so short
# durations still wait.
DURATION_TOLERANCE = timedelta(hours=1)


def acquire_instance_lock():
    """
    Try to acquire an exclusive lock to ensure only one instance runs.

    Returns:
        bool: True if lock acquired, False if another instance is running.
    """
    global _lock_file_handle

    # Skip on Windows (primarily for local development)
    if sys.platform == "win32":
        return True

    try:
        import fcntl

        _lock_file_handle = open(LOCK_FILE, "w")
        fcntl.flock(_lock_file_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _lock_file_handle.write(str(os.getpid()))
        _lock_file_handle.flush()

        # Register cleanup on exit
        atexit.register(release_instance_lock)
        return True
    except (IOError, OSError):
        # Lock is held by another process
        return False
    except ImportError:
        # fcntl not available (non-Unix)
        return True


def release_instance_lock():
    """Release the instance lock."""
    global _lock_file_handle

    if _lock_file_handle:
        try:
            import fcntl
            fcntl.flock(_lock_file_handle.fileno(), fcntl.LOCK_UN)
            _lock_file_handle.close()
            os.remove(LOCK_FILE)
        except Exception:
            pass
        _lock_file_handle = None


class Deleterr:
    report = None  # a DryRunReport when a dry run report was asked for
    plan = None  # an ApplyPlan when --apply is running

    def __init__(self, config, report=None, plan=None):
        self.config = config
        self.report = report
        self.plan = plan

        # Initialize media server for leaving_soon feature
        ssl_verify = config.settings.get("ssl_verify", False)
        self.media_server = PlexMediaServer(
            config.settings.get("plex").get("url"),
            config.settings.get("plex").get("token"),
            ssl_verify=ssl_verify,
        )

        self.media_cleaner = MediaCleaner(config, media_server=self.media_server)
        self.media_cleaner.report = report
        self.media_cleaner.plan = plan
        self.state_manager = StateManager()
        self.notifications = NotificationManager(config)
        self.run_result = RunResult(
            is_dry_run=config.settings.get("dry_run", True),
            start_time=datetime.now(),
        )

        self.sonarr = {
            connection["name"]: DSonarr(connection["name"], connection["url"], connection["api_key"])
            for connection in config.settings.get("sonarr", [])
        }
        self.radarr = {
            connection["name"]: DRadarr(connection["name"], connection["url"], connection["api_key"])
            for connection in config.settings.get("radarr", [])
        }

        self.libraries_processed = 0
        self.libraries_failed = 0
        self.items_tagged = 0
        self.configuration_failures = 0
        self.notification_sent = False
        self.library_failures = []  # (library name, error message) for each failed library

        self.process_radarr()
        self.process_sonarr()

        # Record end time and log summary
        self.run_result.end_time = datetime.now()
        self._log_run_summary()

        # Send notification after all processing. A report run only reports.
        if self.report is None:
            self._send_notification()

    def _get_death_row_items(self, library, plex_library):
        """
        Get Plex items that were tagged for deletion on the previous run.

        Args:
            library: Library configuration dict
            plex_library: Plex library section

        Returns:
            List of Plex media items that should be deleted
        """
        leaving_soon_config = library.get("leaving_soon")
        if not leaving_soon_config:
            return []

        items_to_delete = []
        seen_keys = set()
        self._death_row_read_failed = False

        # Get items from collection (presence of config = enabled)
        collection_config = leaving_soon_config.get("collection")
        if collection_config is not None:
            collection_name = collection_config.get("name", "Leaving Soon")
            try:
                collection = self.media_server.get_collection(plex_library, collection_name)
            except Exception as e:
                collection = None
                self._death_row_read_failed = True
                logger.error(
                    f"Failed to look up collection '{collection_name}' in library '{library.get('name')}': {e}. "
                    "Items in this collection will NOT be deleted on this run."
                )
                if self.report is not None:
                    raise
            if collection:
                try:
                    for item in collection.items():
                        if item.ratingKey not in seen_keys:
                            items_to_delete.append(item)
                            seen_keys.add(item.ratingKey)
                except Exception as e:
                    self._death_row_read_failed = True
                    logger.error(
                        f"Failed to read items from collection '{collection_name}' in library '{library.get('name')}': {e}. "
                        "Items in this collection will NOT be deleted on this run."
                    )
                    if self.report is not None:
                        raise  # a report must not show an unreadable collection as an empty death row

        # Get items with label (presence of config = enabled)
        labels_config = leaving_soon_config.get("labels")
        if labels_config is not None:
            label_name = labels_config.get("name", "leaving-soon")
            # A failed label lookup must not look like an empty death row, or
            # cleanup would erase this rule's timers.
            try:
                labeled_items = self.media_server.get_items_with_label(
                    plex_library, label_name, raise_errors=True
                )
            except Exception as e:
                self._death_row_read_failed = True
                labeled_items = []
                logger.error(
                    f"Failed to read labeled items '{label_name}' in library '{library.get('name')}': {e}. "
                    "Labeled items will NOT be deleted on this run."
                )
                if self.report is not None:
                    raise
            for item in labeled_items:
                if item.ratingKey not in seen_keys:
                    items_to_delete.append(item)
                    seen_keys.add(item.ratingKey)

        return items_to_delete

    def _leaving_soon_libraries(self):
        """Configured libraries plus archive-delete stages that keep Leaving Soon."""
        libraries = list(self.config.settings.get("libraries", []))
        for library in list(libraries):
            archive = archive_delete_library(library)
            if archive is not None and archive.get("leaving_soon"):
                libraries.append(archive)
        return libraries

    def _respect_manual_removals(self, library) -> bool:
        """Whether this rule keeps titles a user removed from Leaving Soon."""
        leaving_soon = library.get("leaving_soon") or {}
        return bool(leaving_soon.get("respect_manual_removals"))

    def _load_manual_removals(self, library, state_key, persist=True) -> set[str]:
        """Remembered manual removals for this rule, adopting previous state keys."""
        getter = getattr(self.state_manager, "get_manual_removals", None)
        if not callable(getter):
            return set()
        previous = previous_leaving_soon_state_keys(
            library, self._leaving_soon_libraries()
        )
        adopt = getattr(self.state_manager, "adopt_manual_removals", None)
        if callable(adopt):
            remembered = adopt(state_key, previous_keys=previous, persist=persist)
            if isinstance(remembered, set):
                return {str(key) for key in remembered}
        remembered = getter(state_key)
        if isinstance(remembered, set):
            return {str(key) for key in remembered}
        return set()

    def _save_manual_removals(self, state_key, rating_keys, persist=True):
        saver = getattr(self.state_manager, "set_manual_removals", None)
        if callable(saver):
            saver(state_key, set(rating_keys), persist=persist)

    def _sibling_manual_removals(self, library, state_key) -> set[str]:
        """Rating keys a sibling rule is keeping after a manual Leaving Soon removal.

        Only siblings that currently enable the option are consulted. A sibling
        that gained an explicit id may still have its keep under the previous
        state key, so those previous keys are resolved the same way timers are.
        """
        getter = getattr(self.state_manager, "get_manual_removals", None)
        if not callable(getter):
            return set()
        libraries = self._leaving_soon_libraries()
        library_name = library.get("name", "Unknown")
        persist = self._leaving_soon_persist(self.config.settings.get("dry_run", True))
        owned = set()
        for peer in libraries:
            if peer is library:
                continue
            if peer.get("name") != library_name or not peer.get("leaving_soon"):
                continue
            if not self._respect_manual_removals(peer):
                continue
            peer_key = leaving_soon_state_key(peer, libraries)
            if peer_key == state_key:
                continue
            previous = previous_leaving_soon_state_keys(peer, libraries)
            adopt = getattr(self.state_manager, "adopt_manual_removals", None)
            if callable(adopt):
                remembered = adopt(peer_key, previous_keys=previous, persist=persist)
                if isinstance(remembered, set):
                    owned.update(str(key) for key in remembered)
                    continue
            remembered = getter(peer_key)
            if isinstance(remembered, set):
                owned.update(str(key) for key in remembered)
            for previous_key in previous:
                previous_keys = getter(previous_key)
                if isinstance(previous_keys, set):
                    owned.update(str(key) for key in previous_keys)
        return owned

    def _claim_library_name_removals(
        self, library, state_key, claimable_keys, persist=True
    ) -> set[str]:
        """Take library-name removal records this rule can still identify.

        Adding a second Leaving Soon rule changes the state key from the library
        name to a fingerprint. Those old records are claimed only when this rule
        still matches the title or still has its timer, and no sibling already
        owns that timer or removal.
        """
        library_name = library.get("name", "Unknown")
        if not library_name or state_key == library_name:
            return set()
        getter = getattr(self.state_manager, "get_manual_removals", None)
        if not callable(getter):
            return set()
        shared = getter(library_name)
        if not isinstance(shared, set) or not shared:
            return set()
        shared = {str(key) for key in shared}
        sibling_blocked = self._sibling_manual_removals(library, state_key)
        sibling_blocked |= {
            str(key) for key in self._sibling_owned_rating_keys(library, state_key)
        }
        claimable = {str(key) for key in claimable_keys}
        claimed = {
            key for key in shared
            if key in claimable and key not in sibling_blocked
        }
        if claimed:
            transfer = getattr(self.state_manager, "transfer_manual_removals", None)
            if callable(transfer):
                transfer(state_key, library_name, claimed, persist=persist)
            else:
                self._save_manual_removals(library_name, shared - claimed, persist=persist)
        return claimed

    def _sync_manual_removals(
        self,
        library,
        state_key,
        tagged_dates,
        death_row_items,
        persist=True,
        candidate_keys=None,
        extra_tagged_keys=None,
    ) -> set[str]:
        """Record titles that left Leaving Soon while this rule still had their timer.

        Plex only reports current collection and label membership. A rating key
        that is still in this rule's timers, but is no longer on death row, was
        removed after the previous run. Timer cleanup would otherwise forget
        that, so the removal is stored separately.

        When ``candidate_keys`` is given, remembered titles that are no longer
        deletion candidates are forgotten. Passing ``None`` records removals
        without expiring them, which is what a duration wait needs.
        """
        if not self._respect_manual_removals(library):
            return set()

        remembered = self._load_manual_removals(library, state_key, persist=persist)
        claimable = {str(key) for key in tagged_dates}
        if extra_tagged_keys:
            claimable |= {str(key) for key in extra_tagged_keys}
        if candidate_keys is not None:
            claimable |= {str(key) for key in candidate_keys}
        remembered |= self._claim_library_name_removals(
            library, state_key, claimable, persist=persist
        )
        death_row_keys = {str(item.ratingKey) for item in death_row_items}
        restored = remembered & death_row_keys
        if restored:
            remembered -= restored

        tagged_keys = {str(key) for key in tagged_dates}
        if extra_tagged_keys:
            tagged_keys |= {str(key) for key in extra_tagged_keys}
        detected = tagged_keys - death_row_keys
        remembered |= detected

        if candidate_keys is not None:
            candidate_keys = {str(key) for key in candidate_keys}
            remembered = {
                key for key in remembered
                if key in candidate_keys or key in death_row_keys
            }

        self._save_manual_removals(state_key, remembered, persist=persist)
        return remembered

    def _log_manual_removal_skips(self, plex_library, removed_keys):
        """Log remembered removals when the candidate scan was skipped."""
        fetch = getattr(plex_library, "fetchItem", None)
        if not removed_keys or not callable(fetch):
            return
        for key in sorted(removed_keys):
            try:
                item = fetch(int(key))
            except Exception:
                continue
            title = getattr(item, "title", None)
            if isinstance(title, str) and title:
                logger.info("Skipped %s - manually removed from leaving_soon", title)

    def _skip_manually_removed_candidates(self, candidates, candidate_by_plex_key, removed_keys):
        """Drop remembered removals from the candidate list and log each skip."""
        if not removed_keys:
            return candidates
        skipped_ids = set()
        for plex_key, media_item in list(candidate_by_plex_key.items()):
            if str(plex_key) not in removed_keys:
                continue
            logger.info(
                "Skipped %s - manually removed from leaving_soon",
                media_item.get("title", "Unknown"),
            )
            skipped_ids.add(media_item.get("id"))
            del candidate_by_plex_key[plex_key]
        if not skipped_ids:
            return candidates
        return [item for item in candidates if item.get("id") not in skipped_ids]

    def _leaving_soon_state_key(self, library):
        """State bucket key for this library rule's leaving-soon timers."""
        return leaving_soon_state_key(
            library, self._leaving_soon_libraries()
        )

    def _rule_days_left_enabled(self, library):
        labels = ((library.get("leaving_soon") or {}).get("labels") or {})
        if not isinstance(labels, dict):
            return False
        if not labels.get("name", "leaving-soon"):
            return False
        return bool(labels.get("days_left"))

    def _tagged_dates_for_days_left_labels(self, library, state_key, is_dry_run):
        """This rule's timers only. Sibling-owned items keep their own countdown labels."""
        persist = self._leaving_soon_persist(is_dry_run)
        return dict(
            self._resolve_leaving_soon_tagged_dates(library, state_key, persist=persist)
        )

    def _days_left_label_context(self, library, state_key, is_dry_run):
        """Own timers plus sibling rating keys that countdown updates must not touch."""
        tagged = self._tagged_dates_for_days_left_labels(library, state_key, is_dry_run)
        protected_keys = {
            str(key) for key in self._sibling_owned_rating_keys(library, state_key)
        }
        return {
            "tagged_dates": tagged,
            "protected_keys": protected_keys,
        }

    def _preview_days_left_labels(self, library, preview, tagged_dates, foreign_plex_items):
        labels_config = ((library.get("leaving_soon") or {}).get("labels") or {})
        if not labels_config.get("days_left"):
            return
        try:
            plex_library = self.media_server.get_library(library.get("name"))
        except Exception as e:
            logger.warning(
                "[DRY-RUN] Could not read Plex library '%s' to preview days-left labels: %s",
                library.get("name", "Unknown"),
                e,
            )
            return
        preview_fn = getattr(self.media_cleaner, "preview_days_left_labels", None)
        if callable(preview_fn):
            context = tagged_dates if isinstance(tagged_dates, dict) and "tagged_dates" in tagged_dates else None
            preview_fn(
                library,
                plex_library,
                preview or [],
                tagged_dates=(context or {}).get("tagged_dates", tagged_dates),
                preserve_plex_items=foreign_plex_items,
                protected_keys=(context or {}).get("protected_keys"),
            )

    def _sync_confirmed_days_left_labels(
        self,
        library,
        plex_library,
        death_row_plex_items,
        foreign_plex_items,
        death_row_read_failed,
    ):
        """Write countdown labels only after Plex confirms death-row membership."""
        if not self._rule_days_left_enabled(library):
            return
        if death_row_read_failed:
            logger.warning(
                "Skipping days-left label sync for '%s' because the death-row "
                "read failed; countdown labels stay unchanged until Plex can be read again",
                library.get("name", "Unknown"),
            )
            return
        state_key = self._leaving_soon_state_key(library)
        context = self._days_left_label_context(library, state_key, False)
        protected = set(context["protected_keys"])
        protected.update(
            str(getattr(item, "ratingKey", ""))
            for item in (foreign_plex_items or [])
            if getattr(item, "ratingKey", None) is not None
        )
        plex_items = [
            item for item in (death_row_plex_items or [])
            if str(getattr(item, "ratingKey", "")) not in protected
        ]
        refresh_fn = getattr(self.media_cleaner, "refresh_days_left_labels", None)
        if callable(refresh_fn):
            refresh_fn(
                library,
                plex_library,
                plex_items,
                tagged_dates=context["tagged_dates"],
                dry_run=False,
                protected_keys=protected,
            )

    def _refresh_waiting_days_left_labels(self, library, death_row_plex_items, foreign_plex_items):
        """Update countdown labels while a duration batch is waiting, without rewriting collections."""
        if not self._rule_days_left_enabled(library):
            return
        if getattr(self, "_death_row_read_failed", False):
            return
        if not getattr(self, "_leaving_soon_waiting_skip", False):
            return
        is_dry_run = self.config.settings.get("dry_run", True)
        if is_dry_run:
            begin = getattr(self.state_manager, "begin_memory_session", None)
            if callable(begin):
                begin()
        try:
            plex_library = self.media_server.get_library(library.get("name"))
        except Exception as e:
            logger.warning(
                "Could not read Plex library '%s' to refresh days-left labels: %s",
                library.get("name", "Unknown"),
                e,
            )
            return
        state_key = self._leaving_soon_state_key(library)
        context = self._days_left_label_context(library, state_key, is_dry_run)
        protected = context["protected_keys"]
        plex_items = [
            item for item in (death_row_plex_items or [])
            if str(getattr(item, "ratingKey", "")) not in protected
        ]
        refresh_fn = getattr(self.media_cleaner, "refresh_days_left_labels", None)
        if callable(refresh_fn):
            refresh_fn(
                library,
                plex_library,
                plex_items,
                tagged_dates=context["tagged_dates"],
                dry_run=is_dry_run,
                protected_keys=protected,
            )

    def _leaving_soon_persist(self, is_dry_run):
        """Whether state writes should land. Dry-run memory sessions persist in
        RAM so sibling rules see each other's adopted timers without writing disk."""
        if not is_dry_run:
            return True
        return isinstance(getattr(self.state_manager, "_memory", None), dict)

    def _resolve_leaving_soon_tagged_dates(self, library, state_key, persist=True):
        """Load this rule's timers, adopting from previous keys when identity changed."""
        previous = previous_leaving_soon_state_keys(
            library, self._leaving_soon_libraries()
        )
        resolve = getattr(self.state_manager, "resolve_tagged_dates", None)
        if callable(resolve):
            tagged = resolve(
                state_key, previous_keys=previous, persist=persist
            )
            # Real StateManager returns a dict. MagicMock auto-attrs used in unit
            # tests return another mock — fall back to get_tagged_dates there.
            if isinstance(tagged, dict):
                return tagged
        tagged = self.state_manager.get_tagged_dates(state_key)
        return tagged if isinstance(tagged, dict) else {}

    def _refresh_foreign_plex_items(self, library, plex_library, foreign_plex_items):
        """Keep sibling-owned titles that were tagged after the earlier snapshot."""
        state_key = self._leaving_soon_state_key(library)
        sibling_keys = self._sibling_owned_rating_keys(library, state_key)
        live_items = self._get_death_row_items(library, plex_library)
        if getattr(self, "_death_row_read_failed", False):
            return list(foreign_plex_items or [])

        live_by_key = {}
        for item in live_items or []:
            key = getattr(item, "ratingKey", None)
            if key is not None:
                live_by_key[key] = item

        refreshed = []
        seen = set()
        # A stale snapshot can still name an item the archive stage already
        # deleted. Keep a foreign item only while it is still on the live row.
        for item in foreign_plex_items or []:
            key = getattr(item, "ratingKey", None)
            if key is None or key in seen or key not in live_by_key:
                continue
            refreshed.append(live_by_key[key])
            seen.add(key)
        for item in live_items or []:
            key = getattr(item, "ratingKey", None)
            if key is None or key in seen or str(key) not in sibling_keys:
                continue
            refreshed.append(item)
            seen.add(key)
        return refreshed

    def _sibling_owned_rating_keys(self, library, state_key):
        """Rating keys already claimed in other rules' Leaving Soon state buckets.

        Sibling timers are resolved from previous keys first so ownership does
        not depend on which rule runs first after an identity change (for
        example a sibling that just gained an explicit ``id``).
        """
        libraries = self._leaving_soon_libraries()
        library_name = library.get("name", "Unknown")
        is_dry_run = self.config.settings.get("dry_run", True)
        persist = self._leaving_soon_persist(is_dry_run)
        owned = set()
        for peer in libraries:
            if peer is library:
                continue
            if peer.get("name") != library_name or not peer.get("leaving_soon"):
                continue
            peer_key = leaving_soon_state_key(peer, libraries)
            if peer_key == state_key:
                continue
            owned.update(
                self._resolve_leaving_soon_tagged_dates(
                    peer, peer_key, persist=persist
                ).keys()
            )
        return owned

    def _filter_by_duration(
        self,
        state_key,
        death_row_plex_items,
        duration_str,
        is_dry_run=False,
        log_name=None,
        tagged_dates=None,
    ):
        """
        Filter death row items by checking if their leaving_soon duration has elapsed.

        Items whose tagged_at + duration is more than DURATION_TOLERANCE after now
        are not yet eligible for deletion.

        Args:
            state_key: Per-rule state key for tagged-date lookup
            death_row_plex_items: List of Plex items in death row
            duration_str: Duration string like '7d' or '24h'
            is_dry_run: Log untracked items instead of recording them in state
            log_name: Label used in log messages (defaults to state_key)
            tagged_dates: Optional preloaded {rating_key: timestamp} map (dry-run
                adoption simulation). Falls back to loading ``state_key``.

        Returns:
            tuple: (eligible_items, skipped_count)
        """
        log_name = log_name or state_key
        try:
            duration = parse_leaving_soon_duration(duration_str)
        except ValueError:
            # Invalid duration string — don't block deletions
            return death_row_plex_items, 0

        tolerance = min(DURATION_TOLERANCE, duration / 2)
        if tagged_dates is None:
            tagged_dates = self.state_manager.get_tagged_dates(state_key)
        now = datetime.now()

        eligible = []
        skipped = 0

        for item in death_row_plex_items:
            key_str = str(item.ratingKey)
            tagged_at_str = tagged_dates.get(key_str)

            if tagged_at_str is None:
                # No record of when this was tagged — treat as newly tagged
                # (conservative: don't delete items with unknown tag date)
                if is_dry_run:
                    logger.info(
                        "[DRY-RUN] Item '%s' (key=%s) in leaving_soon has no tagged date in state, "
                        "would record %s and skip deletion until duration elapses",
                        getattr(item, "title", "Unknown"),
                        key_str,
                        now.isoformat(),
                    )
                    skipped += 1
                    continue
                logger.info(
                    "Item '%s' (key=%s) in leaving_soon has no tagged date in state — "
                    "recording now and skipping deletion until duration elapses",
                    getattr(item, "title", "Unknown"),
                    key_str,
                )
                self.state_manager.set_tagged_dates(
                    state_key,
                    {key_str: now.isoformat()},
                )
                tagged_dates[key_str] = now.isoformat()
                skipped += 1
                continue

            try:
                tagged_at = datetime.fromisoformat(tagged_at_str)
            except (ValueError, TypeError):
                logger.warning(
                    "Invalid tagged date '%s' for item '%s' — skipping deletion",
                    tagged_at_str,
                    getattr(item, "title", "Unknown"),
                )
                skipped += 1
                continue

            expires_at = tagged_at + duration
            if now >= expires_at - tolerance:
                eligible.append(item)
            else:
                remaining = expires_at - now
                days = remaining.days
                hours = remaining.seconds // 3600
                if days > 0:
                    time_remaining = f"{days}d {hours}h"
                else:
                    time_remaining = f"{hours}h"
                logger.info(
                    "Item '%s' in leaving_soon for library '%s' — %s remaining before deletion",
                    getattr(item, "title", "Unknown"),
                    log_name,
                    time_remaining,
                )
                skipped += 1

        if skipped > 0:
            logger.info(
                "%d items in leaving_soon for library '%s' waiting for duration to elapse (duration: %s)",
                skipped,
                log_name,
                duration_str,
            )

        return eligible, skipped

    def _lookup_radarr_movie(self, plex_item, radarr_instance):
        """
        Look up a Radarr movie from a Plex item.

        Args:
            plex_item: Plex media item
            radarr_instance: Radarr instance to search

        Returns:
            Radarr movie data dict, or None if not found
        """
        guids = self.media_server.get_guids(plex_item)

        # Try TMDB ID first (most reliable for movies)
        if guids.get("tmdb_id"):
            try:
                movies = radarr_instance.get_movie(guids["tmdb_id"])
                if movies:
                    return movies[0]
            except Exception as e:
                logger.debug(f"Radarr lookup by TMDB ID {guids.get('tmdb_id')} failed: {e}")

        # Try IMDB ID
        if guids.get("imdb_id"):
            try:
                movies = radarr_instance.get_movie(guids["imdb_id"])
                if movies:
                    return movies[0]
            except Exception as e:
                logger.debug(f"Radarr lookup by IMDB ID {guids.get('imdb_id')} failed: {e}")

        logger.warning(
            f"'{plex_item.title}' is in the leaving_soon collection but not found in Radarr "
            f"(TMDB: {guids.get('tmdb_id')}, IMDB: {guids.get('imdb_id')}). "
            "It may have been deleted manually or the IDs don't match."
        )
        return None

    def _lookup_sonarr_show(self, plex_item, sonarr_instance):
        """
        Look up a Sonarr show from a Plex item.

        Args:
            plex_item: Plex media item
            sonarr_instance: Sonarr instance to search

        Returns:
            Sonarr series data dict, or None if not found
        """
        guids = self.media_server.get_guids(plex_item)

        # Try TVDB ID first (most reliable for shows)
        if guids.get("tvdb_id"):
            try:
                series = sonarr_instance.get_series_by_tvdb(guids["tvdb_id"])
                # Sonarr returns a list when looking up by TVDB ID, but be
                # defensive in case a single dict is returned
                if isinstance(series, dict):
                    return series
                if series:
                    return series[0]
            except Exception as e:
                logger.debug(f"Sonarr lookup by TVDB ID {guids.get('tvdb_id')} failed: {e}")

        # Try IMDB ID
        if guids.get("imdb_id"):
            try:
                # Sonarr doesn't have direct IMDB lookup, search all series
                all_series = sonarr_instance.get_series()
                for series in all_series:
                    if series.get("imdbId") == guids["imdb_id"]:
                        return series
            except Exception as e:
                logger.debug(f"Sonarr lookup by IMDB ID {guids.get('imdb_id')} failed: {e}")

        logger.warning(
            f"'{plex_item.title}' is in the leaving_soon collection but not found in Sonarr "
            f"(TVDB: {guids.get('tvdb_id')}, IMDB: {guids.get('imdb_id')}). "
            "It may have been deleted manually or the IDs don't match."
        )
        return None

    def _process_death_row(self, library, media_instance, media_type, all_data=None):
        """
        Process items using the death row pattern (unified for movies and shows).

        The death row collection is NOT the source of truth for deletions.
        We delete items that BOTH:
        1. Currently match deletion rules (watched, past threshold, not excluded, etc.)
        2. Were previously tagged in the death row collection/labels

        This ensures items watched since being tagged won't be deleted.

        Args:
            library: Library configuration dict
            media_instance: Radarr or Sonarr instance
            media_type: 'movie' or 'show'
            all_data: All show data from Sonarr (only needed for shows)

        Returns:
            tuple: (saved_space, deleted_items, preview_candidates, saved_plex_items,
                    all_death_row_plex_items)
                preview_candidates is None when all death row items are waiting for
                duration to elapse, or when the Plex library or death-row read failed
                (signals caller to skip collection/state updates).
        """
        from app.media_cleaner import library_meets_disk_space_threshold, moves_to_archive

        recovered_space, recovered_items = 0, []
        if moves_to_archive(library) and not self.config.settings.get("dry_run", True):
            recovered_space, recovered_items = self.media_cleaner.recover_outstanding_archive_moves(
                library, media_instance, media_type, all_data
            )
            recovered_space, recovered_items = self.media_cleaner._plan_recovered(
                library, recovered_space, recovered_items
            )

        def with_recovered(space, deleted, preview, saved, prior, foreign):
            if not recovered_items:
                return space, deleted, preview, saved, prior, foreign
            recovered_ids = {item.get("id") for item in recovered_items}
            deleted = list(recovered_items) + [
                item for item in deleted if item.get("id") not in recovered_ids
            ]
            self.media_cleaner._forget_recovered_moves(
                library, media_type, media_instance, recovered_items
            )
            saved = self._saved_without_recovered_moves(
                saved, recovered_items, media_instance, media_type
            )
            return space + recovered_space, deleted, preview, saved, prior, foreign

        if not library_meets_disk_space_threshold(library, media_instance):
            self.media_cleaner._note_disk_threshold(library)
            library_name = library.get("name", "Unknown")
            leaving_soon_config = library.get("leaving_soon")
            if leaving_soon_config:
                logger.info(
                    "Disk space above threshold for library '%s' - "
                    "death row will be cleared (no deletions needed)",
                    library_name,
                )
            return with_recovered(0, [], [], [], [], [])

        library_name = library.get("name", "Unknown")

        # Warn if max_actions_per_run was explicitly set alongside leaving_soon
        if library.get("leaving_soon") and library.get("max_actions_per_run", 10) != 10:
            logger.warning(
                "Library '%s': max_actions_per_run is ignored when leaving_soon is configured. "
                "Use leaving_soon.batch_size to control how many items enter the collection per cycle.",
                library_name,
            )

        self._leaving_soon_waiting_skip = False
        logger.info(f"Processing library '{library_name}' with leaving_soon (death row pattern)")

        # Get Plex library
        try:
            plex_library = self.media_server.get_library(library_name)
        except Exception as e:
            logger.error(f"Failed to get Plex library '{library_name}': {e}")
            if self.report is not None:
                raise  # a report must not show an unreadable library as an empty scan
            # preview=None skips the collection rewrite. An empty preview would
            # clear a waiting batch if Plex recovers before the update.
            return with_recovered(0, [], None, [], [], [])

        # Get death row items (items tagged on previous run)
        all_death_row_plex_items = self._get_death_row_items(library, plex_library)
        if getattr(self, "_death_row_read_failed", False):
            # An unreadable collection/label lookup must not look like an empty
            # death row. Continuing would treat waiting items as cleared, tag a
            # replacement batch, and — if Plex recovers for the update — wipe
            # the original timers. preview=None skips the collection rewrite.
            logger.error(
                "Skipping leaving_soon processing for library '%s' because the "
                "death-row read failed; waiting items and timers are left unchanged",
                library_name,
            )
            return with_recovered(0, [], None, [], all_death_row_plex_items, [])

        leaving_soon_config = library.get("leaving_soon", {})
        duration_str = leaving_soon_config.get("duration") if leaving_soon_config else None
        is_dry_run = self.config.settings.get("dry_run", True)
        if is_dry_run:
            begin = getattr(self.state_manager, "begin_memory_session", None)
            if callable(begin):
                begin()
        state_key = self._leaving_soon_state_key(library)

        # Ownership comes from per-rule timers, not from Radarr/Sonarr instance membership.
        # Same-instance rules sharing a Plex library must not treat each other's tagged
        # items as their own. Also adopt timers from previous keys (v1 library name,
        # fingerprint after a sibling is removed, or before an explicit id was set).
        # Dry runs simulate adoption in memory so the preview matches a real run.
        persist_state = self._leaving_soon_persist(is_dry_run)
        tagged_dates = self._resolve_leaving_soon_tagged_dates(
            library, state_key, persist=persist_state
        )
        own_timer_keys = set(tagged_dates.keys())
        sibling_owned_keys = self._sibling_owned_rating_keys(library, state_key)

        # Claim unassigned v1 library-name timers that no sibling owns yet. For
        # multi-rule upgrades the claim is finalized after the candidate scan so
        # only items this rule still matches are adopted.
        libraries = self._leaving_soon_libraries()
        sibling_rules = [
            lib for lib in libraries
            if lib.get("name") == library_name and lib.get("leaving_soon")
        ]
        legacy_name = library_name
        legacy_claimable = {}
        if state_key != legacy_name:
            legacy_bucket = self.state_manager.get_tagged_dates(legacy_name)
            legacy_claimable = {
                key: ts
                for key, ts in legacy_bucket.items()
                if key not in sibling_owned_keys and key not in own_timer_keys
            }

        own_death_row = []
        foreign_from_collection = []
        unowned_death_row = []
        if len(sibling_rules) <= 1:
            # Sole rule for this Plex library: every death-row item is ours.
            # Foreign separation only applies when multiple leaving_soon rules share it.
            own_death_row = list(all_death_row_plex_items)
        else:
            for item in all_death_row_plex_items:
                key = str(item.ratingKey)
                if key in own_timer_keys:
                    own_death_row.append(item)
                elif key in sibling_owned_keys:
                    foreign_from_collection.append(item)
                else:
                    unowned_death_row.append(item)

        # Universe is still used for saved-item reporting / sole-rule fallbacks below.
        universe_ids = self._get_universe_ids(library, media_instance, media_type, all_data)
        universe_plex_keys = {
            item.ratingKey for item in all_death_row_plex_items
            if self._is_universe_member(item, universe_ids)
        }

        # Duration applies only to this rule's own timed items so sibling timers are
        # never recorded into or read from this rule's state bucket.
        duration_waiting_items = []
        if duration_str and own_death_row:
            death_row_plex_items, skipped_count = self._filter_by_duration(
                state_key, own_death_row, duration_str,
                is_dry_run=is_dry_run,
                log_name=library_name,
                tagged_dates=tagged_dates,
            )
            eligible_keys = {item.ratingKey for item in death_row_plex_items}
            duration_waiting_items = [
                item for item in own_death_row
                if item.ratingKey not in eligible_keys
            ]
        else:
            death_row_plex_items = list(own_death_row)

        # If every owned item is still waiting and nothing is unowned, skip the
        # expensive candidate scan. Unowned items need the scan to decide whether
        # this rule should claim them (or treat them as foreign).
        if (
            duration_str
            and not library.get("keep_collections_together")
            and own_death_row
            and not death_row_plex_items
            and not unowned_death_row
        ):
            logger.info(
                "All %d death row items in library '%s' are waiting for duration to elapse "
                "- skipping candidate scan",
                len(own_death_row),
                library_name,
            )
            # A waiting batch skips collection rewrite and timer cleanup, but a
            # title removed during the wait still has to be remembered now.
            # Otherwise the later cleanup would drop the only evidence.
            removed_keys = self._sync_manual_removals(
                library,
                state_key,
                tagged_dates,
                own_death_row,
                persist=persist_state,
            )
            self._log_manual_removal_skips(plex_library, removed_keys)
            self._leaving_soon_waiting_skip = True
            return with_recovered(0, [], None, [], all_death_row_plex_items, foreign_from_collection)

        death_row_keys = {item.ratingKey for item in death_row_plex_items}

        # Get ALL items that currently match deletion rules
        all_deletion_candidates = self._get_deletion_candidates(
            library, media_instance, plex_library, media_type, all_data
        )

        # Build a map of Plex ratingKey -> media item for all deletion candidates.
        # This is needed both to find items to delete AND to identify which death row
        # items belong to this library entry vs other entries sharing the same collection.
        candidate_by_plex_key = {}
        unresolved_lookup = False
        for media_item in all_deletion_candidates:
            rating_key = media_item.get(PLEX_RATING_KEY)
            if rating_key is not None:
                candidate_by_plex_key[rating_key] = media_item
                continue
            if media_type == "movie":
                plex_item = self.media_server.find_item(
                    plex_library,
                    tmdb_id=media_item.get("tmdbId"),
                    imdb_id=media_item.get("imdbId"),
                    title=media_item.get("title"),
                    year=media_item.get("year"),
                )
            else:
                plex_item = self.media_server.find_item(
                    plex_library,
                    tvdb_id=media_item.get("tvdbId"),
                    imdb_id=media_item.get("imdbId"),
                    title=media_item.get("title"),
                    year=media_item.get("year"),
                )
            if plex_item:
                candidate_by_plex_key[plex_item.ratingKey] = media_item
            else:
                # find_item returns None after a search failure as well as a miss.
                # That is not proof the title stopped matching the deletion rules.
                unresolved_lookup = True

        # Unowned death-row items that match this rule's candidates become ours
        # (including items without external IDs resolved by title/year). Claim any
        # leftover v1 library-name timers for those keys. Everything else unowned
        # stays foreign so the shared Plex collection is preserved for siblings.
        newly_claimed = []
        for item in unowned_death_row:
            key = str(item.ratingKey)
            if item.ratingKey in candidate_by_plex_key:
                newly_claimed.append(item)
            elif key in legacy_claimable and item.ratingKey in universe_plex_keys:
                # v1 leftover that this rule managed but is no longer a candidate
                # (watched, excluded, or no longer past threshold). Claim so it can
                # be reported as saved and leave the shared collection.
                newly_claimed.append(item)
            else:
                foreign_from_collection.append(item)

        if newly_claimed:
            claim_keys = {str(item.ratingKey) for item in newly_claimed}
            if legacy_claimable:
                to_claim = claim_keys & set(legacy_claimable.keys())
                if to_claim:
                    adopted = self.state_manager.adopt_legacy_entries(
                        state_key,
                        legacy_name,
                        own_rating_keys=to_claim,
                        persist=self._leaving_soon_persist(is_dry_run),
                    )
                    for key, ts in adopted.items():
                        tagged_dates.setdefault(key, ts)
            own_death_row.extend(newly_claimed)
            if duration_str:
                claimed_eligible, _ = self._filter_by_duration(
                    state_key, newly_claimed, duration_str,
                    is_dry_run=is_dry_run,
                    log_name=library_name,
                    tagged_dates=tagged_dates,
                )
                death_row_plex_items.extend(claimed_eligible)
                claimed_eligible_keys = {item.ratingKey for item in claimed_eligible}
                duration_waiting_items.extend(
                    item for item in newly_claimed
                    if item.ratingKey not in claimed_eligible_keys
                )
            else:
                death_row_plex_items.extend(newly_claimed)
            death_row_keys = {item.ratingKey for item in death_row_plex_items}

        # Manual removals are titles this rule had timed that are no longer on
        # death row. Do this after claims so a newly claimed title is not treated
        # as removed, and before deletion so a remembered title cannot be tagged
        # again while it still matches.
        # A failed Plex lookup must not expire a keep: the title may still match.
        # An incomplete collection scan also yields no candidates, which is not
        # proof that a kept title stopped matching. Either collection-dependent
        # option can empty the candidate list when that scan fails.
        collection_rules = bool(library.get("keep_collections_together")) or bool(
            library.get("apply_last_watch_threshold_to_collections")
        )
        incomplete_scan = (
            collection_rules
            and getattr(getattr(self, "media_cleaner", None), "_collection_membership", None)
            is COLLECTIONS_UNAVAILABLE
        )
        # A metadata reload failure drops the title from this scan. That is not
        # proof it stopped matching, so remembered keeps stay until a later run.
        incomplete_evaluation = (
            getattr(getattr(self, "media_cleaner", None), "_metadata_reload_failed", False)
            is True
        )
        legacy_removed_candidates = {
            key for key in legacy_claimable
            if key in {str(plex_key) for plex_key in candidate_by_plex_key}
        }
        removed_keys = self._sync_manual_removals(
            library,
            state_key,
            tagged_dates,
            own_death_row,
            persist=persist_state,
            candidate_keys=(
                None
                if (
                    unresolved_lookup
                    or incomplete_scan
                    or incomplete_evaluation
                    or self.plan is not None
                )
                else set(candidate_by_plex_key)
            ),
            extra_tagged_keys=legacy_removed_candidates,
        )
        # A removal detected from the old library-name timer bucket has to move
        # into this rule before cleanup, or the stale timer recreates the keep.
        legacy_removed = {
            key for key in legacy_removed_candidates
            if key in removed_keys
        }
        if legacy_removed:
            adopted = self.state_manager.adopt_legacy_entries(
                state_key,
                legacy_name,
                own_rating_keys=legacy_removed,
                persist=persist_state,
            )
            if isinstance(adopted, dict):
                for key, ts in adopted.items():
                    tagged_dates.setdefault(key, ts)

        # A lookup failure can hide the kept title. Keep consulting the old
        # library-name records so an unresolved title is not tagged again.
        if unresolved_lookup and self._respect_manual_removals(library):
            getter = getattr(self.state_manager, "get_manual_removals", None)
            library_name_key = library.get("name", "Unknown")
            if callable(getter) and state_key != library_name_key:
                shared = getter(library_name_key)
                if isinstance(shared, set):
                    removed_keys |= {str(key) for key in shared}

        sibling_removed = self._sibling_manual_removals(library, state_key)
        kept_groups = set()
        if library.get("keep_collections_together"):
            protected_keys = set(removed_keys) | sibling_removed
            if protected_keys:
                for plex_key, media_item in candidate_by_plex_key.items():
                    if str(plex_key) in protected_keys and media_item.get(COLLECTION_GROUP_KEY):
                        kept_groups.add(media_item.get(COLLECTION_GROUP_KEY))
            # A failed lookup can hide the kept movie. Hold any group that still
            # has an unresolved candidate while a keep is outstanding.
            if unresolved_lookup and protected_keys:
                resolved_ids = {id(media) for media in candidate_by_plex_key.values()}
                for media_item in all_deletion_candidates:
                    if id(media_item) not in resolved_ids and media_item.get(COLLECTION_GROUP_KEY):
                        kept_groups.add(media_item.get(COLLECTION_GROUP_KEY))

        all_deletion_candidates = self._skip_manually_removed_candidates(
            all_deletion_candidates, candidate_by_plex_key, removed_keys
        )

        # A kept collection member blocks deletion and re-tagging of the rest.
        blocked_group_members = []
        if kept_groups:
            for plex_key, media_item in list(candidate_by_plex_key.items()):
                if media_item.get(COLLECTION_GROUP_KEY) in kept_groups:
                    blocked_group_members.append((plex_key, media_item))
                    del candidate_by_plex_key[plex_key]

        sibling_removed_ids = set()
        if sibling_removed:
            for plex_key in list(candidate_by_plex_key):
                if str(plex_key) in sibling_removed:
                    sibling_removed_ids.add(candidate_by_plex_key[plex_key].get("id"))
                    del candidate_by_plex_key[plex_key]

        # Until every candidate resolves, do not re-tag a title whose keep could
        # not be matched to a Plex item. A sibling keep needs the same hold:
        # the unresolved title is still in the preview until the lookup succeeds.
        if unresolved_lookup and (removed_keys or sibling_removed):
            resolved_ids = {media.get("id") for media in candidate_by_plex_key.values()}
            resolved_ids.update(media.get("id") for _key, media in blocked_group_members)
            all_deletion_candidates = [
                media for media in all_deletion_candidates
                if media.get("id") in resolved_ids
            ]

        # Items to delete = intersection of death row AND current candidates
        items_to_delete = []
        held_media = []
        if death_row_keys:
            for plex_key in death_row_keys:
                if plex_key in candidate_by_plex_key:
                    items_to_delete.append(candidate_by_plex_key[plex_key])
            # A collection goes together or not at all (keep_collections_together)
            selected = items_to_delete
            items_to_delete = whole_groups_only(selected, all_deletion_candidates)
            kept_ids = {id(m) for m in items_to_delete}
            held_media = [m for m in selected if id(m) not in kept_ids]

        if self.plan is not None:
            delete_ids = {item.get("id") for item in items_to_delete}
            candidate_ids = {item.get("id") for item in all_deletion_candidates}
            action = "move" if moves_to_archive(library) else "delete"
            for planned in self.plan.planned_items(library, action):
                arr_id = planned.get("arr_id")
                if arr_id in delete_ids:
                    continue
                if arr_id in candidate_ids:
                    media = next(item for item in all_deletion_candidates if item.get("id") == arr_id)
                    self.plan.note_skip(library, media, "no longer on leaving soon")

        saved_space = 0
        deleted_items = []
        saved_plex_items = []

        own_rating_keys = {item.ratingKey for item in own_death_row}
        # Sole-rule configs without sibling timers still treat universe/candidate
        # membership as owned so saved-item detection keeps working.
        if len(sibling_rules) <= 1:
            own_plex_keys = set(candidate_by_plex_key.keys()) | universe_plex_keys | own_rating_keys
        else:
            own_plex_keys = own_rating_keys | {
                key for key in candidate_by_plex_key if str(key) in tagged_dates
            }

        # Log death row status and identify saved items.
        # An item is "saved" only if it is OWN (this rule's timer), and is NOT being
        # deleted - i.e. it was eligible when tagged but is now protected (watched,
        # excluded, no longer past threshold). FOREIGN items belonging to a sibling
        # entry must NOT be reported as saved.
        if death_row_plex_items:
            delete_keys = {k for k in candidate_by_plex_key if candidate_by_plex_key[k] in items_to_delete}
            held_ids = {id(m) for m in held_media}
            held_keys = {k for k, m in candidate_by_plex_key.items() if id(m) in held_ids}
            for plex_item in death_row_plex_items:
                key = str(plex_item.ratingKey)
                if (
                    key in tagged_dates
                    and plex_item.ratingKey not in delete_keys
                    and plex_item.ratingKey not in held_keys
                    and plex_item.ratingKey in own_plex_keys
                ):
                    saved_plex_items.append(plex_item)

            unmatched_count = len(death_row_plex_items) - len(items_to_delete) - len(held_media)
            logger.info(
                f"Found {len(death_row_plex_items)} items in leaving_soon, "
                f"{len(items_to_delete)} still match deletion criteria"
                + (f" ({unmatched_count} protected by thresholds, exclusions, or watch activity since tagging)" if unmatched_count > 0 else "")
            )
        else:
            logger.info("No items in leaving_soon (first run or empty death row)")

        # Delete items that are in death row AND still match deletion rules
        keep_entry = keeps_arr_entry(library)
        moving = moves_to_archive(library)
        failed_groups = set()
        retry_items = []  # not deleted this run and retried next run (keep_collections_together)
        for media_item in items_to_delete:
            group = media_item.get(COLLECTION_GROUP_KEY)
            if group in failed_groups:
                logger.warning(
                    f"Skipping '{media_item['title']}': another movie of collection '{group}' "
                    "could not be deleted. The rest of the collection will be retried on the next run."
                )
                retry_items.append(media_item)
                continue
            if media_type == "movie":
                disk_size = media_item.get("sizeOnDisk", 0)
                extra_info = collection_info(media_item)
            else:
                disk_size = media_item.get("statistics", {}).get("sizeOnDisk", 0)
                total_episodes = media_item.get("statistics", {}).get("episodeFileCount", 0)
                extra_info = f"{total_episodes} episodes"

            # Log the deletion
            logger.log_deletion(
                title=media_item["title"],
                size_bytes=disk_size,
                media_type=media_type,
                is_dry_run=is_dry_run,
                extra_info=extra_info,
                unmonitor=keep_entry,
                move=moving,
            )

            if not is_dry_run:
                try:
                    if moving:
                        if media_type == "movie":
                            moved_ok = self.media_cleaner.delete_movie_if_allowed(
                                library, media_instance, media_item
                            )
                        else:
                            moved_ok = self.media_cleaner.delete_show_if_allowed(
                                library, media_instance, media_item
                            )
                        if not moved_ok:
                            self._note_plan_action_failure(
                                library, media_item, "the delete or move did not finish"
                            )
                            if group:
                                failed_groups.add(group)
                            retry_items.append(media_item)
                            continue
                    elif media_type == "movie":
                        if keep_entry:
                            self.media_cleaner.unmonitor_and_delete_movie_file(media_instance, media_item)
                        else:
                            media_instance.del_movie(
                                media_item["id"],
                                delete_files=True,
                                add_exclusion=library.get("add_list_exclusion_on_delete", False),
                            )
                        self.media_cleaner._update_seerr_status(library, media_item, "movie")
                    else:
                        if not self.media_cleaner.delete_series(
                            media_instance,
                            media_item,
                            keep_entry=keep_entry,
                            add_exclusion=library.get("add_list_exclusion_on_delete", False),
                        ):
                            # Skipped (for example an episode file is in use).
                            # Stay on death row and retry next run, same as a
                            # raised error. A grouped title holds the rest back.
                            self._note_plan_action_failure(
                                library, media_item, "the delete or move did not finish"
                            )
                            if group:
                                failed_groups.add(group)
                            retry_items.append(media_item)
                            continue
                        self.media_cleaner._update_seerr_status(library, media_item, "tv")
                except Exception as e:
                    action = "move" if moving else "delete"
                    logger.error(
                        f"Failed to {action} '{media_item['title']}' from "
                        f"{'Radarr' if media_type == 'movie' else 'Sonarr'}: {e}. "
                        "Will retry on next run."
                    )
                    if group:
                        failed_groups.add(group)
                    self._note_plan_action_failure(
                        library, media_item, "the delete or move did not finish"
                    )
                    retry_items.append(media_item)
                    continue

            saved_space += disk_size
            deleted_items.append(media_item)

        if moving and deleted_items and not is_dry_run:
            if self.media_cleaner.scan_plex_library(library):
                self.media_cleaner._forget_recorded_archive_moves(
                    library, media_type, media_instance, deleted_items
                )

        # Clean up state for deleted items
        if deleted_items and not is_dry_run:
            # Find the plex rating keys for deleted items so we can remove from state
            deleted_rating_keys = []
            for plex_item in death_row_plex_items:
                # Check if this plex item's corresponding media item was deleted
                if plex_item.ratingKey in candidate_by_plex_key:
                    media_item = candidate_by_plex_key[plex_item.ratingKey]
                    if media_item in deleted_items:
                        deleted_rating_keys.append(plex_item.ratingKey)
            self.state_manager.remove_items(state_key, deleted_rating_keys)

        # Build the list of items that should be in the leaving_soon collection:
        # 1. Items still waiting for duration to elapse (must stay in collection)
        # 2. New preview candidates (limited by batch_size or preview_next)
        batch_size = leaving_soon_config.get("batch_size") if leaving_soon_config else None
        if batch_size is not None:
            preview_next = batch_size
        else:
            preview_next = library.get("preview_next")
            if preview_next is None:
                preview_next = library.get("max_actions_per_run", 10)

        deleted_ids = {m.get("id") for m in deleted_items}

        # Ownership is based on this rule's state timers (plus items newly claimed
        # from unassigned legacy buckets). Own items that are not current deletion
        # candidates have been "saved" since tagging and leave the collection.
        # Sibling-owned (foreign) items stay in the shared Plex collection.
        # (own_plex_keys is computed above, right after items_to_delete.)

        # Get media items for duration-waiting Plex items that are still deletion candidates
        # (they need to stay in the collection until their duration elapses).
        waiting_media_items = []
        if duration_waiting_items:
            waiting_media_items = [
                candidate_by_plex_key[item.ratingKey]
                for item in duration_waiting_items
                if item.ratingKey in candidate_by_plex_key
            ]

        # Sibling timers own the Plex title even when this rule reads a different
        # collection or label. Group expansion must not pull those titles in.
        sibling_media_ids = {
            media.get("id")
            for plex_key, media in candidate_by_plex_key.items()
            if str(plex_key) in sibling_owned_keys
        }

        # A failed or skipped delete stays tagged with its original date.
        # With a duration the next batch is held, so the title has to be written
        # back here or the collection update drops it until a later run.
        # keep_collections_together needs the same list so the rest of the
        # collection stays tagged.
        if duration_str or library.get("keep_collections_together"):
            waiting_media_items = waiting_media_items + retry_items

        # A collection that is only partly eligible or tagged is held as a whole: its
        # eligible members stay on death row and its untagged members join them.
        if library.get("keep_collections_together"):
            held_groups = {m.get(COLLECTION_GROUP_KEY) for m in waiting_media_items + held_media}
            held_groups.discard(None)
            # A group with a sibling-owned member cannot be completed by this rule.
            # Leave the rest of that group untagged rather than re-tagging the sibling.
            conflicting_groups = {
                media.get(COLLECTION_GROUP_KEY)
                for media in all_deletion_candidates
                if media.get("id") in sibling_media_ids and media.get(COLLECTION_GROUP_KEY)
            }
            if conflicting_groups:
                logger.debug(
                    "Deferring %d collection group(s) in library '%s' that include a sibling-owned title",
                    len(conflicting_groups),
                    library_name,
                )
            held_groups -= conflicting_groups
            listed = {id(m) for m in waiting_media_items}
            waiting_media_items = waiting_media_items + [
                m for m in all_deletion_candidates
                if m.get(COLLECTION_GROUP_KEY) in held_groups and id(m) not in listed
                and m.get("id") not in deleted_ids
                and m.get("id") not in sibling_media_ids
                and m.get(COLLECTION_GROUP_KEY) not in kept_groups
            ]

        # Sibling-tagged items still share the Plex collection/labels and must be preserved
        # there even though each rule keeps its own state bucket.
        foreign_plex_items = list(foreign_from_collection)

        if foreign_plex_items:
            logger.debug(
                "Preserving %d items in collection from other library entries sharing '%s'",
                len(foreign_plex_items),
                library_name,
            )

        # When duration is configured and this entry has items on death row (waiting or just
        # deleted), don't add new candidates. This ensures the current batch is fully processed
        # before a new batch enters. Only check own items - foreign items don't block new batches.
        own_in_death_row = bool(death_row_plex_items or duration_waiting_items)
        on_death_row_ids = {m.get("id") for m in items_to_delete + waiting_media_items}
        held_by_duration = 0
        if duration_str and own_in_death_row:
            # Own items on death row - hold the batch, no new additions
            new_candidates = []
            held_by_duration = sum(1 for m in all_deletion_candidates if m.get("id") not in on_death_row_ids)
            if waiting_media_items:
                logger.debug(
                    "Death row active for library '%s' - holding %d items, "
                    "new candidates deferred until current batch is cleared",
                    library_name,
                    len(waiting_media_items),
                )
        else:
            # No duration, empty own death row, or only foreign items - add new candidates.
            # Never re-tag sibling-owned (foreign) items: that would write a second timer
            # and let this rule treat them as saved/deleted while the sibling still needs them.
            foreign_media_ids = {
                candidate_by_plex_key[item.ratingKey].get("id")
                for item in foreign_from_collection
                if item.ratingKey in candidate_by_plex_key
            }
            # Sibling timers own the Plex title even when this rule reads a
            # different collection or label and therefore never sees it on
            # this rule's death row.
            foreign_media_ids.update(sibling_media_ids)
            waiting_ids = {m.get("id") for m in waiting_media_items}
            blocked_ids = {media.get("id") for _key, media in blocked_group_members}
            blocked_ids.update(sibling_removed_ids)
            new_candidates = [
                m for m in all_deletion_candidates
                if m.get("id") not in deleted_ids
                and m.get("id") not in waiting_ids
                and m.get("id") not in foreign_media_ids
                and m.get("id") not in blocked_ids
                and m.get(COLLECTION_GROUP_KEY) not in kept_groups
            ]
            if library.get("keep_collections_together"):
                # Retained members count against the batch. An oversized new collection
                # is only allowed when nothing retained already fills the cycle.
                new_candidates = take_batch(
                    new_candidates,
                    None if preview_next is None else max(preview_next - len(waiting_media_items), 0),
                    allow_oversized=not waiting_media_items,
                )
            else:
                new_candidates = new_candidates[:preview_next]
        preview_candidates = waiting_media_items + new_candidates

        logger.info(
            "%sLibrary '%s' leaving_soon summary: %d scanned, %d matched, %d already on death row, "
            "%d saved, %d held by duration, %d tagged",
            "[DRY-RUN] " if is_dry_run else "",
            library_name,
            universe_ids["scanned"],
            len(all_deletion_candidates),
            len(on_death_row_ids),
            len(saved_plex_items),
            held_by_duration,
            len(new_candidates),
        )

        return with_recovered(
            saved_space, deleted_items, preview_candidates, saved_plex_items,
            all_death_row_plex_items, foreign_plex_items,
        )

    def _saved_without_recovered_moves(self, saved, recovered_items, media_instance, media_type):
        """Drop recovered moves from saved-item notifications.

        Recovery takes the title out of the candidate list, so an expired Leaving
        Soon timer would otherwise look like the title was saved from deletion.
        """
        if not saved or not recovered_items:
            return list(saved or [])
        recovered_ids = {item.get("id") for item in recovered_items}
        kept = []
        for plex_item in saved:
            if media_type == "movie":
                media = self._lookup_radarr_movie(plex_item, media_instance)
            else:
                media = self._lookup_sonarr_series(plex_item, media_instance)
            if isinstance(media, dict) and media.get("id") in recovered_ids:
                logger.info(
                    "'%s' finished moving to the archive and is not saved from deletion",
                    getattr(plex_item, "title", "Unknown"),
                )
                continue
            kept.append(plex_item)
        return kept

    def _get_deletion_candidates(self, library, media_instance, plex_library, media_type, all_data=None, limit=None):
        """
        Get items that currently match deletion rules (unified for movies and shows).

        This is used by the death row pattern to determine which items
        should actually be deleted (intersection of death row AND current candidates).

        Args:
            library: Library configuration dict
            media_instance: Radarr or Sonarr instance
            plex_library: Plex library section
            media_type: 'movie' or 'show'
            all_data: All show data from Sonarr (only needed for shows, optional)
            limit: Maximum number of candidates to return (None = no limit)

        Returns:
            List of media dicts that match deletion criteria
        """
        if limit == 0:
            return []

        if media_type == "movie":
            trakt_items = self.media_cleaner.get_trakt_items("movie", library)
            mdblist_items = self.media_cleaner.get_mdblist_items("movie", library)
            imdb_items = self.media_cleaner.get_imdb_items("movie", library)
            plex_watchlist_items = self.media_cleaner.get_plex_watchlist_items("movie", library)
            activity = self.media_cleaner.get_movie_activity(library, plex_library)
            self.media_cleaner.guard_empty_watch_activity(library, activity, plex_library.totalSize)
            media_data = media_instance.get_movies()
            instance_kwargs = {"radarr_instance": media_instance}
        else:
            media_data = self.media_cleaner.filter_shows(library, all_data) if all_data else []
            trakt_items = self.media_cleaner.get_trakt_items("show", library)
            mdblist_items = self.media_cleaner.get_mdblist_items("show", library)
            imdb_items = self.media_cleaner.get_imdb_items("show", library)
            plex_watchlist_items = self.media_cleaner.get_plex_watchlist_items("show", library)
            activity = self.media_cleaner.get_show_activity(library, plex_library)
            self.media_cleaner.guard_empty_watch_activity(library, activity, plex_library.totalSize)
            instance_kwargs = {"sonarr_instance": media_instance}

        candidates = []
        for media_item in self.media_cleaner.process_library_rules(
            library, plex_library, media_data, activity, trakt_items,
            mdblist_items=mdblist_items, imdb_items=imdb_items,
            plex_watchlist_items=plex_watchlist_items, **instance_kwargs
        ):
            candidates.append(media_item)
            if limit is not None and len(candidates) >= limit:
                break

        return candidates

    def _get_universe_ids(self, library, media_instance, media_type, all_data=None):
        """
        Build the set of media identifiers belonging to a library entry's universe.

        The "universe" is every item the entry manages BEFORE deletion rules are applied
        (all movies in the Radarr instance, or the shows matching this entry's filters).
        It is used to tell items this entry tagged (own) apart from items tagged by another
        library entry sharing the same Plex library/collection name (foreign).

        Returns:
            dict with 'tmdb', 'tvdb', 'imdb' id sets and 'scanned', the number of items in the
            universe. Empty sets on failure - a conservative fallback that treats unknown items
            as foreign and preserves them, rather than risking removal of a sibling entry's items.
        """
        ids = {"tmdb": set(), "tvdb": set(), "imdb": set(), "scanned": 0}
        try:
            if media_type == "movie":
                media_data = media_instance.get_movies()
            else:
                media_data = (
                    self.media_cleaner.filter_shows(library, all_data) if all_data else []
                )
            for item in media_data:
                if item.get("tmdbId"):
                    ids["tmdb"].add(item["tmdbId"])
                if item.get("tvdbId"):
                    ids["tvdb"].add(item["tvdbId"])
                if item.get("imdbId"):
                    ids["imdb"].add(item["imdbId"])
            ids["scanned"] = len(media_data)
        except Exception as e:
            logger.debug(
                "Could not build media universe for library '%s': %s. "
                "Death row items will be conservatively treated as foreign.",
                library.get("name", "Unknown"),
                e,
            )

        return ids

    def _is_universe_member(self, plex_item, universe_ids):
        """
        Check whether a Plex item maps to a media item in the entry's universe.

        Returns True only when one of the item's GUIDs matches a known universe id.
        """
        guids = self.media_server.get_guids(plex_item)
        return bool(
            (guids.get("tmdb_id") and guids["tmdb_id"] in universe_ids["tmdb"])
            or (guids.get("tvdb_id") and guids["tvdb_id"] in universe_ids["tvdb"])
            or (guids.get("imdb_id") and guids["imdb_id"] in universe_ids["imdb"])
        )

    def _handle_library_failure(self, library_name, error):
        """Log a per-library failure and count it, without aborting the run.

        TraktError/MdblistError/ImdbError/PlexWatchlistError mean exclusions could
        not be verified, and WatchDataError/TautulliApiError mean watch history is
        empty or invalid, so the library is skipped entirely (fail safe).
        ConfigurationError keeps its own message.
        """
        # Use the same redacted error in logs, notifications and the status file.
        message = logger.redact_secrets(str(error), logger.configured_secrets(self.config.settings))
        if isinstance(error, (WatchDataError, TautulliApiError)):
            # Watch data is missing or unusable; nothing in this library was
            # touched (activity is fetched before any deletion decision).
            logger.error(f"Skipping library '{library_name}': {message}")
        elif isinstance(error, (TraktError, MdblistError, ImdbError, PlexWatchlistError)):
            logger.error(
                f"Skipping library '{library_name}': {message}. "
                "Exclusions could not be verified, so no items were "
                "deleted from this library this run."
            )
        else:
            logger.error(message)
        self.libraries_failed += 1
        if self.report is not None:
            self.report.discard(library_name)
        if isinstance(error, ConfigurationError):
            self.configuration_failures = getattr(self, "configuration_failures", 0) + 1
        self.library_failures.append((library_name, message))

    def _items_size(self, items, media_type):
        if media_type == "movie":
            return sum(item.get("sizeOnDisk", 0) for item in items)
        return sum(item.get("statistics", {}).get("sizeOnDisk", 0) for item in items)

    def _split_moved_and_deleted(self, library, deleted):
        if moves_to_archive(library):
            return list(self.media_cleaner.last_moved), list(self.media_cleaner.last_archive_deleted)
        return [], list(deleted)

    def _after_death_row_archive(self, library, media_instance, media_type, space, deleted, all_data=None):
        """Death row moves first. Archive deletes, when configured, run after that."""
        moved = list(deleted) if moves_to_archive(library) else []
        remaining = [] if moves_to_archive(library) else list(deleted)
        archive = archive_delete_library(library)
        self.media_cleaner.last_moved = moved
        self.media_cleaner.last_archive_deleted = []
        if archive is None:
            return moved, remaining, space, None, None
        archive_refresh = None
        archive_preview = []
        if archive.get("leaving_soon"):
            archive_space, archive_deleted, archive_preview, saved, prior_death_row, foreign = (
                self._process_death_row(archive, media_instance, media_type, all_data)
            )
            if archive_preview is not None:
                archive_refresh = (
                    archive, archive_preview, media_type, saved, prior_death_row, foreign
                )
            elif self.plan is None:
                # Waiting archive batches skip the collection rewrite, but countdown
                # labels still have to move each run.
                self._refresh_waiting_days_left_labels(
                    archive, prior_death_row, foreign
                )
        elif media_type == "movie":
            archive_space, archive_deleted, archive_preview = self.media_cleaner.process_library_movies(
                archive, media_instance
            )
        else:
            archive_space, archive_deleted, archive_preview = self.media_cleaner.process_library(
                archive, media_instance, all_data if all_data is not None else media_instance.get_series()
            )
        self.media_cleaner.last_archive_deleted = list(archive_deleted)
        return moved, list(archive_deleted), space + archive_space, archive_refresh, archive_preview

    def _fail_apply_if_archive_unread(self, library, library_name, archive_preview):
        """Apply must not finish when the archive Leaving Soon list could not be read."""
        if self.plan is None:
            return
        archive = archive_delete_library(library)
        if archive is None or not archive.get("leaving_soon"):
            return
        unread = getattr(self, "_death_row_read_failed", False) or (
            archive_preview is None
            and not getattr(self, "_leaving_soon_waiting_skip", False)
        )
        if unread:
            raise RuntimeError(
                f"Archive Leaving Soon for library '{library_name}' could not be read, "
                "so the plan was not applied"
            )

    def _note_plan_action_failure(self, library, media_item, reason):
        """Record a planned delete or move that did not finish, so apply keeps the plan."""
        if self.plan is None or not hasattr(self.plan, "note_failure"):
            return
        self.plan.note_failure(library, media_item, reason)

    def _fail_apply_if_death_row_unread(self, library_name, preview, deleted):
        """Apply must not treat an unreadable Leaving Soon list as a finished plan."""
        if self.plan is None:
            return
        unread = getattr(self, "_death_row_read_failed", False) or (
            preview is None
            and not getattr(self, "_leaving_soon_waiting_skip", False)
        )
        if unread:
            raise RuntimeError(
                f"Leaving Soon for library '{library_name}' could not be read, so the plan was not applied"
            )

    def _refresh_archive_leaving_soon(self, archive_refresh):
        """Rewrite the archive Leaving Soon collection after completed actions are recorded."""
        if not archive_refresh:
            return
        archive, preview, media_type, saved, prior_death_row, foreign = archive_refresh
        self._process_library_leaving_soon(
            archive, preview, media_type, saved_plex_items=saved,
            death_row_plex_items=prior_death_row,
            foreign_plex_items=foreign,
        )

    def _record_partial_library_result(self, library, error, library_name, instance_name, media_type):
        """Keep completed moves and deletions when a library fails mid-run."""
        factory = DeletedItem.from_radarr if media_type == "movie" else DeletedItem.from_sonarr
        saved_space = 0
        moved_space = 0
        if isinstance(error, PartialDeletionError):
            if error.moved:
                moved_space += error.saved_space
                for item in error.deleted_items:
                    self.run_result.add_moved(factory(item, library_name, instance_name))
            else:
                saved_space += error.saved_space
                for item in error.deleted_items:
                    self.run_result.add_deleted(factory(item, library_name, instance_name))
            error = error.error
        if moves_to_archive(library):
            moved = list(getattr(self.media_cleaner, "last_moved", []) or [])
            already = {
                (item.instance_name, item.media_type, item.title, item.year, item.library_name)
                for item in self.run_result.moved_items
            }
            fresh = [
                item for item in moved
                if (instance_name, media_type, item.get("title"), item.get("year"), library_name) not in already
            ]
            moved_space += self._items_size(fresh, media_type)
            for item in fresh:
                self.run_result.add_moved(factory(item, library_name, instance_name))
        if moves_to_archive(library):
            deleted = list(getattr(self.media_cleaner, "last_archive_deleted", []) or [])
            already_deleted = {
                (item.instance_name, item.media_type, item.title, item.year, item.library_name)
                for item in self.run_result.deleted_items
            }
            fresh_deleted = [
                item for item in deleted
                if (instance_name, media_type, item.get("title"), item.get("year"), library_name) not in already_deleted
            ]
            saved_space += self._items_size(fresh_deleted, media_type)
            for item in fresh_deleted:
                self.run_result.add_deleted(factory(item, library_name, instance_name))
        return error, saved_space, moved_space

    def _record_library_actions(self, moved, deleted, library_name, instance_name, media_type):
        factory = DeletedItem.from_radarr if media_type == "movie" else DeletedItem.from_sonarr
        for item in moved:
            self.run_result.add_moved(factory(item, library_name, instance_name))
        for item in deleted:
            self.run_result.add_deleted(factory(item, library_name, instance_name))

    def _report_library_actions(self, library, media_type, instance, moved, deleted, preview):
        self.report.add_library(library, media_type, instance, deleted, preview, moved=moved)

    def _record_plan_result(self, library, moved, deleted, media_instance, media_type):
        """Log which planned titles were applied and which were skipped, with the reason."""
        if self.plan is None:
            return
        from app.plan import ids_match, library_note_key
        from app.media_cleaner import moves_to_archive

        current_items = (
            media_instance.get_movies() if media_type == "movie" else media_instance.get_series()
        )
        current = {item.get("id"): item for item in current_items or []}
        acted = {}
        if moves_to_archive(library):
            for item in moved:
                acted[item.get("id")] = "move"
            for item in deleted:
                acted[item.get("id")] = "delete"
            planned = (
                [("move", item) for item in self.plan.planned_items(library, "move")]
                + [("delete", item) for item in self.plan.planned_items(library, "delete")]
            )
        else:
            for item in deleted:
                acted[item.get("id")] = "delete"
            planned = [("delete", item) for item in self.plan.planned_items(library, "delete")]

        service = "Radarr" if media_type == "movie" else "Sonarr"
        for action, planned_item in planned:
            arr_id = planned_item.get("arr_id")
            if acted.get(arr_id) == action:
                media = current.get(arr_id) or {"id": arr_id, "title": planned_item.get("title"), "year": planned_item.get("year")}
                self.plan.record_applied(library, media, action)
                logger.info(
                    "Applied %s of '%s' from library '%s'",
                    action, planned_item.get("title"), library.get("name", "Unknown"),
                )
                continue
            library_id = library.get("_parent_id", library.get("id"))
            failure = next(
                (
                    item for item in self.plan.failures
                    if item.get("library") == library.get("name", "Unknown")
                    and item.get("library_id") == library_id
                    and item.get("arr_id") == arr_id
                ),
                None,
            )
            if failure:
                message = (
                    f"planned {action} of '{planned_item.get('title')}' did not finish: "
                    f"{failure.get('reason')}"
                )
                logger.error("Library '%s': %s", library.get("name", "Unknown"), message)
                self.library_failures.append((library.get("name", "Unknown"), message))
                continue
            deferred = next(
                (
                    item for item in getattr(self.plan, "deferred", [])
                    if item.get("library") == library.get("name", "Unknown")
                    and item.get("library_id") == library_id
                    and item.get("arr_id") == arr_id
                ),
                None,
            )
            media = current.get(arr_id)
            note = self.plan.skip_notes.get(library_note_key(library, arr_id))
            if deferred is None and media is not None and ids_match(planned_item, media) and not note:
                # The title still matches the plan and the current rules, so an
                # unacted row is unfinished work rather than a stale skip.
                reason = "planned title was not acted on this run"
                if hasattr(self.plan, "note_deferred"):
                    self.plan.note_deferred(library, media, reason)
                deferred = {"reason": reason}
            if deferred:
                message = (
                    f"planned {action} of '{planned_item.get('title')}' was deferred: "
                    f"{deferred.get('reason')}"
                )
                logger.error("Library '%s': %s", library.get("name", "Unknown"), message)
                self.library_failures.append((library.get("name", "Unknown"), message))
                continue
            if media is None:
                reason = f"missing from {service}"
            elif not ids_match(planned_item, media):
                reason = "identifiers do not match the current item"
            elif note:
                reason = note
            else:
                reason = "no longer qualifies under the current rules"
            self.plan.record_skipped(library, planned_item, reason)
            self.run_result.add_skipped(SkippedItem(
                title=planned_item.get("title") or "Unknown",
                year=planned_item.get("year"),
                library_name=library.get("name", "Unknown"),
                reason=reason,
                arr_id=arr_id,
            ))
            logger.info(
                "Skipped planned %s of '%s' in library '%s': %s",
                action, planned_item.get("title"), library.get("name", "Unknown"), reason,
            )

    def _preview_for_report(self, preview, archive_preview):
        """Include archive-stage previews in the dry-run report.

        Each stage still refreshes its own Leaving Soon collection. The report
        lists both stages so a run that only schedules archive deletions is not
        shown as empty.
        """
        if preview is None and not archive_preview:
            return None
        return list(preview or []) + list(archive_preview or [])

    def process_radarr(self):
        for name, radarr in self.radarr.items():
            logger.info(f"Processing radarr instance: '{name}'")

            # Get libraries for this instance
            libraries_for_instance = [
                lib for lib in self.config.settings.get("libraries", [])
                if lib.get("radarr") == name
            ]
            total_libraries = len(libraries_for_instance)

            saved_space = 0
            moved_space = 0
            all_preview = []
            for idx, library in enumerate(libraries_for_instance, 1):
                library_name = library.get("name", "Unknown")
                if self.plan is not None and not self.plan.has_library(library):
                    logger.info(f"Skipping library '{library_name}': not in the plan")
                    continue
                logger.info(f"[{idx}/{total_libraries}] Processing library '{library_name}'")
                library_start = time.time()

                try:
                    self.media_cleaner.last_moved = []
                    self.media_cleaner.last_archive_deleted = []
                    leaving_soon_config = library.get("leaving_soon")

                    archive_refresh = None
                    archive_preview = None
                    if leaving_soon_config:
                        # Death row pattern: delete previously tagged items, tag new preview
                        space, deleted, preview, saved, prior_death_row, foreign = self._process_death_row(
                            library, radarr, "movie"
                        )
                        self._fail_apply_if_death_row_unread(library_name, preview, deleted)
                        parent_waiting_skip = getattr(self, "_leaving_soon_waiting_skip", False)
                        parent_death_row_read_failed = getattr(self, "_death_row_read_failed", False)
                        moved, deleted, space, archive_refresh, archive_preview = self._after_death_row_archive(
                            library, radarr, "movie", space, deleted
                        )
                        self._fail_apply_if_archive_unread(library, library_name, archive_preview)
                        # The archive stage reuses the death-row flags. Restore the
                        # move stage's values before its Leaving Soon update.
                        self._leaving_soon_waiting_skip = parent_waiting_skip
                        self._death_row_read_failed = parent_death_row_read_failed
                    else:
                        # Normal deletion flow
                        space, deleted, preview = self.media_cleaner.process_library_movies(
                            library, radarr
                        )
                        moved, deleted = self._split_moved_and_deleted(library, deleted)
                        saved = []
                        prior_death_row = None
                        foreign = []

                    saved_space += space - self._items_size(moved, "movie")
                    moved_space += self._items_size(moved, "movie")

                    self._record_library_actions(moved, deleted, library_name, name, "movie")
                    self._record_plan_result(library, moved, deleted, radarr, "movie")
                    if self.plan is None:
                        self._refresh_archive_leaving_soon(archive_refresh)

                    if self.plan is not None:
                        # Apply executes the reviewed titles only. It does not tag
                        # new Leaving Soon items or rewrite collections for titles
                        # that were not in the plan.
                        if leaving_soon_config:
                            logger.info(
                                f"Apply leaves Leaving Soon tagging unchanged for library '{library_name}'"
                            )
                    elif leaving_soon_config and preview is not None:
                        # Process leaving_soon feature - tag preview items for next run
                        # Don't add to all_preview as these items are being tagged, not deleted
                        # preview=None means all items are waiting - collection/state already correct
                        self._process_library_leaving_soon(
                            library, preview, "movie", saved_plex_items=saved,
                            death_row_plex_items=prior_death_row,
                            foreign_plex_items=foreign,
                        )
                    elif leaving_soon_config and preview is None:
                        # Waiting batches skip the collection rewrite, but countdown
                        # labels still have to move each run.
                        self._refresh_waiting_days_left_labels(
                            library, prior_death_row, foreign
                        )
                    elif not leaving_soon_config:
                        # Normal flow: preview items will be deleted on next run
                        all_preview.extend(preview)

                    if self.report is not None:
                        self._report_library_actions(
                            library, "movie", name, moved, deleted,
                            self._preview_for_report(preview, archive_preview),
                        )

                    self.libraries_processed += 1
                    # Log library completion time
                    library_duration = time.time() - library_start
                    logger.info(f"Library '{library_name}' completed in {logger.format_duration(library_duration)}")
                except Exception as e:
                    e, partial_saved, partial_moved = self._record_partial_library_result(
                        library, e, library_name, name, "movie"
                    )
                    saved_space += partial_saved
                    moved_space += partial_moved
                    self._handle_library_failure(library_name, e)

            if moved_space:
                logger.log_moved_space(moved_space, "movie", self.config.settings.get("dry_run", True))
            logger.log_freed_space(saved_space, "movie", self.config.settings.get("dry_run", True))

            # Log preview of next scheduled deletions
            self._log_preview(all_preview, "movie")

    def process_sonarr(self):
        for name, sonarr in self.sonarr.items():
            logger.info(f"Processing sonarr instance: '{name}'")
            # Get libraries for this instance
            libraries_for_instance = [
                lib for lib in self.config.settings.get("libraries", [])
                if lib.get("sonarr") == name
            ]
            total_libraries = len(libraries_for_instance)
            if not libraries_for_instance:
                continue
            try:
                unfiltered_all_show_data = sonarr.get_series()
            except Exception as e:
                # This fetch serves every library on the instance. Fail each
                # affected library, then let the next instance run normally.
                for library in libraries_for_instance:
                    self._handle_library_failure(library.get("name", "Unknown"), e)
                continue

            saved_space = 0
            moved_space = 0
            all_preview = []
            for idx, library in enumerate(libraries_for_instance, 1):
                library_name = library.get("name", "Unknown")
                if self.plan is not None and not self.plan.has_library(library):
                    logger.info(f"Skipping library '{library_name}': not in the plan")
                    continue
                logger.info(f"[{idx}/{total_libraries}] Processing library '{library_name}'")
                library_start = time.time()

                try:
                    self.media_cleaner.last_moved = []
                    self.media_cleaner.last_archive_deleted = []
                    leaving_soon_config = library.get("leaving_soon")

                    archive_refresh = None
                    archive_preview = None
                    if leaving_soon_config:
                        # Death row pattern: delete previously tagged items, tag new preview
                        space, deleted, preview, saved, prior_death_row, foreign = self._process_death_row(
                            library, sonarr, "show", unfiltered_all_show_data
                        )
                        self._fail_apply_if_death_row_unread(library_name, preview, deleted)
                        parent_waiting_skip = getattr(self, "_leaving_soon_waiting_skip", False)
                        parent_death_row_read_failed = getattr(self, "_death_row_read_failed", False)
                        moved, deleted, space, archive_refresh, archive_preview = self._after_death_row_archive(
                            library, sonarr, "show", space, deleted, unfiltered_all_show_data
                        )
                        self._fail_apply_if_archive_unread(library, library_name, archive_preview)
                        # The archive stage reuses the death-row flags. Restore the
                        # move stage's values before its Leaving Soon update.
                        self._leaving_soon_waiting_skip = parent_waiting_skip
                        self._death_row_read_failed = parent_death_row_read_failed
                    else:
                        # Normal deletion flow
                        space, deleted, preview = self.media_cleaner.process_library(
                            library, sonarr, unfiltered_all_show_data
                        )
                        moved, deleted = self._split_moved_and_deleted(library, deleted)
                        saved = []
                        prior_death_row = None
                        foreign = []

                    saved_space += space - self._items_size(moved, "show")
                    moved_space += self._items_size(moved, "show")

                    self._record_library_actions(moved, deleted, library_name, name, "show")
                    self._record_plan_result(library, moved, deleted, sonarr, "show")
                    if self.plan is None:
                        self._refresh_archive_leaving_soon(archive_refresh)

                    if self.plan is not None:
                        # Apply executes the reviewed titles only. It does not tag
                        # new Leaving Soon items or rewrite collections for titles
                        # that were not in the plan.
                        if leaving_soon_config:
                            logger.info(
                                f"Apply leaves Leaving Soon tagging unchanged for library '{library_name}'"
                            )
                    elif leaving_soon_config and preview is not None:
                        # Process leaving_soon feature - tag preview items for next run
                        # Don't add to all_preview as these items are being tagged, not deleted
                        # preview=None means all items are waiting - collection/state already correct
                        self._process_library_leaving_soon(
                            library, preview, "show", saved_plex_items=saved,
                            death_row_plex_items=prior_death_row,
                            foreign_plex_items=foreign,
                        )
                    elif leaving_soon_config and preview is None:
                        # Waiting batches skip the collection rewrite, but countdown
                        # labels still have to move each run.
                        self._refresh_waiting_days_left_labels(
                            library, prior_death_row, foreign
                        )
                    elif not leaving_soon_config:
                        # Normal flow: preview items will be deleted on next run
                        all_preview.extend(preview)

                    if self.report is not None:
                        self._report_library_actions(
                            library, "show", name, moved, deleted,
                            self._preview_for_report(preview, archive_preview),
                        )

                    self.libraries_processed += 1
                    # Log library completion time
                    library_duration = time.time() - library_start
                    logger.info(f"Library '{library_name}' completed in {logger.format_duration(library_duration)}")
                except Exception as e:
                    e, partial_saved, partial_moved = self._record_partial_library_result(
                        library, e, library_name, name, "show"
                    )
                    saved_space += partial_saved
                    moved_space += partial_moved
                    self._handle_library_failure(library_name, e)

            if moved_space:
                logger.log_moved_space(moved_space, "show", self.config.settings.get("dry_run", True))
            logger.log_freed_space(saved_space, "show", self.config.settings.get("dry_run", True))

            # Log preview of next scheduled deletions
            self._log_preview(all_preview, "show")

    def _process_library_leaving_soon(self, library, preview, media_type, saved_plex_items=None, death_row_plex_items=None, foreign_plex_items=None):
        """
        Process leaving_soon feature for a library.

        Implements the "death row" pattern:
        - Tag preview items to collection/labels for warning before next deletion
        - Items that were tagged on the previous run have already been deleted
        - Send leaving_soon notifications if configured (only for newly tagged items)

        Args:
            library: Library configuration dict
            preview: List of items that would be deleted next run
            media_type: 'movie' or 'show'
            saved_plex_items: List of Plex items that were saved from death row
            death_row_plex_items: List of Plex items that were on death row before processing.
                                  Used when counting newly tagged items for this rule.
            foreign_plex_items: List of Plex items in the collection/labels that belong to
                                another library entry sharing the same Plex library name.
                                These must be preserved through collection/label updates.
        """
        from app.media_cleaner import compute_deletion_date

        leaving_soon_config = library.get("leaving_soon")
        if not leaving_soon_config:
            return

        is_dry_run = self.config.settings.get("dry_run", True)
        if is_dry_run:
            begin = getattr(self.state_manager, "begin_memory_session", None)
            if callable(begin):
                begin()
        library_name = library.get("name", "Unknown")
        state_key = self._leaving_soon_state_key(library)

        # Compute deletion date from duration or schedule
        # Use the earliest tagged_at from state so existing items show a stable date
        scheduler_config = self.config.settings.get("scheduler", {})
        duration_str_for_date = leaving_soon_config.get("duration")
        earliest_tagged_at = None
        if duration_str_for_date:
            tagged_dates = self._resolve_leaving_soon_tagged_dates(
                library, state_key, persist=self._leaving_soon_persist(is_dry_run)
            )
            for ts_str in tagged_dates.values():
                try:
                    ts = datetime.fromisoformat(ts_str)
                    if earliest_tagged_at is None or ts < earliest_tagged_at:
                        earliest_tagged_at = ts
                except (ValueError, TypeError):
                    pass

        deletion_date = compute_deletion_date(
            duration_str=duration_str_for_date,
            schedule=scheduler_config.get("schedule"),
            tagged_at=earliest_tagged_at,
        )

        labels_config = leaving_soon_config.get("labels") or {}
        tagged_dates_for_labels = {}
        days_left_context = {}
        if labels_config.get("days_left"):
            days_left_context = self._days_left_label_context(
                library, state_key, is_dry_run
            )
            tagged_dates_for_labels = days_left_context["tagged_dates"]

        # In dry_run mode, log what would be tagged but don't actually tag
        if is_dry_run:
            if preview:
                self.items_tagged = getattr(self, "items_tagged", 0) + len(preview)
                logger.info(
                    "[DRY-RUN] %d items would be added to leaving_soon collection/labels:",
                    len(preview)
                )
                for item in preview:
                    logger.info(
                        "[DRY-RUN]   - %s (%s)%s",
                        item.get("title", "Unknown"),
                        item.get("year", "Unknown"),
                        f" [{info}]" if (info := collection_info(item)) else "",
                    )
            else:
                logger.info(
                    "[DRY-RUN] No items match deletion criteria for library '%s' - "
                    "leaving_soon collection/labels would be cleared",
                    library.get("name", "Unknown"),
                )
            self._preview_days_left_labels(
                library, preview, days_left_context or tagged_dates_for_labels, foreign_plex_items
            )
            return

        if not preview:
            logger.debug("No items to tag for leaving_soon")
            # Still update the collection/labels to clear them if needed
            # Fall through to process_leaving_soon with empty list

        # Get the Plex library
        try:
            plex_library = self.media_server.get_library(library.get("name"))
        except Exception as e:
            logger.error(f"Failed to get Plex library '{library.get('name')}': {e}")
            return

        # Capture existing state keys BEFORE recording new tagged timestamps (for dedup)
        existing_keys = set(self.state_manager.get_tagged_dates(state_key).keys())

        # A sibling stage may have tagged items after this rule snapshotted the
        # collection. Re-read live sibling-owned items so this rewrite keeps them.
        foreign_plex_items = self._refresh_foreign_plex_items(
            library, plex_library, foreign_plex_items
        )
        if getattr(self, "_death_row_read_failed", False):
            # The earlier snapshot can miss items a sibling stage just tagged.
            # Rewriting from that snapshot would drop those tags and their timers.
            logger.error(
                "Skipping leaving_soon rewrite for library '%s' because the "
                "death-row refresh failed; waiting items and timers are left unchanged",
                library_name,
            )
            return

        # Process leaving_soon - tag preview items for next run
        resolved_plex_items = self.media_cleaner.process_leaving_soon(
            library, plex_library, preview, media_type, deletion_date=deletion_date,
            preserve_plex_items=foreign_plex_items,
            tagged_dates=tagged_dates_for_labels,
            protected_keys=days_left_context.get("protected_keys"),
            sync_days_left=False,
        )

        # Re-read what actually made it onto the death row in Plex. The collection /
        # label add can fail (e.g. Plex rejects a batch add with 400), and a failed
        # add must NOT be recorded as tagged - otherwise state claims an item is on
        # death row while Plex shows it empty, the duration clock is reset every run,
        # and nothing is ever deleted. Plex is the source of truth here.
        current_death_row = self._get_death_row_items(library, plex_library)
        death_row_read_failed = getattr(self, "_death_row_read_failed", False)
        actually_tagged_keys = {item.ratingKey for item in current_death_row}

        # Record tagged timestamps for duration enforcement (only for items that
        # genuinely landed on death row in Plex and belong to this rule).
        foreign_keys = {
            getattr(item, "ratingKey", None) for item in (foreign_plex_items or [])
        }
        tagged_items = {}
        failed_to_tag = 0
        if preview:
            now_iso = datetime.now().isoformat()
            for i, item in enumerate(preview):
                plex_item = resolved_plex_items[i] if i < len(resolved_plex_items) else None
                if plex_item is None:
                    continue
                if plex_item.ratingKey in foreign_keys:
                    continue
                if plex_item.ratingKey in actually_tagged_keys:
                    tagged_items[str(plex_item.ratingKey)] = now_iso
                else:
                    failed_to_tag += 1

            if tagged_items:
                prior_keys = existing_keys | {
                    str(getattr(item, "ratingKey", ""))
                    for item in (death_row_plex_items or [])
                }
                added = sum(1 for key in tagged_items if key not in prior_keys)
                self.items_tagged = getattr(self, "items_tagged", 0) + added
                self.state_manager.set_tagged_dates(state_key, tagged_items)
                logger.debug(
                    "Recorded tagged timestamps for %d items in library '%s' (state key '%s')",
                    len(tagged_items),
                    library_name,
                    state_key,
                )
            if failed_to_tag:
                logger.warning(
                    "%d item(s) for library '%s' could not be tagged into the leaving_soon "
                    "collection/labels in Plex and were NOT recorded as tagged - they will be "
                    "retried next run (see the Plex API warnings above)",
                    failed_to_tag,
                    library_name,
                )

        # Clean up stale entries in THIS rule's state bucket only. active_keys are items
        # this rule still owns on death row (exclude foreign siblings that share the
        # Plex collection but live in a different state bucket).
        # Keep timers only for items this rule still owns on the confirmed
        # post-update death row. Pre-rewrite items that were saved and removed
        # must drop their timers; otherwise a later sibling tag can be deleted
        # by this rule's expired clock. A failed Plex read skips cleanup.
        active_keys = {
            key for key in actually_tagged_keys if key not in foreign_keys
        }
        if death_row_read_failed:
            logger.warning(
                "Skipping leaving_soon state cleanup for '%s' because the death-row "
                "read failed; timers are kept until Plex can be read again",
                library_name,
            )
        else:
            self.state_manager.cleanup_library(state_key, active_keys)

        self._sync_confirmed_days_left_labels(
            library,
            plex_library,
            current_death_row,
            foreign_plex_items,
            death_row_read_failed,
        )

        # Determine which items to notify about
        if not self.notifications.is_leaving_soon_enabled():
            return

        # Notification deduplication: only notify for newly tagged items
        if leaving_soon_config.get("duration"):
            # With duration: only notify for items not previously in state
            newly_tagged_keys = set(tagged_items.keys()) - existing_keys
            if newly_tagged_keys:
                newly_tagged_preview = [
                    item for i, item in enumerate(preview)
                    if (i < len(resolved_plex_items)
                        and resolved_plex_items[i]
                        and str(resolved_plex_items[i].ratingKey) in newly_tagged_keys)
                ]
            else:
                newly_tagged_preview = []
        else:
            # Without duration: items change every run, always notify
            newly_tagged_preview = preview

        # Build saved items for notification
        saved_deleted_items = []
        if saved_plex_items:
            instance_name = library.get("radarr") or library.get("sonarr") or "Unknown"
            for plex_item in saved_plex_items:
                saved_deleted_items.append(DeletedItem(
                    title=plex_item.title,
                    year=getattr(plex_item, "year", None),
                    media_type=media_type if media_type == "movie" else "show",
                    size_bytes=0,
                    library_name=library_name,
                    instance_name=instance_name,
                ))

        if newly_tagged_preview or saved_deleted_items:
            self._send_leaving_soon_notification(
                library, newly_tagged_preview, media_type, deletion_date,
                saved_items=saved_deleted_items,
            )

    def _send_leaving_soon_notification(self, library, preview, media_type, deletion_date=None, saved_items=None):
        """
        Send leaving_soon notification for preview items.

        Args:
            library: Library configuration dict
            preview: List of items scheduled for deletion
            media_type: 'movie' or 'show'
            deletion_date: Optional datetime when items will be deleted
            saved_items: Optional list of DeletedItem objects for items saved from death row
        """
        # Convert preview items to DeletedItem objects for notification
        library_name = library.get("name", "Unknown")

        # Determine the instance name
        instance_name = library.get("radarr") or library.get("sonarr") or "Unknown"

        items = []
        for item in preview:
            if media_type == "movie":
                items.append(
                    DeletedItem.from_radarr(item, library_name, instance_name)
                )
            else:
                items.append(
                    DeletedItem.from_sonarr(item, library_name, instance_name)
                )

        # Check if saved items should be included
        leaving_soon_notification_config = self.config.settings.get("notifications", {}).get("leaving_soon", {})
        include_saved = leaving_soon_notification_config.get("include_saved_items", True)
        if not include_saved:
            saved_items = None

        # Get URLs for template context
        plex_url = self.config.settings.get("plex", {}).get("url")
        seerr_url = self.config.settings.get("seerr", {}).get("url")

        try:
            success = self.notifications.send_leaving_soon(
                items,
                plex_url=plex_url,
                seerr_url=seerr_url,
                deletion_date=deletion_date,
                saved_items=saved_items,
                moving_to_archive=moves_to_archive(library),
            )
            if not success and (items or saved_items):
                logger.error(
                    f"Leaving soon notification failed for library '{library_name}': "
                    "users were NOT notified about upcoming deletions"
                )
        except Exception as e:
            logger.error(
                f"Failed to send leaving_soon notification for library '{library_name}': {e} "
                "- users were NOT notified about upcoming deletions"
            )

    def _log_preview(self, preview_items, media_type):
        """
        Log preview of items that would be deleted on the next run.

        Args:
            preview_items: List of media items from Radarr/Sonarr
            media_type: 'movie' or 'show' for appropriate size extraction
        """
        if not preview_items:
            return

        # Calculate total preview size
        total_size = 0
        for item in preview_items:
            if media_type == "movie":
                total_size += item.get("sizeOnDisk", 0)
            else:  # show
                total_size += item.get("statistics", {}).get("sizeOnDisk", 0)

        # Determine log prefix for dry-run mode
        prefix = "[DRY-RUN] " if self.config.settings.get("dry_run") else ""
        action_word = "Would be deleted" if self.config.settings.get("dry_run") else "Next scheduled deletions"

        logger.info(
            "%s%s (%d items, %s):",
            prefix,
            action_word,
            len(preview_items),
            print_readable_freed_space(total_size),
        )

        # Log each preview item
        for i, item in enumerate(preview_items, 1):
            if media_type == "movie":
                size = item.get("sizeOnDisk", 0)
            else:  # show
                size = item.get("statistics", {}).get("sizeOnDisk", 0)

            logger.info(
                "%s  %d. %s%s (%s)",
                prefix,
                i,
                item["title"],
                f" [{info}]" if (info := collection_info(item)) else "",
                print_readable_freed_space(size),
            )

    def _log_run_summary(self):
        """Log comprehensive run summary at end of execution."""
        separator = "=" * 60

        logger.info(separator)
        logger.info("RUN SUMMARY")
        logger.info(separator)

        # Dry-run mode indicator
        if self.run_result.is_dry_run:
            logger.info("[DRY-RUN MODE] No changes were made")

        # Duration
        if self.run_result.duration_seconds is not None:
            logger.info(f"Duration: {logger.format_duration(self.run_result.duration_seconds)}")

        # Libraries processed
        logger.info(f"Libraries processed: {self.libraries_processed}")
        if self.libraries_failed > 0:
            logger.info(f"Libraries failed: {self.libraries_failed}")

        # Items summary
        total_deleted = len(self.run_result.deleted_items)
        total_preview = len(self.run_result.preview_items)

        if self.run_result.library_stats:
            total_found = self.run_result.total_items_found
            total_unmatched = self.run_result.total_unmatched
            unmatched_str = f" ({total_unmatched} unmatched)" if total_unmatched > 0 else ""
            logger.info(f"Total items found: {total_found}{unmatched_str}")

        logger.info(f"Total items deleted: {total_deleted}")

        total_moved = len(self.run_result.moved_items)
        if total_moved:
            logger.info(f"Total items moved: {total_moved}")
            for item in self.run_result.moved_items:
                logger.info(f"  Moved: {item.format_title_with_library()} ({logger.format_size(item.size_bytes)})")

        total_skipped = len(self.run_result.skipped_items)
        if total_skipped:
            logger.info(f"Total planned items skipped: {total_skipped}")
            for item in self.run_result.skipped_items:
                logger.info(f"  Skipped: [{item.library_name}] {item.title} ({item.reason})")

        if total_preview > 0:
            logger.info(f"Total items previewed: {total_preview}")

        # Space freed
        total_freed = self.run_result.total_freed_bytes
        if total_freed > 0:
            logger.info(f"Total space freed: {logger.format_size(total_freed)}")

        total_moved_bytes = self.run_result.total_moved_bytes
        if total_moved_bytes:
            logger.info(f"Total size moved: {logger.format_size(total_moved_bytes)}")

        # Per-library statistics (if tracked)
        if self.run_result.library_stats:
            logger.info("-" * 40)
            logger.info("Per-Library Statistics:")
            for stats in self.run_result.library_stats:
                unmatched_info = f", {stats.items_unmatched} unmatched" if stats.items_unmatched > 0 else ""
                logger.info(
                    f"  {stats.name} ({stats.instance_type.title()}): "
                    f"{stats.items_found} found, {stats.items_deleted} deleted{unmatched_info}"
                )

        logger.info(separator)

    def _send_notification(self):
        """Send notification with run results."""
        if self.library_failures:
            self.run_result.failed_libraries = [
                LibraryFailure(name, message) for name, message in self.library_failures
            ]
        if self.notifications.is_enabled():
            try:
                if self.has_fatal_errors():
                    error = "All libraries failed: " + "; ".join(
                        f"{name}: {message}" for name, message in self.library_failures
                    )
                    self.notification_sent = bool(self.notifications.send_run_failure(
                        error, is_dry_run=self.run_result.is_dry_run
                    ))
                else:
                    self.notification_sent = bool(self.notifications.send_run_summary(self.run_result))
            except Exception as e:
                logger.error(f"Failed to send notification: {e}")

    def has_fatal_errors(self):
        """Returns True if all libraries failed due to configuration errors."""
        total_libraries = self.libraries_processed + self.libraries_failed
        return total_libraries > 0 and self.configuration_failures == total_libraries

    def has_partial_failures(self):
        """Returns True if some libraries failed but at least one was processed."""
        return self.libraries_failed > 0 and self.libraries_processed > 0


def get_file_contents(file_path: str):
    try:
        with open(file_path, "r") as file:
            return file.read().strip()
    except FileNotFoundError:
        pass
    except IOError as e:
        print(f"Error reading file {file_path}: {e}")


def get_version():
    # The Docker image bakes the git tag into this file at build time
    if version := get_file_contents("/app/commit_tag.txt"):
        return version
    # Other installations fall back to the installed package's own metadata
    try:
        return importlib.metadata.version("deleterr")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def build_parser(add_help=True):
    parser = argparse.ArgumentParser(
        description="Deleterr - Automated media cleanup for Plex", add_help=add_help
    )
    parser.add_argument(
        "--config",
        "--c",
        default="/config/settings.yaml",
        help="Path to the config file",
    )
    parser.add_argument(
        "--jw-providers", action="store_true", help="Gather JustWatch providers"
    )
    parser.add_argument(
        "--scheduler",
        action="store_true",
        help="Force scheduler mode (overrides config setting)",
    )
    parser.add_argument(
        "--run-once",
        action="store_true",
        help="Force single run mode (overrides scheduler config)",
    )
    parser.add_argument(
        "--free-up",
        dest="free_up",
        default=None,
        metavar="SIZE",
        help=(
            "On-demand emergency cleanup: delete across ALL libraries until every "
            "disk has SIZE free, then stop (e.g. '1TB'). Forces a single immediate "
            "run and bypasses the leaving_soon grace period."
        ),
    )
    parser.add_argument(
        "--free-up-path",
        dest="free_up_path",
        default=None,
        metavar="PATH",
        help="Restrict --free-up to a single mount/root folder (e.g. '/data/media')",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Force a dry run, whatever dry_run says in the config: nothing is deleted and nothing "
            "is written to Plex, in single runs, the scheduler and --free-up"
        ),
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help=(
            "Check the config file against the schema, then check that Plex, Tautulli, "
            "Radarr and Sonarr answer, and exit. Read only. Exits 1 when something is wrong."
        ),
    )
    parser.add_argument(
        "--inventory",
        action="store_true",
        help=(
            "List the Plex libraries, Radarr and Sonarr tags and quality profiles and Tautulli users, "
            "flag names in the config that do not exist, and exit. Read only."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="With --validate or --inventory, print the result as JSON on stdout (logs go to stderr)",
    )
    parser.add_argument(
        "--report-json",
        dest="report_json",
        default=None,
        metavar="PATH",
        help=(
            "With --dry-run, run once without changing anything and write a JSON report of what would be "
            "deleted, which rule caught each title and what an exclusion kept. Use '-' for stdout."
        ),
    )
    parser.add_argument(
        "--apply",
        dest="apply",
        default=None,
        metavar="PATH",
        help=(
            "Execute a plan written by --dry-run --report-json. Only titles in the plan are deleted or moved, "
            "and each one is checked again against the current config. Combine with --dry-run to preview. "
            "A successful real apply deletes the plan file."
        ),
    )
    return parser


def _fail_fast(msg):
    logger.error(msg)
    sys.exit(1)


def main():
    """
    Deleterr application entry point. Parses arguments, configs and
    initializes the application.

    Supports two modes:
    1. Scheduler mode (default): Runs as a long-lived daemon with built-in scheduling.
    2. Single run: Runs once and exits. For external schedulers (Ofelia, cron),
       set `scheduler.enabled: false` or use the --run-once flag.
    """

    locale.setlocale(locale.LC_ALL, "")

    early, _ = build_parser(add_help=False).parse_known_args()

    log_level = os.environ.get("LOG_LEVEL", "info").upper()
    # --validate and --inventory write nothing, so they also work with a read only /config.
    log_dir = None if early.validate or early.inventory else "/config/logs"
    logger.init_logger(console=True, log_dir=log_dir, verbose=log_level == "DEBUG")
    if (early.json and (early.validate or early.inventory)) or early.report_json == "-":
        logger.route_console_to_stderr()

    logger.info(f"Running version {get_version()}")
    logger.info(f"Log level set to {log_level}")

    parser = build_parser()
    args, unknown = parser.parse_known_args()

    # Check apply before any other command branch, so a combined flag cannot
    # overwrite the reviewed plan or start a different run.
    if args.apply is not None:
        if not str(args.apply).strip():
            parser.error("--apply needs a file path")
        blocked = [
            name for name, on in (
                ("--validate", args.validate),
                ("--inventory", args.inventory),
                ("--free-up", args.free_up),
                ("--scheduler", args.scheduler),
                ("--report-json", args.report_json is not None),
                ("--jw-providers", args.jw_providers),
                ("--json", args.json),
                ("--free-up-path", args.free_up_path is not None),
            ) if on
        ]
        if blocked:
            parser.error("--apply cannot be combined with " + ", ".join(blocked))

    # Read only: never loads a run, so it cannot delete anything.
    if args.validate:
        from app.validate import run_validate

        sys.exit(run_validate(args.config, as_json=args.json))

    if args.inventory:
        from app.inventory import run_inventory

        sys.exit(run_inventory(args.config, as_json=args.json))

    # A dry run that reports. Never takes the instance lock or sends notifications, and never deletes.
    if args.report_json is not None:
        if not args.report_json:
            parser.error("--report-json needs a file path, or '-' for stdout")
        if not args.dry_run:
            parser.error("--report-json needs --dry-run, it only reports")
        from app.report import DryRunReport, prepare_target
        from app.validate import static_issues

        # Bind the destination before the scan so a symlink swap cannot redirect the write.
        report_target, problem = prepare_target(args.report_json, args.config)
        if problem:
            parser.error(problem)

        with report_target:
            if problems := static_issues(args.config):
                for problem in problems:
                    logger.error(f"{problem.path}: {problem.message}")
                sys.exit(1)
            config = load_config(args.config)
            # One shot: a permanent error exits with status 1 instead of waiting for a fix.
            config.log_and_exit = _fail_fast
            config.VALIDATION_MAX_WAIT_SECONDS = 0
            config.validate()
            config.settings["dry_run"] = True
            report = DryRunReport()
            run = Deleterr(config, report=report)
            report.failures(run.library_failures)
            report.write(report_target)
            sys.exit(1 if run.library_failures else 0)

    if args.apply is not None:
        from app.plan import PlanError, load_plan, match_plan

        loaded = None
        try:
            try:
                loaded = load_plan(args.apply)
            except PlanError as err:
                logger.error(str(err))
                sys.exit(1)

            from app.validate import static_issues

            if problems := static_issues(args.config):
                for problem in problems:
                    logger.error(f"{problem.path}: {problem.message}")
                sys.exit(1)

            config = load_config(args.config)
            # --apply executes the reviewed plan. --dry-run --apply previews it.
            # One shot: a bad config or an unreachable service exits instead of waiting.
            config.settings["dry_run"] = bool(args.dry_run)
            config.log_and_exit = _fail_fast
            config.VALIDATION_MAX_WAIT_SECONDS = 0
            config.validate()
            try:
                plan = match_plan(loaded.document, config.settings)
            except PlanError as err:
                logger.error(str(err))
                sys.exit(1)
            plan.source = loaded

            if not acquire_instance_lock():
                logger.warning("Another deleterr instance is already running!")
                logger.warning("Exiting to prevent duplicate runs.")
                sys.exit(1)

            logger.info("Applying plan %s", args.apply)
            run = Deleterr(config, plan=plan)
            if run.has_fatal_errors():
                _fail_fast(
                    "All libraries failed due to configuration errors. "
                    "Please check your settings.yaml and fix the errors above."
                )
            unfinished = bool(run.library_failures or plan.failures or plan.deferred)
            if not args.dry_run and not unfinished:
                try:
                    loaded.consume()
                    logger.info("Deleted plan file %s", args.apply)
                except PlanError as err:
                    logger.error(str(err))
                    sys.exit(1)
                except OSError as err:
                    logger.error("Could not delete plan file %s: %s", args.apply, err)
                    sys.exit(1)
            sys.exit(1 if unfinished else 0)
        finally:
            if loaded is not None:
                loaded.close()

    # An unset shell variable must not turn into "no restriction".
    if args.free_up_path is not None and not args.free_up_path.strip():
        parser.error("--free-up-path needs a path")

    config = load_config(args.config)

    # The flag wins over the config in every mode, so apply it once, before any mode runs.
    # It goes before validate() so the dry-run startup line is logged.
    if args.dry_run:
        config.settings["dry_run"] = True

    config.validate()

    # If providers flag is set, gather JustWatch providers and exit
    if args.jw_providers:
        from app.scripts.justwatch_providers import gather_providers

        providers = gather_providers(
            config.settings.get("trakt", {}).get("client_id"),
            config.settings.get("trakt", {}).get("client_secret"),
        )

        print(providers)
        logger.info("# of Trakt Providers: " + str(len(providers)))

        return

    # On-demand emergency cleanup (--free-up): single immediate run across all
    # libraries until each disk hits the free-space target, then stop.
    if args.free_up:
        from app.on_demand import OnDemandCleaner
        from app.utils import parse_size_to_bytes

        try:
            target_bytes = parse_size_to_bytes(args.free_up)
        except (ValueError, IndexError):
            logger.error(
                "Invalid --free-up size '%s'. Use a value like '1TB', '500GB' or '750MB' "
                "(uppercase unit).",
                args.free_up,
            )
            sys.exit(1)

        # This is an explicit emergency action. If the scheduler daemon holds the
        # instance lock, proceed anyway rather than blocking - the user asked for
        # space now. We don't hold the lock ourselves (single short-lived run).
        if not acquire_instance_lock():
            logger.warning(
                "Another deleterr instance is running, but --free-up is an emergency "
                "action - proceeding anyway."
            )

        OnDemandCleaner(config).run(target_bytes, free_up_path=args.free_up_path)
        return

    # Determine run mode
    scheduler_config = config.settings.get("scheduler", {})
    scheduler_enabled = scheduler_config.get("enabled", True)

    # CLI flags override config
    if args.run_once:
        scheduler_enabled = False
    elif args.scheduler:
        scheduler_enabled = True

    # Check for another running instance
    if not acquire_instance_lock():
        logger.warning("=" * 60)
        logger.warning("Another deleterr instance is already running!")
        logger.warning("=" * 60)
        if scheduler_enabled:
            logger.warning(
                "The built-in scheduler is enabled by default. "
                "If you're using an external scheduler (Ofelia, cron), either:"
            )
            logger.warning("")
            logger.warning("  1. Remove Ofelia and use the built-in scheduler (recommended)")
            logger.warning("     See: https://rfsbraz.github.io/deleterr/CONFIGURATION#scheduler")
            logger.warning("")
            logger.warning("  2. Or disable the built-in scheduler in settings.yaml:")
            logger.warning("     scheduler:")
            logger.warning("       enabled: false")
        else:
            logger.warning(
                "A previous run may still be in progress. "
                "Wait for it to complete or check for stuck processes."
            )
        logger.warning("Exiting to prevent duplicate runs.")
        sys.exit(1)

    if scheduler_enabled:
        # Run in scheduler mode (long-lived process)
        from app.scheduler import DeleterrScheduler

        logger.info("Starting in scheduler mode")
        scheduler = DeleterrScheduler(config)
        scheduler.start()  # Blocks until shutdown
    else:
        # Run once and exit (for external schedulers like Ofelia or cron)
        logger.info("Running in single-run mode")
        deleterr = Deleterr(config)

        if deleterr.has_fatal_errors():
            hang_on_error(
                "All libraries failed due to configuration errors. "
                "Please check your settings.yaml and fix the errors above."
            )


if __name__ == "__main__":
    main()
