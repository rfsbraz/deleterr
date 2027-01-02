import os
import re
import time
import unicodedata
from datetime import datetime, timedelta
from itertools import groupby

import requests
from plexapi.server import PlexServer
from pyarr.exceptions import PyarrResourceNotFound, PyarrServerError

from app import logger
from app.constants import (
    ACTION_DELETE_UNMONITOR,
    ACTION_MOVE,
    COLLECTION_GROUP_KEY,
    MOVE_POLL_SECONDS,
    MOVE_TIMEOUT_SECONDS,
    PLEX_RATING_KEY,
)
from app.inclusions import InclusionIndex
from app.quality import (
    all_files_match,
    any_file_matches,
    library_quality_rules,
)
from app.modules.justwatch import JustWatch, JustWatchError
from app.modules.seerr import Seerr
from app.modules.watch_provider import create_watch_provider
from app.modules.imdb import Imdb
from app.modules.mdblist import Mdblist
from app.modules.plex_watchlist import PlexWatchlist, provider_ids_from_guid
from app.modules.trakt import Trakt
from app.utils import normalize_path, parse_size_to_bytes, path_is_under, print_readable_freed_space


def keeps_arr_entry(library):
    """True if the library unmonitors items and deletes only their files (action_mode delete_unmonitor)."""
    return library.get("action_mode") == ACTION_DELETE_UNMONITOR


def moves_to_archive(library):
    """True if the library moves items to an archive root folder (action_mode move)."""
    return library.get("action_mode") == ACTION_MOVE


def move_root_folder(library):
    """The archive root folder for a move library, or None."""
    move = library.get("move") or {}
    root = move.get("root_folder") if isinstance(move, dict) else None
    return root.strip() if isinstance(root, str) and root.strip() else None


def library_root_folder(library):
    """Root folder this library is limited to, if any.

    An omitted value means the library is not limited. An explicitly configured
    empty, whitespace-only, or non-string value is invalid and matches nothing,
    so a delete rule cannot fall back to the whole library.
    """
    if "root_folder" not in library or library.get("root_folder") is None:
        return None
    root = library.get("root_folder")
    if isinstance(root, str) and root.strip():
        return root.strip()
    return ""


def item_in_root_folder(media_data, root_folder):
    """True if a Radarr movie or Sonarr series already lives under ``root_folder``."""
    return path_is_under(media_data.get("path"), root_folder)


def movie_file_in_root_folder(media_data, root_folder):
    """True when Radarr reports a movie file path under ``root_folder``.

    Radarr builds that path from the movie's stored path, and it updates the
    stored path when a move is queued. The file path is therefore not proof
    that the files have arrived.
    """
    movie_file = media_data.get("movieFile") or {}
    file_path = movie_file.get("path")
    if not file_path:
        return None
    return path_is_under(file_path, root_folder)


def item_move_unfinished(media_data, root_folder):
    """True when Sonarr still reports a move that has not finished.

    Sonarr keeps the old path and sets ``pendingPath`` until the files arrive.
    Radarr updates the movie path, and the movie file path derived from it,
    as soon as the move is queued, so those paths cannot show completion.
    """
    if not root_folder or not isinstance(media_data, dict):
        return False
    return bool(media_data.get("pendingPath"))


def _command_id(command):
    """Radarr command id, or 0 when the command has no usable id."""
    try:
        return int(command.get("id") or 0)
    except (TypeError, ValueError):
        return 0


def _command_moves_movie(command, movie_id):
    """True if a Radarr command is the bulk move for ``movie_id``."""
    if not isinstance(command, dict):
        return False
    name = str(command.get("name") or command.get("commandName") or "").replace(" ", "").lower()
    # Radarr labels the queued command "Bulk Move Movie".
    if "bulkmovemovie" not in name and not ("move" in name and "movie" in name):
        return False
    body = command.get("body") or {}
    movies = body.get("movies") or []
    for movie in movies:
        if isinstance(movie, dict) and movie.get("movieId") == movie_id:
            return True
        if movie == movie_id:
            return True
    movie_ids = body.get("movieIds") or []
    return movie_id in movie_ids


def _radarr_command_status(command):
    """Map a Radarr command status to failed, running, or completed."""
    status = str(command.get("status") or "").lower()
    if status in {"failed", "aborted", "cancelled", "canceled", "orphaned"}:
        return "failed"
    if status in {"queued", "started"}:
        return "running"
    if status == "completed":
        return "completed"
    return "running"


def _radarr_move_destination(command):
    """Destination root folder of a Radarr bulk move, if the command names one."""
    body = command.get("body") or {}
    if not isinstance(body, dict):
        return None
    destination = body.get("destinationRootFolder") or body.get("rootFolderPath")
    if isinstance(destination, str) and destination.strip():
        return destination.strip()
    return None


def radarr_move_targets_root(command, media_data, root_folder):
    """True if this Radarr move is headed for ``root_folder``.

    Radarr records the destination on the command. When that field is missing,
    the movie path is the fallback: Radarr updates it to the destination as
    soon as the move is queued.
    """
    if not root_folder or not isinstance(command, dict):
        return False
    destination = _radarr_move_destination(command)
    if destination:
        return path_is_under(destination, root_folder)
    return item_in_root_folder(media_data or {}, root_folder)


def archive_move_rule_id(library):
    """Stable identity for the rule that started an archive move.

    Two rules can share a Plex library name, an instance, and an archive root
    while differing by ``series_type`` or an explicit ``id``. The library name
    alone cannot tell those rules apart.
    """
    explicit = library.get("id")
    if explicit is not None and str(explicit).strip():
        base = str(explicit).strip()
    else:
        from app.state import _rule_fingerprint

        base = _rule_fingerprint(library)
    if library.get("_archive_stage") and not base.endswith("-archive"):
        return f"{base}-archive"
    return base


def destination_movie_file_missing(media_data, root_folder):
    """True when the archive root is visible here and the movie file is not there.

    Radarr updates the stored movie path, and the movie-file path derived from
    it, when a move is queued. A completed command can also finish without
    moving anything if the source folder is gone. When this process can see the
    archive root, the destination file has to exist before the move counts.
    When the archive root is not visible, the command result is all this
    process can check.
    """
    if not root_folder or not isinstance(media_data, dict):
        return False
    if not os.path.isdir(root_folder):
        return False
    movie_file = media_data.get("movieFile") or {}
    file_path = movie_file.get("path") if isinstance(movie_file, dict) else None
    # A poster or .nfo in the folder is not the movie. Only the reported file counts.
    return not (file_path and os.path.isfile(file_path))


def archive_leaving_soon_id(library):
    """Stable Leaving Soon id for the archive-delete stage of ``library``."""
    explicit = library.get("id")
    if explicit is not None and str(explicit).strip():
        base = str(explicit).strip()
    else:
        from app.state import _rule_fingerprint

        base = _rule_fingerprint(library)
    return f"{base}-archive"


def archive_delete_library(library):
    """A delete rule for items already in the archive, or None when no second stage is set.

    Same-library second stage: ``move.last_watched_threshold`` and/or
    ``move.added_at_threshold`` delete items that already sit in ``move.root_folder``.
    """
    if not moves_to_archive(library):
        return None
    move = library.get("move") or {}
    last_watched = move.get("last_watched_threshold")
    added_at = move.get("added_at_threshold")
    if last_watched is None and added_at is None:
        return None
    archive = {
        **library,
        "action_mode": "delete",
        "root_folder": move_root_folder(library),
    }
    archive.pop("move", None)
    archive["_archive_stage"] = True
    archive["_parent_id"] = library.get("id")
    if library.get("leaving_soon"):
        # Keep the warning period, but store archive timers apart from the move stage.
        # Use the parent's instance fingerprint when it has no explicit id, so two
        # libraries that share a Plex name do not share one archive state key.
        archive["id"] = archive_leaving_soon_id(library)
    if last_watched is not None:
        archive["last_watched_threshold"] = last_watched
    else:
        archive.pop("last_watched_threshold", None)
    if added_at is not None:
        archive["added_at_threshold"] = added_at
    else:
        archive.pop("added_at_threshold", None)
    return archive


def movie_file_id(radarr_movie):
    """The id of a Radarr movie's file, or None. Older Radarr versions only send it inside movieFile."""
    return radarr_movie.get("movieFileId") or (radarr_movie.get("movieFile") or {}).get("id")


def has_files(media_data):
    """True if a Radarr movie or Sonarr series still has files on disk."""
    return bool(movie_file_id(media_data)) or (media_data.get("statistics") or {}).get("episodeFileCount", 0) > 0

DEFAULT_MAX_ACTIONS_PER_RUN = 10
DEFAULT_SONARR_SERIES_TYPE = "standard"


def parse_leaving_soon_duration(duration_str):
    """
    Parse a duration string into a timedelta.

    Supported formats:
        '7d'  -> 7 days
        '24h' -> 24 hours
        '30d' -> 30 days

    Args:
        duration_str: Duration string like '7d' or '24h'

    Returns:
        timedelta for the parsed duration

    Raises:
        ValueError: If the format is invalid
    """
    if not duration_str or not isinstance(duration_str, str):
        raise ValueError(f"Invalid duration: {duration_str!r}")

    duration_str = duration_str.strip().lower()
    match = re.fullmatch(r"(\d+)\s*([dh])", duration_str)
    if not match:
        raise ValueError(
            f"Invalid duration format: '{duration_str}'. "
            "Use '<number>d' for days or '<number>h' for hours (e.g., '7d', '24h')"
        )

    value = int(match.group(1))
    unit = match.group(2)

    if value <= 0:
        raise ValueError(f"Duration must be positive, got: '{duration_str}'")

    if unit == "d":
        return timedelta(days=value)
    else:  # 'h'
        return timedelta(hours=value)


def compute_deletion_date(duration_str=None, schedule=None, tagged_at=None):
    """
    Compute the expected deletion date for leaving soon items.

    Priority:
        1. If duration is set, use tagged_at + duration (or now + duration for new items)
        2. If schedule is available, compute next fire time from schedule
        3. Otherwise, return None (no date available)

    Args:
        duration_str: Optional duration string like '7d' or '24h'
        schedule: Optional schedule string (cron expression or preset)
        tagged_at: Optional datetime when the item was tagged.
                   If provided, deletion date = tagged_at + duration.
                   If None, deletion date = now + duration (new items).

    Returns:
        datetime of expected deletion, or None if not determinable
    """
    now = datetime.now()

    # Priority 1: Explicit duration
    if duration_str:
        try:
            delta = parse_leaving_soon_duration(duration_str)
            base_time = tagged_at if tagged_at is not None else now
            return base_time + delta
        except ValueError as e:
            logger.warning(f"Invalid leaving_soon duration '{duration_str}': {e}")
            # Fall through to schedule-based calculation

    # Priority 2: Derive from schedule
    if schedule:
        try:
            from app.scheduler import SCHEDULE_PRESETS
            from apscheduler.triggers.cron import CronTrigger

            # Resolve preset to cron expression
            cron_expr = SCHEDULE_PRESETS.get(schedule.lower(), schedule)
            parts = cron_expr.split()
            if len(parts) == 5:
                minute, hour, day, month, day_of_week = parts
                trigger = CronTrigger(
                    minute=minute,
                    hour=hour,
                    day=day,
                    month=month,
                    day_of_week=day_of_week,
                )
                next_fire = trigger.get_next_fire_time(None, now)
                if next_fire:
                    # Strip timezone info for consistency with duration-based dates
                    return next_fire.replace(tzinfo=None)
        except Exception as e:
            logger.debug(f"Could not compute deletion date from schedule '{schedule}': {e}")

    return None


# Per-item countdown labels written when leaving_soon.labels.days_left is on.
# Exact match only, so a user label such as leaving-soon or leaving-7days is never touched.
DAYS_LEFT_LABEL_PATTERN = re.compile(r"^leaving-[0-9]+d$")


def days_left_label_name(days):
    """Return the leaving-<N>d label for a whole-day countdown, clamped at 0."""
    return f"leaving-{max(0, int(days))}d"


def is_days_left_label(tag):
    """True when tag is exactly leaving-<N>d."""
    return bool(tag) and DAYS_LEFT_LABEL_PATTERN.fullmatch(str(tag)) is not None


def compute_days_left(deadline, now=None):
    """Whole days remaining until deadline, using Leaving Soon's 1-hour tolerance.

    Returns None when no deadline is available. The same one-hour slack used
    for due-date checks keeps a newly tagged 7d item at leaving-7d and keeps
    day-boundary jitter from flipping the label. Deletion day and overdue
    items report 0 so the label is leaving-0d.
    """
    if deadline is None:
        return None
    now = now or datetime.now()
    remaining = deadline - now + timedelta(hours=1)
    return max(0, int(remaining.total_seconds() // 86400))


def item_leaving_soon_deadline(duration_str=None, schedule=None, tagged_at=None):
    """Deadline used for a days-left label, matching notifications and collection dates."""
    return compute_deletion_date(
        duration_str=duration_str, schedule=schedule, tagged_at=tagged_at
    )


def normalize_title(title: str) -> str:
    """
    Normalize a title for matching purposes.

    Handles common variations in titles:
    - Strips punctuation (colons, dashes, apostrophes, etc.)
    - Normalizes whitespace
    - Handles articles ("The", "A", "An") at end of title (e.g., "Title, The" -> "the title")
    - Converts to lowercase
    - Normalizes unicode characters (accents, etc.)

    Args:
        title: The title to normalize

    Returns:
        Normalized title string for comparison
    """
    if not title:
        return ""

    # Normalize unicode characters (é -> e, ñ -> n, etc.)
    normalized = unicodedata.normalize("NFKD", title)
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))

    # Convert to lowercase
    normalized = normalized.lower()

    # Handle "Title, The" -> "the title" pattern (article at end of string only)
    # Must match at end of string to avoid false positives like ", and" in middle
    if normalized.endswith(", the"):
        normalized = "the " + normalized[:-5]
    elif normalized.endswith(", a"):
        normalized = "a " + normalized[:-3]
    elif normalized.endswith(", an"):
        normalized = "an " + normalized[:-4]

    # Remove punctuation (keep alphanumeric and spaces)
    normalized = re.sub(r"[^\w\s]", " ", normalized)

    # Normalize whitespace (multiple spaces -> single space, trim)
    normalized = " ".join(normalized.split())

    return normalized


class PlexLibraryIndex:
    """
    Index for O(1) lookups of Plex media items by various identifiers.

    Instead of iterating through the entire library for each lookup (O(n*m)),
    this class builds dictionaries once and provides O(1) lookups thereafter.
    """

    def __init__(self, plex_guid_item_pair):
        """
        Build indices from plex_guid_item_pair list.

        Args:
            plex_guid_item_pair: List of (guids, plex_media_item) tuples
        """
        self.by_tmdb_id = {}
        self.by_tvdb_id = {}
        self.by_imdb_id = {}
        self.by_guid = {}
        self.by_title_year = {}  # Key: (lowercase_title, year)
        self.by_normalized_title_year = {}  # Key: (normalized_title, year) for fuzzy matching
        self.by_filename = {}  # Key: normalized filename (without path/extension)
        self._plex_guid_item_pair = plex_guid_item_pair

        self._build_indices()

    def _normalize_imdb_id(self, imdb_id: str) -> str:
        """Normalize IMDB ID to include 'tt' prefix (lowercase)."""
        if not imdb_id:
            return ""
        imdb_id = str(imdb_id).strip().lower()
        if imdb_id.startswith("tt"):
            return imdb_id
        # Add tt prefix if it's just digits
        if imdb_id.isdigit():
            return f"tt{imdb_id}"
        return imdb_id

    def _extract_filename(self, plex_media_item) -> str:
        """Extract normalized filename from Plex media item."""
        try:
            # Get the first media part's file path
            for media in getattr(plex_media_item, 'media', []):
                for part in getattr(media, 'parts', []):
                    if hasattr(part, 'file') and part.file:
                        # Extract just the filename, normalize it
                        import os
                        filename = os.path.basename(part.file)
                        # Remove extension and normalize
                        name_without_ext = os.path.splitext(filename)[0]
                        return normalize_title(name_without_ext)
        except Exception:
            pass
        return ""

    def _build_indices(self):
        """Build all lookup indices in a single pass through the library."""
        for guids, plex_media_item in self._plex_guid_item_pair:
            # Index by each GUID
            for guid in guids:
                self.by_guid[guid] = plex_media_item

                # Extract and index specific ID types
                if "tmdb://" in guid:
                    tmdb_id = guid.split("tmdb://")[-1].split("?")[0]
                    self.by_tmdb_id[tmdb_id] = plex_media_item
                elif "tvdb://" in guid:
                    tvdb_id = guid.split("tvdb://")[-1].split("?")[0]
                    self.by_tvdb_id[tvdb_id] = plex_media_item
                elif "imdb://" in guid:
                    imdb_id = guid.split("imdb://")[-1].split("?")[0]
                    # Store both with and without tt prefix for flexible matching
                    normalized_imdb = self._normalize_imdb_id(imdb_id)
                    self.by_imdb_id[imdb_id] = plex_media_item
                    if normalized_imdb != imdb_id:
                        self.by_imdb_id[normalized_imdb] = plex_media_item

            # Index by title + year (exact lowercase match)
            if plex_media_item.title and plex_media_item.year:
                key = (plex_media_item.title.lower(), plex_media_item.year)
                if key not in self.by_title_year:
                    self.by_title_year[key] = plex_media_item

                # Also index by normalized title for fuzzy matching
                normalized_key = (normalize_title(plex_media_item.title), plex_media_item.year)
                if normalized_key not in self.by_normalized_title_year:
                    self.by_normalized_title_year[normalized_key] = plex_media_item

            # Index by filename for file-based matching
            filename = self._extract_filename(plex_media_item)
            if filename and filename not in self.by_filename:
                self.by_filename[filename] = plex_media_item

    def find_by_tmdb_id(self, tmdb_id):
        """Find item by TMDB ID. O(1) lookup."""
        return self.by_tmdb_id.get(str(tmdb_id))

    def find_by_tvdb_id(self, tvdb_id):
        """Find item by TVDB ID. O(1) lookup."""
        return self.by_tvdb_id.get(str(tvdb_id))

    def find_by_imdb_id(self, imdb_id):
        """Find item by IMDB ID. O(1) lookup. Handles both with/without 'tt' prefix."""
        if not imdb_id:
            return None
        imdb_str = str(imdb_id)
        # Try exact match first
        result = self.by_imdb_id.get(imdb_str)
        if result:
            return result
        # Try normalized version (with tt prefix)
        normalized = self._normalize_imdb_id(imdb_str)
        return self.by_imdb_id.get(normalized)

    def find_by_filename(self, path_or_filename):
        """Find item by filename. O(1) lookup after normalization."""
        if not path_or_filename:
            return None
        import os
        # Extract just the filename if a full path is provided
        filename = os.path.basename(path_or_filename)
        # Remove extension and normalize
        name_without_ext = os.path.splitext(filename)[0]
        normalized = normalize_title(name_without_ext)
        return self.by_filename.get(normalized)

    def find_by_guid(self, guid):
        """Find item by GUID. O(1) lookup."""
        # Direct lookup first
        if guid in self.by_guid:
            return self.by_guid[guid]

        # Check if guid is contained in any stored guid
        for stored_guid, item in self.by_guid.items():
            if guid in stored_guid:
                return item
        return None

    def find_by_title_and_year(self, title, year, alternate_titles=None, original_title=None):
        """
        Find item by title and year. O(1) for exact match, falls back to normalized matching.

        Matching strategy (in order):
        1. Exact lowercase title + year match
        2. Exact lowercase title + year with ±2 year tolerance
        3. Title with year in parentheses pattern
        4. Normalized title matching (strips punctuation, handles articles)
        5. Normalized title with ±2 year tolerance

        Args:
            title: Primary title to search for
            year: Release year
            alternate_titles: List of alternate titles to try
            original_title: Original language title (e.g., for foreign films)

        Returns:
            Plex media item or None
        """
        if alternate_titles is None:
            alternate_titles = []

        # Build list of all titles to try (includes original title if provided)
        # Filter out None values to prevent AttributeError on .lower()
        all_titles = [t for t in [title] + alternate_titles if t is not None]
        if original_title and original_title not in all_titles:
            all_titles.append(original_title)

        # Phase 1: Try exact lowercase matching
        for t in all_titles:
            if year:
                # Exact match
                key = (t.lower(), year)
                if key in self.by_title_year:
                    return self.by_title_year[key]

                # Allow 2 years difference
                for year_offset in [-1, 1, -2, 2]:
                    key = (t.lower(), year + year_offset)
                    if key in self.by_title_year:
                        return self.by_title_year[key]

            # Try title with year in parentheses
            title_with_year = f"{t.lower()} ({year})"
            for (stored_title, stored_year), item in self.by_title_year.items():
                if stored_title == title_with_year:
                    return item

        # Phase 2: Try normalized title matching (handles punctuation, articles, etc.)
        for t in all_titles:
            normalized_t = normalize_title(t)
            if year:
                # Exact normalized match
                key = (normalized_t, year)
                if key in self.by_normalized_title_year:
                    logger.debug(f"Matched '{t}' via normalized title: '{normalized_t}'")
                    return self.by_normalized_title_year[key]

                # Allow 2 years difference with normalized title
                for year_offset in [-1, 1, -2, 2]:
                    key = (normalized_t, year + year_offset)
                    if key in self.by_normalized_title_year:
                        logger.debug(
                            f"Matched '{t}' via normalized title with year offset: "
                            f"'{normalized_t}' (year {year} -> {year + year_offset})"
                        )
                        return self.by_normalized_title_year[key]

        return None

    def get_plex_guid_item_pair(self):
        """Return the original plex_guid_item_pair for backward compatibility."""
        return self._plex_guid_item_pair


# Sentinel: Plex collection membership could not be loaded (#321)
COLLECTIONS_UNAVAILABLE = object()


def take_batch(candidates, limit, allow_oversized=True):
    """First ``limit`` candidates without splitting a collection group (#425).

    A group that does not fit in the remaining slots waits for the next run.
    A group larger than ``limit`` goes alone when it comes first, unless
    ``allow_oversized`` is False (other items already fill the cycle).
    """
    if limit is None:
        return list(candidates)
    if limit <= 0:
        return []
    batch = []
    for _, group in groupby(candidates, key=lambda m: m.get(COLLECTION_GROUP_KEY) or id(m)):
        group = list(group)
        if (batch or not allow_oversized) and len(batch) + len(group) > limit:
            break
        batch.extend(group)
    return batch


def whole_groups_only(selected, candidates):
    """Drop selected movies whose collection group is only partly selected (#425)."""
    chosen = {id(m) for m in selected}
    partial = {
        m[COLLECTION_GROUP_KEY] for m in candidates
        if m.get(COLLECTION_GROUP_KEY) and id(m) not in chosen
    }
    return [m for m in selected if m.get(COLLECTION_GROUP_KEY) not in partial]


def collection_info(media_data):
    """Log text for a movie that is deleted together with a Plex collection."""
    label = media_data.get(COLLECTION_GROUP_KEY)
    return f"collection: {label}" if label else None


class MediaCleaner:
    # Set by a dry run report to learn why each title was kept or caught (see app/report.py)
    report = None
    _report_library = None
    _full_item_match = None  # the tag exclusion that matched on the full Plex item, if one did
    # Set by --apply so only titles in the plan can be deleted or moved (see app/plan.py)
    plan = None

    def __init__(self, config, media_server=None):
        self.config = config
        self.media_server = media_server

        self.watched_collections = set()
        # Collection membership for the library being processed (#321):
        # None = not loaded (fall back to item.collections),
        # COLLECTIONS_UNAVAILABLE = fetch failed (fail safe), else
        # {ratingKey: {collection titles}}.
        self._collection_membership = None
        self._collection_membership_library = None
        # True when a Plex metadata reload failed during the current rule scan.
        # The title is skipped, but that is not proof it stopped matching.
        self._metadata_reload_failed = False
        self._justwatch_instances = {}  # Cache for JustWatch instances per country
        # (instance, id) of items whose files delete_unmonitor deleted in this run. Their
        # entries still exist, so another rule on the same instance would match them again.
        self.files_deleted = set()
        # (instance, id) of items moved to an archive root folder in this run.
        self.files_moved = set()
        self.last_moved = []
        self.last_archive_deleted = []
        # Radarr command lists, keyed by instance. One fetch covers a whole
        # library pass; a wait refreshes the list while a move is running.
        self._radarr_command_lists = {}
        self.state_manager = None
        # (id(instance), media id) -> file list, or None when the lookup failed.
        self._quality_files = {}

        # Setup connections
        # SSL verification is disabled by default for self-signed certificates
        # Set ssl_verify: true in config for secure connections
        ssl_verify = config.settings.get("ssl_verify", False)

        self.watch_provider = create_watch_provider(config, ssl_verify=ssl_verify)

        self.trakt = Trakt(
            config.settings.get("trakt", {}).get("client_id"),
            config.settings.get("trakt", {}).get("client_secret"),
        )

        # Initialize Mdblist if configured
        mdblist_config = config.settings.get("mdblist", {})
        if mdblist_config.get("api_key"):
            self.mdblist = Mdblist(
                mdblist_config.get("api_key"),
                ssl_verify=ssl_verify,
            )
        else:
            self.mdblist = None

        # Public IMDb and GitHub calls always verify TLS. Do not pass the
        # local-service ssl_verify setting through.
        self.imdb = Imdb()

        # Initialize Seerr if configured
        seerr_config = config.settings.get("seerr", {})
        if seerr_config.get("url") and seerr_config.get("api_key"):
            self.seerr = Seerr(
                seerr_config.get("url"),
                seerr_config.get("api_key"),
                ssl_verify=ssl_verify,
            )
        else:
            self.seerr = None

        # Configure session with SSL verification setting
        session = requests.Session()
        session.verify = ssl_verify

        self.plex = PlexServer(
            config.settings.get("plex").get("url"),
            config.settings.get("plex").get("token"),
            timeout=120,
            session=session,
        )
        self.plex_watchlist = PlexWatchlist(
            config.settings.get("plex").get("token"), self.plex.machineIdentifier
        )

    def get_justwatch_instance(self, library):
        """
        Get or create a JustWatch instance for the given library.

        Returns None if JustWatch is not configured for this library.
        """
        jw_config = library.get("exclude", {}).get("justwatch", {})
        if not jw_config:
            return None

        # Get country from library config or global config
        global_jw = self.config.settings.get("justwatch", {})
        country = jw_config.get("country") or global_jw.get("country")
        language = jw_config.get("language") or global_jw.get("language", "en")

        if not country:
            return None

        # Cache JustWatch instances by country+language
        cache_key = f"{country}:{language}"
        if cache_key not in self._justwatch_instances:
            logger.debug(f"Creating JustWatch instance for {country}/{language}")
            self._justwatch_instances[cache_key] = JustWatch(country, language)

        return self._justwatch_instances[cache_key]

    def get_trakt_items(self, media_type, library):
        return self.trakt.get_all_items_for_url(
            media_type, library.get("exclude", {}).get("trakt", {})
        )

    def get_mdblist_items(self, media_type, library):
        mdblist_config = library.get("exclude", {}).get("mdblist", {})
        if not mdblist_config or not self.mdblist:
            return {}
        return self.mdblist.get_all_items_for_url(media_type, mdblist_config)

    def get_imdb_items(self, media_type, library):
        imdb_config = library.get("exclude", {}).get("imdb", {})
        if not imdb_config or not imdb_config.get("lists"):
            return {}
        return self.imdb.get_all_items_for_url(media_type, imdb_config)

    def get_plex_watchlist_items(self, media_type, library):
        if not (library.get("exclude") or {}).get("plex_watchlist"):
            return {}
        return self.plex_watchlist.get_items(media_type)

    def get_plex_library(self, library):
        return self.plex.library.section(library.get("name"))

    def get_show_activity(self, library, plex_library):
        return self.watch_provider.get_activity(
            plex_library.key,
            library_items=list(plex_library.all()),
        )

    def get_movie_activity(self, library, movies_library):
        return self.watch_provider.get_activity(
            movies_library.key,
            library_items=list(movies_library.all()),
        )

    @staticmethod
    def _library_uses_watch_rules(library):
        """True when deletion decisions for this library depend on watch data
        in the dangerous direction (empty data => everything actionable).

        watch_status: watched already fails safe on empty data (nothing
        matches), so it does not need the guard.
        """
        return (
            library.get("watch_status") == "unwatched"
            or library.get("last_watched_threshold") is not None
            or bool(library.get("apply_last_watch_threshold_to_collections"))
        )

    def guard_empty_watch_activity(self, library, activity, library_size):
        """Refuse to act on a non-empty library with zero watch activity.

        An empty activity set makes find_watched_data return None for every
        item, bypassing last_watched_threshold and the unwatched check - one
        degraded Tautulli response (DB rebuild, section mismatch, empty auth
        result) would mass-delete recently watched content. Fail safe instead.

        Genuinely never-watched libraries can opt out with
        allow_empty_watch_history: true.
        """
        if activity or not library_size:
            return
        if not self._library_uses_watch_rules(library):
            return
        if library.get("allow_empty_watch_history", False):
            logger.warning(
                f"Library '{library.get('name')}' has no watch history but "
                f"allow_empty_watch_history is set - treating all "
                f"{library_size} items as unwatched."
            )
            return
        raise WatchDataError(
            f"No watch history returned for library '{library.get('name')}' "
            f"({library_size} items). Treating every item as unwatched could "
            f"mass-delete watched content, so this library is skipped. If the "
            f"library really has never been watched, set "
            f"allow_empty_watch_history: true for it."
        )

    def filter_shows(self, library, unfiltered_all_show_data):
        wanted = library.get("series_type", DEFAULT_SONARR_SERIES_TYPE)
        kept = []
        for show in unfiltered_all_show_data:
            if show["seriesType"] == wanted:
                kept.append(show)
            else:
                # Apply re-checks every planned title. A series-type mismatch
                # is a skip, not an unfinished action.
                self._plan_note(
                    library, show, f"series_type: {show.get('seriesType')}"
                )
        return kept

    def get_ordered_candidates(self, library, media_instance, media_type, all_data=None):
        """
        Return media items that currently match this library's deletion rules,
        in the order the library's ``sort`` config produces.

        Reuses :meth:`process_library_rules` unchanged, so exclusions, genres,
        Trakt/mdblist/IMDb lists, Plex watchlists, ``last_watched_threshold`` and
        ``added_at_threshold`` are all honored. Neither ``max_actions_per_run`` nor
        the per-library disk gate is applied - the caller (on-demand cleanup)
        decides how many to consume.

        Args:
            library: Library configuration dict
            media_instance: Radarr or Sonarr instance
            media_type: 'movie' or 'show'
            all_data: Unfiltered Sonarr series list (shows only). Fetched from the
                instance when omitted.

        Returns:
            List of media dicts in the library's sort order. Each item carries
            ``path`` and its size (``sizeOnDisk`` for movies, ``statistics.sizeOnDisk``
            for shows), which on-demand cleanup uses for disk mapping and accounting.
        """
        plex_library = self.get_plex_library(library)

        if media_type == "movie":
            trakt_items = self.get_trakt_items("movie", library)
            mdblist_items = self.get_mdblist_items("movie", library)
            imdb_items = self.get_imdb_items("movie", library)
            plex_watchlist_items = self.get_plex_watchlist_items("movie", library)
            activity = self.get_movie_activity(library, plex_library)
            self.guard_empty_watch_activity(library, activity, plex_library.totalSize)
            media_data = media_instance.get_movies()
            instance_kwargs = {"radarr_instance": media_instance}
        else:
            if all_data is None:
                all_data = media_instance.get_series()
            media_data = self.filter_shows(library, all_data)
            trakt_items = self.get_trakt_items("show", library)
            mdblist_items = self.get_mdblist_items("show", library)
            imdb_items = self.get_imdb_items("show", library)
            plex_watchlist_items = self.get_plex_watchlist_items("show", library)
            activity = self.get_show_activity(library, plex_library)
            self.guard_empty_watch_activity(library, activity, plex_library.totalSize)
            instance_kwargs = {"sonarr_instance": media_instance}

        return list(
            self.process_library_rules(
                library, plex_library, media_data, activity, trakt_items,
                mdblist_items=mdblist_items, imdb_items=imdb_items,
                plex_watchlist_items=plex_watchlist_items, **instance_kwargs
            )
        )

    def process_library(self, library, sonarr_instance, unfiltered_all_show_data):
        """
        Process a Sonarr library.

        Returns:
            tuple: (saved_space, deleted_items, preview_candidates) where:
                - saved_space: bytes freed by deletions
                - deleted_items: list of show data that was deleted
                - preview_candidates: list of shows that would be deleted next
        """
        if not library.get("_archive_stage"):
            self.last_moved = []
            self.last_archive_deleted = []
        recovered_space, recovered = self.recover_outstanding_archive_moves(
            library, sonarr_instance, "show", unfiltered_all_show_data
        )
        recovered_space, recovered = self._plan_recovered(library, recovered_space, recovered)
        if not library_meets_disk_space_threshold(library, sonarr_instance):
            self._note_disk_threshold(library)
            if recovered:
                self.last_moved = list(recovered)
                self._forget_recovered_moves(
                    library, "show", sonarr_instance, recovered
                )
                return recovered_space, recovered, []
            return 0, [], []

        all_show_data = self.filter_shows(library, unfiltered_all_show_data)
        logger.info(
            f"Instance has {len(all_show_data)} items to process of type "
            f"'{library.get('series_type', DEFAULT_SONARR_SERIES_TYPE)}'"
        )

        if not all_show_data:
            if recovered:
                self.last_moved = list(recovered)
                self._forget_recovered_moves(library, "show", sonarr_instance, recovered)
                return recovered_space, recovered, []
            return 0, [], []

        max_actions_per_run = _get_config_value(
            library, "max_actions_per_run", DEFAULT_MAX_ACTIONS_PER_RUN
        )

        # Determine preview limit: explicit value, or default to max_actions_per_run
        preview_next = library.get("preview_next")
        if preview_next is None:
            preview_next = max_actions_per_run or 0

        library_name = library.get('name')
        logger.debug(f"Fetching Plex library '{library_name}'...")
        plex_library = self.get_plex_library(library)
        logger.info(f"Plex library loaded ({plex_library.totalSize} items)")

        trakt_items = self.get_trakt_items("show", library)
        logger.info(f"Got {len(trakt_items)} trakt items to exclude")

        mdblist_items = self.get_mdblist_items("show", library)
        if mdblist_items:
            logger.info(f"Got {len(mdblist_items)} mdblist items to exclude")

        imdb_items = self.get_imdb_items("show", library)
        if imdb_items:
            logger.info(f"Got {len(imdb_items)} imdb items to exclude")

        plex_watchlist_items = self.get_plex_watchlist_items("show", library)
        if plex_watchlist_items:
            logger.info("Plex watchlist exclusion is enabled for this library")

        show_activity = self.get_show_activity(library, plex_library)
        logger.info(f"Got {len(show_activity)} items in tautulli activity")
        self.guard_empty_watch_activity(library, show_activity, plex_library.totalSize)

        library, max_actions_per_run = self._budget_after_recovery(
            library, max_actions_per_run, recovered
        )
        space, deleted, preview = self.process_shows(
            library,
            sonarr_instance,
            plex_library,
            all_show_data,
            show_activity,
            trakt_items,
            max_actions_per_run,
            preview_next,
            mdblist_items=mdblist_items,
            imdb_items=imdb_items,
            plex_watchlist_items=plex_watchlist_items,
        )
        space, deleted = self._include_recovered_moves(space, deleted, recovered_space, recovered)
        if recovered:
            self._forget_recovered_moves(
                library, "show", sonarr_instance, recovered
            )
        return self._with_archive_delete(
            library, space, deleted, preview,
            lambda archive: self.process_library(
                archive, sonarr_instance, sonarr_instance.get_series()
            ),
        )

    def process_shows(
            self,
            library,
            sonarr_instance,
            plex_library,
            all_show_data,
            show_activity,
            trakt_items,
            max_actions_per_run,
            preview_next=0,
            mdblist_items=None,
            imdb_items=None,
            plex_watchlist_items=None,
    ):
        """
        Process shows for deletion.

        Returns:
            tuple: (saved_space, deleted_items, preview_candidates)
        """
        if mdblist_items is None:
            mdblist_items = {}
        if imdb_items is None:
            imdb_items = {}
        if plex_watchlist_items is None:
            plex_watchlist_items = {}

        saved_space = 0
        actions_performed = 0
        deleted_items = []
        preview_candidates = []

        reconciled_space, reconciled_items = self._reconcile_pending_moves(
            library, sonarr_instance, all_show_data, "show"
        )
        reconciled_space, reconciled_items = self._plan_recovered(
            library, reconciled_space, reconciled_items
        )
        saved_space += reconciled_space
        deleted_items.extend(reconciled_items)
        actions_performed += len(reconciled_items)

        try:
            for sonarr_show in self.process_library_rules(
                    library, plex_library, all_show_data, show_activity, trakt_items,
                    sonarr_instance=sonarr_instance, mdblist_items=mdblist_items,
                    imdb_items=imdb_items, plex_watchlist_items=plex_watchlist_items,
            ):
                if library.get("_no_actions") or (
                    max_actions_per_run and actions_performed >= max_actions_per_run
                ):
                    # Apply must keep evaluating planned titles after the cap so
                    # a later retry still has the unacted rows in the plan file.
                    if self._plan_defer_if_applying(library, sonarr_show):
                        if preview_next > 0 and len(preview_candidates) < preview_next:
                            preview_candidates.append(sonarr_show)
                        continue
                    # Continue collecting preview candidates after hitting the limit
                    if preview_next > 0 and len(preview_candidates) < preview_next:
                        preview_candidates.append(sonarr_show)
                        continue
                    # Stop once we have enough preview candidates (or preview is disabled)
                    if len(preview_candidates) >= preview_next:
                        self._note_stopped_early(library)
                        break
                    logger.info(
                        f"Reached max actions per run ({max_actions_per_run}), stopping"
                    )
                    break

                freed = self.process_show(
                    library,
                    sonarr_instance,
                    sonarr_show,
                    actions_performed,
                    max_actions_per_run,
                )
                # A skipped deletion (e.g. episode file in use) is not counted as
                # freed space or a completed action, but the Sonarr attempt still
                # observes action_delay. A move is counted only after it finishes.
                if freed is not None:
                    saved_space += freed
                    deleted_items.append(sonarr_show)
                    actions_performed += 1

                if self.config.settings.get("action_delay"):
                    # sleep in seconds
                    time.sleep(self.config.settings.get("action_delay"))

        except Exception as error:
            if not deleted_items:
                raise
            self._scan_after_moves(library, deleted_items, sonarr_instance)
            raise PartialDeletionError(
                error, saved_space, deleted_items, moved=moves_to_archive(library)
            ) from error

        self._scan_after_moves(library, deleted_items, sonarr_instance)

        return saved_space, deleted_items, preview_candidates

    def process_show(
            self,
            library,
            sonarr_instance,
            sonarr_show,
            actions_performed,
            max_actions_per_run,
    ):
        disk_size = sonarr_show.get("statistics", {}).get("sizeOnDisk", 0)
        total_episodes = sonarr_show.get("statistics", {}).get("episodeFileCount", 0)

        is_dry_run = self.config.settings.get("dry_run", True)

        logger.log_deletion(
            title=sonarr_show["title"],
            size_bytes=disk_size,
            media_type="show",
            is_dry_run=is_dry_run,
            action_num=actions_performed,
            max_actions=max_actions_per_run,
            extra_info=f"{total_episodes} episodes",
            unmonitor=keeps_arr_entry(library),
            move=moves_to_archive(library),
        )

        if not is_dry_run:
            if not self.delete_show_if_allowed(
                library,
                sonarr_instance,
                sonarr_show,
            ):
                self._plan_action_failed(library, sonarr_show)
                return None

        return disk_size

    def delete_show_if_allowed(
            self,
            library,
            sonarr_instance,
            sonarr_show,
    ) -> bool:
        if moves_to_archive(library):
            return self.move_series_to_archive(library, sonarr_instance, sonarr_show)

        if not self.delete_series(
            sonarr_instance,
            sonarr_show,
            keep_entry=keeps_arr_entry(library),
            add_exclusion=library.get("add_list_exclusion_on_delete", False),
        ):
            return False

        # Update Seerr status after successful deletion
        self._update_seerr_status(library, sonarr_show, "tv")
        return True

    def _note_disk_threshold(self, library):
        if self.report is not None:
            self.report.note(
                library.get("name"),
                "disk_size_threshold: free space is above the threshold, so nothing is eligible this run",
            )

    def _note_stopped_early(self, library):
        if self.report is not None:
            self.report.note(
                library.get("name"),
                "stopped once the action and preview limits were filled, so later titles were not checked "
                "and are not listed in kept",
            )

    def process_library_movies(self, library, radarr_instance):
        """
        Process a Radarr library.

        Returns:
            tuple: (saved_space, deleted_items, preview_candidates) where:
                - saved_space: bytes freed by deletions
                - deleted_items: list of movie data that was deleted
                - preview_candidates: list of movies that would be deleted next
        """
        if not library.get("_archive_stage"):
            self.last_moved = []
            self.last_archive_deleted = []
        recovered_space, recovered = self.recover_outstanding_archive_moves(
            library, radarr_instance, "movie"
        )
        recovered_space, recovered = self._plan_recovered(library, recovered_space, recovered)
        if not library_meets_disk_space_threshold(library, radarr_instance):
            self._note_disk_threshold(library)
            if recovered:
                self.last_moved = list(recovered)
                self._forget_recovered_moves(
                    library, "movie", radarr_instance, recovered
                )
                return recovered_space, recovered, []
            return 0, [], []

        max_actions_per_run = _get_config_value(
            library, "max_actions_per_run", DEFAULT_MAX_ACTIONS_PER_RUN
        )

        # Determine preview limit: explicit value, or default to max_actions_per_run
        preview_next = library.get("preview_next")
        if preview_next is None:
            preview_next = max_actions_per_run or 0

        library_name = library.get('name')
        logger.debug(f"Fetching Plex library '{library_name}'...")
        movies_library = self.get_plex_library(library)
        logger.info(f"Plex library loaded ({movies_library.totalSize} items)")

        trakt_movies = self.get_trakt_items("movie", library)
        mdblist_movies = self.get_mdblist_items("movie", library)
        if mdblist_movies:
            logger.info(f"Got {len(mdblist_movies)} mdblist items to exclude")

        imdb_movies = self.get_imdb_items("movie", library)
        if imdb_movies:
            logger.info(f"Got {len(imdb_movies)} imdb items to exclude")

        plex_watchlist_movies = self.get_plex_watchlist_items("movie", library)
        if plex_watchlist_movies:
            logger.info("Plex watchlist exclusion is enabled for this library")

        movie_activity = self.get_movie_activity(library, movies_library)
        self.guard_empty_watch_activity(library, movie_activity, movies_library.totalSize)

        library, max_actions_per_run = self._budget_after_recovery(
            library, max_actions_per_run, recovered
        )
        space, deleted, preview = self.process_movies(
            library,
            radarr_instance,
            movies_library,
            movie_activity,
            trakt_movies,
            max_actions_per_run,
            preview_next,
            mdblist_items=mdblist_movies,
            imdb_items=imdb_movies,
            plex_watchlist_items=plex_watchlist_movies,
        )
        space, deleted = self._include_recovered_moves(space, deleted, recovered_space, recovered)
        if recovered:
            self._forget_recovered_moves(
                library, "movie", radarr_instance, recovered
            )
        return self._with_archive_delete(
            library, space, deleted, preview,
            lambda archive: self.process_library_movies(archive, radarr_instance),
        )

    def _with_archive_delete(self, library, space, deleted, preview, process_archive):
        """After a move pass, delete items already in the archive when a second stage is set.

        Returns moved items and archived deletions separately so the run summary
        can list them apart. ``deleted`` stays the items this library acted on
        for callers that only look at one list: moves first, then archive deletes.
        """
        if library.get("_archive_stage") or not moves_to_archive(library):
            if library.get("_archive_stage"):
                self.last_archive_deleted = list(deleted)
            else:
                self.last_moved = []
                self.last_archive_deleted = []
            return space, deleted, preview
        archive = archive_delete_library(library)
        moved = list(deleted)
        self.last_moved = moved
        self.last_archive_deleted = []
        if archive is None:
            return space, deleted, preview
        self._share_action_budget(library, archive, len(moved))
        logger.info(
            f"Checking archive root folder '{archive.get('root_folder')}' for library '{library.get('name')}'"
        )
        try:
            archive_space, archive_deleted, archive_preview = process_archive(archive)
        except PartialDeletionError as error:
            self.last_archive_deleted = list(error.deleted_items)
            raise
        self.last_archive_deleted = list(archive_deleted)
        preview = list(preview or []) + list(archive_preview or [])
        return space + archive_space, list(deleted) + list(archive_deleted), preview

    def _share_action_budget(self, library, archive, actions_used):
        """Give the archive stage only the actions the move stage did not use."""
        max_actions = _get_config_value(
            library, "max_actions_per_run", DEFAULT_MAX_ACTIONS_PER_RUN
        )
        preview_next = library.get("preview_next")
        if preview_next is None:
            preview_next = max_actions or 0
        archive["preview_next"] = preview_next
        if actions_used:
            archive["_prior_actions"] = actions_used
        if not max_actions:
            return
        remaining = max_actions - actions_used
        if remaining <= 0:
            archive["_no_actions"] = True
            archive["max_actions_per_run"] = max_actions
            return
        archive["max_actions_per_run"] = remaining

    def _budget_after_recovery(self, library, max_actions_per_run, recovered):
        """Count moves finished from an earlier run against this run's action limit."""
        if not recovered:
            return library, max_actions_per_run
        library = {**library, "_prior_actions": len(recovered)}
        if not max_actions_per_run:
            return library, max_actions_per_run
        remaining = max_actions_per_run - len(recovered)
        if remaining <= 0:
            library["_no_actions"] = True
            return library, max_actions_per_run
        return library, remaining

    def _include_recovered_moves(self, space, deleted, recovered_space, recovered):
        """Keep moves recovered before the disk gate in this library's result."""
        if not recovered:
            return space, deleted
        recovered_ids = {item.get("id") for item in recovered}
        merged = list(recovered) + [
            item for item in deleted if item.get("id") not in recovered_ids
        ]
        return space + recovered_space, merged

    def _scan_after_moves(self, library, moved_items, media_instance=None, forget=True):
        if moves_to_archive(library) and moved_items and not self.config.settings.get("dry_run", True):
            scanned = self.scan_plex_library(library)
            if scanned and forget and media_instance is not None:
                media_type = "movie" if library.get("radarr") else "show"
                self._forget_recorded_archive_moves(
                    library, media_type, media_instance, moved_items
                )
            return scanned
        return False

    def process_movies(
            self,
            library,
            radarr_instance,
            movies_library,
            movie_activity,
            trakt_movies,
            max_actions_per_run,
            preview_next=0,
            mdblist_items=None,
            imdb_items=None,
            plex_watchlist_items=None,
    ):
        """
        Process movies for deletion.

        Returns:
            tuple: (saved_space, deleted_items, preview_candidates)
        """
        if mdblist_items is None:
            mdblist_items = {}
        if imdb_items is None:
            imdb_items = {}
        if plex_watchlist_items is None:
            plex_watchlist_items = {}

        saved_space = 0
        actions_performed = 0
        deleted_items = []
        preview_candidates = []

        all_movie_data = radarr_instance.get_movies()
        if moves_to_archive(library):
            self._radarr_commands(radarr_instance, library.get("name", "Movies"), refresh=True)
        reconciled_space, reconciled_items = self._reconcile_pending_moves(
            library, radarr_instance, all_movie_data, "movie"
        )
        reconciled_space, reconciled_items = self._plan_recovered(
            library, reconciled_space, reconciled_items
        )
        saved_space += reconciled_space
        deleted_items.extend(reconciled_items)
        actions_performed += len(reconciled_items)

        try:
            candidates = self.process_library_rules(
                library, movies_library, all_movie_data, movie_activity, trakt_movies,
                radarr_instance=radarr_instance, mdblist_items=mdblist_items,
                imdb_items=imdb_items, plex_watchlist_items=plex_watchlist_items,
            )
            grouped = library.get("keep_collections_together")
            if grouped:
                candidates = list(candidates)
                if library.get("_no_actions"):
                    batch = []
                else:
                    remaining = None
                    if max_actions_per_run:
                        remaining = max(0, max_actions_per_run - actions_performed)
                    batch = take_batch(
                        candidates,
                        remaining if remaining is not None else len(candidates),
                        allow_oversized=(
                            actions_performed == 0 and not library.get("_prior_actions")
                        ),
                    )
                in_batch = {id(m) for m in batch}
                leftover = [m for m in candidates if id(m) not in in_batch]
                preview_candidates = take_batch(leftover, preview_next)
                for movie in leftover:
                    self._plan_defer_if_applying(library, movie)
                candidates = batch

            for radarr_movie in candidates:
                if not grouped and (
                    library.get("_no_actions")
                    or (max_actions_per_run and actions_performed >= max_actions_per_run)
                ):
                    # Apply must keep evaluating planned titles after the cap so
                    # a later retry still has the unacted rows in the plan file.
                    if self._plan_defer_if_applying(library, radarr_movie):
                        if preview_next > 0 and len(preview_candidates) < preview_next:
                            preview_candidates.append(radarr_movie)
                        continue
                    # Continue collecting preview candidates after hitting the limit
                    if preview_next > 0 and len(preview_candidates) < preview_next:
                        preview_candidates.append(radarr_movie)
                        continue
                    # Stop once we have enough preview candidates (or preview is disabled)
                    if len(preview_candidates) >= preview_next:
                        self._note_stopped_early(library)
                        break
                    logger.info(
                        f"Reached max actions per run ({max_actions_per_run}), stopping"
                    )
                    break

                freed = self.process_movie(
                    library,
                    radarr_instance,
                    radarr_movie,
                    actions_performed,
                    max_actions_per_run,
                )
                if freed is None:
                    continue
                saved_space += freed
                deleted_items.append(radarr_movie)
                actions_performed += 1

                if self.config.settings.get("action_delay"):
                    # sleep in seconds
                    time.sleep(self.config.settings.get("action_delay"))

        except Exception as error:
            if not deleted_items:
                raise
            self._scan_after_moves(library, deleted_items, radarr_instance)
            raise PartialDeletionError(
                error, saved_space, deleted_items, moved=moves_to_archive(library)
            ) from error

        self._scan_after_moves(library, deleted_items, radarr_instance)

        return saved_space, deleted_items, preview_candidates

    def process_movie(
            self,
            library,
            radarr_instance,
            radarr_movie,
            actions_performed,
            max_actions_per_run,
    ):
        disk_size = radarr_movie.get("sizeOnDisk", 0)

        is_dry_run = self.config.settings.get("dry_run", True)

        logger.log_deletion(
            title=radarr_movie["title"],
            size_bytes=disk_size,
            media_type="movie",
            is_dry_run=is_dry_run,
            action_num=actions_performed,
            max_actions=max_actions_per_run,
            extra_info=collection_info(radarr_movie),
            unmonitor=keeps_arr_entry(library),
            move=moves_to_archive(library),
        )

        if not is_dry_run:
            if not self.delete_movie_if_allowed(
                library,
                radarr_instance,
                radarr_movie,
            ):
                self._plan_action_failed(library, radarr_movie)
                return None

        return disk_size

    def delete_series(self, sonarr, sonarr_show, keep_entry=False, add_exclusion=False) -> bool:
        """
        Delete a series and its episode files from Sonarr.

        With keep_entry (action_mode delete_unmonitor) the series is unmonitored
        first and only its episode files are deleted, so the entry stays in Sonarr.
        If unmonitoring fails, nothing is deleted.

        add_exclusion asks Sonarr to add the series to its import list exclusions.
        It only applies when the series itself is removed.

        Returns:
            bool: True if the series was deleted, False if deletion was skipped
                because an episode file could not be deleted (callers must keep
                the item pending so it is retried on the next run).
        """
        if keep_entry:
            sonarr.unmonitor_series(sonarr_show["id"])

        # PyArr doesn't support deleting the series files, so we need to do it manually
        episodes = sonarr.get_episode(sonarr_show["id"], series=True)

        # Mark all episodes as unmonitored so they don't get re-downloaded while we're deleting them
        sonarr.upd_episode_monitor([episode["id"] for episode in episodes], False)

        # delete the files
        skip_deleting_show = False
        for episode in episodes:
            try:
                if episode["episodeFileId"] != 0:
                    sonarr.del_episode_file(episode["episodeFileId"])
            except PyarrResourceNotFound:
                # If the episode file doesn't exist, it's probably because it was already deleted by sonarr
                # Sometimes happens for multi-episode files - this is expected and not an error
                logger.debug(
                    f"Episode file already deleted for '{sonarr_show['title']}' (file ID: {episode['episodeFileId']})"
                )
            except PyarrServerError as e:
                # If the episode file is still in use or another server error, we can't delete the show
                error_msg = str(e).lower()
                if "in use" in error_msg or "locked" in error_msg:
                    logger.error(
                        f"Cannot delete '{sonarr_show['title']}': Episode file is in use (being played or downloaded). "
                        "Will retry on next run."
                    )
                else:
                    logger.error(
                        f"Sonarr error deleting episode file for '{sonarr_show['title']}': {e}. "
                        "Check Sonarr logs for details. Will retry on next run."
                    )
                skip_deleting_show = True
                break

        # delete the series
        if skip_deleting_show:
            logger.warning(
                f"Skipping deletion of '{sonarr_show['title']}' - will be deleted on the next run"
            )
            return False

        if keep_entry:
            self.files_deleted.add((sonarr, sonarr_show["id"]))
        else:
            sonarr.del_series(sonarr_show["id"], delete_files=True, add_exclusion=add_exclusion)
        return True

    def delete_movie_if_allowed(
            self,
            library,
            radarr_instance,
            radarr_movie,
    ) -> bool:
        if moves_to_archive(library):
            return self.move_movie_to_archive(library, radarr_instance, radarr_movie)

        if keeps_arr_entry(library):
            self.unmonitor_and_delete_movie_file(radarr_instance, radarr_movie)
        else:
            radarr_instance.del_movie(
                radarr_movie["id"],
                delete_files=True,
                add_exclusion=library.get("add_list_exclusion_on_delete", False),
            )

        # Update Seerr status after successful deletion
        self._update_seerr_status(library, radarr_movie, "movie")
        return True

    def unmonitor_and_delete_movie_file(self, radarr_instance, radarr_movie):
        """
        Unmonitor a movie, then delete its file. The entry stays in Radarr (action_mode delete_unmonitor).

        If unmonitoring fails, the error propagates and the file is kept, so Radarr
        cannot download the movie again before the next run retries.
        """
        radarr_instance.unmonitor_movie(radarr_movie["id"])

        file_id = movie_file_id(radarr_movie)
        if not file_id:
            logger.debug(f"'{radarr_movie['title']}' has no file in Radarr, only unmonitored it")
            return

        try:
            radarr_instance.del_movie_file(file_id)
        except PyarrResourceNotFound:
            logger.debug(
                f"Movie file already deleted for '{radarr_movie['title']}' (file ID: {file_id})"
            )
        self.files_deleted.add((radarr_instance, radarr_movie["id"]))

    def _archive_move_key(self, library, item_id, media_type):
        instance = library.get("radarr") or library.get("sonarr") or "unknown"
        return f"{instance}:{media_type}:{item_id}"

    def _parse_archive_move_key(self, key):
        """Split ``instance:media_type:item_id``. Instance names may contain colons."""
        parts = str(key).rsplit(":", 2)
        if len(parts) != 3 or not parts[0] or parts[1] not in {"movie", "show"}:
            return None
        try:
            return parts[0], parts[1], int(parts[2])
        except ValueError:
            return None

    def _archive_move_owned_by(self, library, payload, item=None):
        """True when this rule started the persisted move, including legacy records."""
        if not isinstance(payload, dict):
            return False
        recorded_rule = payload.get("rule")
        if recorded_rule:
            return recorded_rule == archive_move_rule_id(library)
        # Records written before rule identity was stored only have the Plex name.
        recorded_library = payload.get("library")
        if recorded_library and recorded_library != library.get("name"):
            return False
        if item is not None and library.get("sonarr") and item.get("seriesType"):
            expected = library.get("series_type") or "standard"
            if item.get("seriesType") != expected:
                return False
        return True

    def _archive_move_belongs_elsewhere(self, library, item_id, media_type, root_folder, outstanding, item=None):
        """True when the persisted move was started by another rule or archive root."""
        payload = outstanding.get(self._archive_move_key(library, item_id, media_type))
        if not isinstance(payload, dict):
            return False
        stored_root = payload.get("root_folder")
        if stored_root and normalize_path(stored_root) != normalize_path(root_folder):
            return True
        return not self._archive_move_owned_by(library, payload, item)

    def _state(self):
        if self.state_manager is None:
            from app.state import StateManager

            self.state_manager = StateManager()
        return self.state_manager

    def _remember_archive_move(self, library, item_id, media_type):
        if self.config.settings.get("dry_run", True):
            return
        self._state().remember_archive_move(
            self._archive_move_key(library, item_id, media_type),
            {
                "root_folder": move_root_folder(library),
                "media_type": media_type,
                "library": library.get("name"),
                "rule": archive_move_rule_id(library),
            },
        )

    def _forget_recorded_archive_moves(self, library, media_type, media_instance, moved_items):
        """Clear outstanding moves covered by this library's successful scan."""
        instance_name = library.get("radarr") or library.get("sonarr")
        scanned_ids = {item.get("id") for item in moved_items or []}
        state = self._state()
        outstanding = state.get_archive_moves()
        for key, payload in outstanding.items():
            if not isinstance(payload, dict) or payload.get("media_type") != media_type:
                continue
            parsed = self._parse_archive_move_key(key)
            if parsed is None or parsed[0] != str(instance_name):
                continue
            item_id = parsed[2]
            moved_item = next(
                (item for item in moved_items or [] if item.get("id") == item_id),
                None,
            )
            if not self._archive_move_owned_by(library, payload, moved_item):
                continue
            if item_id in scanned_ids and (media_instance, item_id) in self.files_moved:
                state.forget_archive_move(key)

    def recover_outstanding_archive_moves(self, library, media_instance, media_type, items=None):
        """Report and scan moves that finished after an earlier run stopped waiting.

        This runs before the disk-space gate and before Leaving Soon or
        ``--free-up`` candidate filtering, so a finished move is still reported
        and scanned when no new action would be selected.
        """
        if (
            not moves_to_archive(library)
            or library.get("_archive_stage")
            or self.config.settings.get("dry_run", True)
        ):
            return 0, []
        if items is None:
            items = (
                media_instance.get_movies()
                if media_type == "movie"
                else media_instance.get_series()
            )
        self._recovery_scan_succeeded = False
        plan = getattr(self, "plan", None)
        if plan is not None and hasattr(plan, "allows"):
            items = [item for item in items or [] if self._plan_allows(library, item)]
        if media_type == "movie":
            self._radarr_commands(
                media_instance, library.get("name", "Movies"), refresh=True
            )
        space, moved = self._reconcile_pending_moves(
            library, media_instance, items, media_type
        )
        if moved:
            # Scan now so the files stay playable, but keep the records until
            # the caller has retained the recovered moves in the run result.
            self._recovery_scan_succeeded = self._scan_after_moves(
                library, moved, media_instance, forget=False
            )
            self.last_moved = list(moved)
        return space, moved

    def _forget_recovered_moves(self, library, media_type, media_instance, moved_items):
        """Clear recovered records only after the scan succeeded and the caller retained them."""
        if getattr(self, "_recovery_scan_succeeded", False):
            self._forget_recorded_archive_moves(
                library, media_type, media_instance, moved_items
            )

    def forget_archive_move(self, library, item_id, media_type):
        """Drop one outstanding move after it has been reported and scanned."""
        self._state().forget_archive_move(self._archive_move_key(library, item_id, media_type))

    def move_movie_to_archive(self, library, radarr_instance, radarr_movie) -> bool:
        """Move a movie to the archive root folder and wait until Radarr finishes."""
        root_folder = move_root_folder(library)
        radarr_instance.move_movie(radarr_movie["id"], root_folder)
        self._remember_archive_move(library, radarr_movie["id"], "movie")
        if not self._wait_until_moved(
            lambda: radarr_instance.get_movie_by_id(radarr_movie["id"]),
            root_folder,
            radarr_movie["title"],
            radarr_instance=radarr_instance,
            movie_id=radarr_movie["id"],
        ):
            return False
        self.files_moved.add((radarr_instance, radarr_movie["id"]))
        return True

    def move_series_to_archive(self, library, sonarr_instance, sonarr_show) -> bool:
        """Move a series to the archive root folder and wait until Sonarr finishes."""
        root_folder = move_root_folder(library)
        sonarr_instance.move_series(sonarr_show["id"], root_folder)
        self._remember_archive_move(library, sonarr_show["id"], "show")
        if not self._wait_until_moved(
            lambda: sonarr_instance.get_series_by_id(sonarr_show["id"]),
            root_folder,
            sonarr_show["title"],
        ):
            return False
        self.files_moved.add((sonarr_instance, sonarr_show["id"]))
        return True

    def _radarr_commands(self, radarr_instance, title, refresh=False):
        """Return this instance's command list, or None when it cannot be read.

        The list is fetched once per instance and reused for every movie in the
        same pass. ``refresh`` loads it again while a move is being waited on.
        """
        key = id(radarr_instance)
        if not refresh and key in self._radarr_command_lists:
            return self._radarr_command_lists[key]

        get_commands = getattr(radarr_instance, "get_commands", None)
        if not callable(get_commands):
            self._radarr_command_lists[key] = []
            return []
        try:
            commands = get_commands() or []
        except Exception as e:
            logger.error(f"Could not check whether '{title}' finished moving: {e}")
            self._radarr_command_lists[key] = None
            return None
        if not isinstance(commands, list):
            self._radarr_command_lists[key] = None
            return None
        self._radarr_command_lists[key] = commands
        return commands

    def _newest_radarr_move(self, radarr_instance, movie_id, title, refresh=False):
        """Newest Radarr move command for ``movie_id``.

        Returns ``(state, command)``. ``state`` is failed, running, completed,
        absent, or unknown. ``command`` is None unless a matching command exists.
        """
        commands = self._radarr_commands(radarr_instance, title, refresh=refresh)
        if commands is None:
            return "unknown", None
        matching = [
            (index, command)
            for index, command in enumerate(commands)
            if _command_moves_movie(command, movie_id)
        ]
        if not matching:
            return "absent", None
        # Older attempts stay in Radarr's command list. Only the newest one
        # describes the move that is running or just finished.
        _, command = max(matching, key=lambda item: (_command_id(item[1]), item[0]))
        state = _radarr_command_status(command)
        if state == "failed":
            logger.error(f"Radarr failed to move '{title}' to the archive. Will retry on next run.")
        return state, command

    def _radarr_move_state(self, radarr_instance, movie_id, title, refresh=False):
        """Return failed, running, completed, absent, or unknown for this movie's Radarr move.

        Radarr queues ``BulkMoveMovie`` and updates the stored movie path before
        the files have moved. A missing command is not success by itself: the
        command may not be listed yet, or it may already have been cleared.
        """
        state, _command = self._newest_radarr_move(
            radarr_instance, movie_id, title, refresh=refresh
        )
        return state

    def _wait_until_moved(self, fetch_item, root_folder, title, radarr_instance=None, movie_id=None) -> bool:
        """Poll until the files are under the archive root folder.

        Sonarr keeps the old series path until the move finishes. Radarr updates
        the movie path as soon as the move is queued, so a Radarr move also waits
        for the bulk-move command and, when Radarr reports it, the movie file path.
        """
        deadline = time.time() + MOVE_TIMEOUT_SECONDS
        while True:
            try:
                current = fetch_item() or {}
            except Exception as e:
                logger.error(f"Could not check whether '{title}' finished moving: {e}")
                return False

            command_state = "absent"
            if radarr_instance is not None and movie_id is not None:
                # Refresh while waiting. The cached list is from before this poll.
                command_state = self._radarr_move_state(
                    radarr_instance, movie_id, title, refresh=True
                )
                if command_state == "failed":
                    return False

            pending_path = current.get("pendingPath")
            path_ready = item_in_root_folder(current, root_folder) and not pending_path
            if movie_id is None:
                # Sonarr keeps the old path until the files have moved.
                if path_ready:
                    return True
            elif path_ready and command_state == "completed":
                # Radarr updates the movie path, and the file path derived from it,
                # when the move is queued. A completed command can also finish
                # without moving files if the source folder is gone.
                if destination_movie_file_missing(current, root_folder):
                    logger.error(
                        f"'{title}' is recorded under '{root_folder}', but the movie file is not there. "
                        "Will retry on next run."
                    )
                    return False
                return True

            if time.time() >= deadline:
                logger.error(
                    f"Timed out waiting for '{title}' to move to '{root_folder}'. "
                    "Will retry on next run."
                )
                return False
            time.sleep(MOVE_POLL_SECONDS)

    def _reconcile_pending_moves(self, library, media_instance, items, media_type):
        """Finish moves that Radarr or Sonarr already started on an earlier run.

        A timed-out Radarr move can leave the stored path in the archive while
        the files are still copying. Those titles are not archived yet, so this
        waits for them before the archive-delete stage can see them.
        """
        if not moves_to_archive(library) or self.config.settings.get("dry_run", True):
            return 0, []
        root_folder = move_root_folder(library)
        if not root_folder:
            return 0, []

        moved = []
        saved_space = 0
        if not isinstance(items, list):
            return 0, []
        plan = getattr(self, "plan", None)
        if plan is not None and hasattr(plan, "allows"):
            # Filter before waiting, marking files_moved, or forgetting state.
            # Rule evaluation still sees the full library list.
            items = [item for item in items if self._plan_allows(library, item)]
        outstanding = self._state().get_archive_moves()
        for item in items:
            if (media_instance, item.get("id")) in self.files_moved:
                continue
            if self._archive_move_belongs_elsewhere(
                library, item.get("id"), media_type, root_folder, outstanding, item
            ):
                continue
            if not self._move_still_running(media_instance, item, root_folder, media_type):
                continue
            title = item.get("title", "Unknown")
            logger.info(f"Waiting for '{title}' to finish moving to '{root_folder}'")
            if media_type == "movie":
                finished = self._wait_until_moved(
                    lambda item_id=item["id"]: media_instance.get_movie_by_id(item_id),
                    root_folder,
                    title,
                    radarr_instance=media_instance,
                    movie_id=item["id"],
                )
                size = item.get("sizeOnDisk", 0)
            else:
                finished = self._wait_until_moved(
                    lambda item_id=item["id"]: media_instance.get_series_by_id(item_id),
                    root_folder,
                    title,
                )
                size = item.get("statistics", {}).get("sizeOnDisk", 0)
            if not finished:
                if self._plan_allows(library, item):
                    self._plan_action_failed(library, item)
                continue
            self.files_moved.add((media_instance, item["id"]))
            moved.append(item)
            saved_space += size

        finished_space, finished_items = self._collect_finished_archive_moves(
            library, media_instance, items, media_type
        )
        saved_space += finished_space
        moved.extend(finished_items)
        return saved_space, moved

    def _collect_finished_archive_moves(self, library, media_instance, items, media_type):
        """Record moves that finished after an earlier run stopped waiting.

        A timed-out move can complete later. The item then already sits in the
        archive, so the normal rules skip it. The outstanding-move record is
        what lets this run report that completion and scan Plex.
        """
        root_folder = move_root_folder(library)
        outstanding = self._state().get_archive_moves()
        moved = []
        saved_space = 0
        for item in items:
            if (media_instance, item.get("id")) in self.files_moved:
                continue
            key = self._archive_move_key(library, item.get("id"), media_type)
            payload = outstanding.get(key)
            if not isinstance(payload, dict):
                continue
            stored_root = payload.get("root_folder")
            if stored_root and normalize_path(stored_root) != normalize_path(root_folder):
                continue
            if not self._archive_move_owned_by(library, payload, item):
                continue
            current = self._current_move_item(media_instance, item, media_type)
            if current is None:
                continue
            if not self._outstanding_move_finished(
                media_instance, current, root_folder, media_type
            ):
                if media_type == "movie":
                    state = self._radarr_move_state(
                        media_instance, item.get("id"), item.get("title", "Unknown")
                    )
                    if state == "failed":
                        self._state().forget_archive_move(key)
                continue
            self.files_moved.add((media_instance, item["id"]))
            moved.append(current)
            if media_type == "movie":
                saved_space += current.get("sizeOnDisk", item.get("sizeOnDisk", 0))
            else:
                saved_space += current.get("statistics", {}).get(
                    "sizeOnDisk", item.get("statistics", {}).get("sizeOnDisk", 0)
                )
            logger.info(
                f"'{current.get('title', item.get('title', 'Unknown'))}' finished moving to '{root_folder}' after an earlier run"
            )
        return saved_space, moved

    def _current_move_item(self, media_instance, item, media_type):
        """Fetch the current Radarr or Sonarr record before confirming a finished move."""
        item_id = item.get("id")
        try:
            if media_type == "movie":
                current = media_instance.get_movie_by_id(item_id)
            else:
                current = media_instance.get_series_by_id(item_id)
        except Exception as e:
            logger.error(
                f"Could not refresh '{item.get('title', 'Unknown')}' before confirming its move: {e}"
            )
            return None
        if not isinstance(current, dict):
            return None
        return current

    def _outstanding_move_finished(self, media_instance, item, root_folder, media_type):
        """True when a previously started move is now in the archive and no longer running."""
        if not item_in_root_folder(item, root_folder):
            return False
        if media_type != "movie":
            return not item.get("pendingPath")
        state = self._radarr_move_state(
            media_instance, item.get("id"), item.get("title", "Unknown")
        )
        # The path is updated when the move is queued, so a missing command is
        # not proof the files arrived. A running, unreadable, failed, or cleared
        # command stays unresolved until Radarr reports the move completed.
        if state != "completed":
            return False
        return not destination_movie_file_missing(item, root_folder)

    def _move_still_running(self, media_instance, item, root_folder, media_type):
        """True if this item has a confirmed move into ``root_folder`` that is still running.

        A move aimed at another root folder is left alone. An unreadable Radarr
        command list is not treated as a running move, so reconciliation does
        not wait out the move timeout for every title.
        """
        if media_type != "movie":
            pending_path = item.get("pendingPath")
            return bool(pending_path) and path_is_under(pending_path, root_folder)
        state, command = self._newest_radarr_move(
            media_instance, item.get("id"), item.get("title", "Unknown")
        )
        return state == "running" and radarr_move_targets_root(command, item, root_folder)

    def scan_plex_library(self, library):
        """Ask Plex to scan the library so moved files stay playable.

        Returns True when Plex accepted the scan.
        """
        try:
            plex_library = self.get_plex_library(library)
            plex_library.update()
            logger.info(f"Triggered a Plex scan of library '{library.get('name')}'")
            return True
        except Exception as e:
            logger.warning(
                f"Could not scan Plex library '{library.get('name')}' after moving: {e}. "
                "Moved items may stay unavailable until the next Plex scan."
            )
            return False

    def _update_seerr_status(self, library, media_data, media_type):
        """
        Update Seerr status after deletion if configured.

        Args:
            library: Library configuration
            media_data: Media data from Sonarr/Radarr
            media_type: 'movie' or 'tv'
        """
        seerr_config = library.get("exclude", {}).get("seerr", {})
        if not seerr_config.get("update_status") or not self.seerr:
            return

        tmdb_id = media_data.get("tmdbId")
        if not tmdb_id:
            logger.debug(
                f"Cannot update Seerr status for '{media_data.get('title')}': no TMDB ID"
            )
            return

        try:
            if self.seerr.mark_as_deleted(tmdb_id, media_type):
                logger.info(
                    f"Updated Seerr status for '{media_data.get('title')}' (TMDB: {tmdb_id})"
                )
            else:
                logger.debug(
                    f"Could not update Seerr status for '{media_data.get('title')}' - "
                    "may not have been requested via Seerr"
                )
        except Exception as e:
            logger.warning(
                f"Seerr status update failed for '{media_data.get('title')}': {e}. "
                "The item will still be deleted but will remain marked as 'available' in Seerr."
            )

    def get_death_row_items(self, library_config, plex_library):
        """
        Get items that were tagged for deletion on previous run ("death row" items).

        These items were in the leaving_soon collection/had the label from the previous run,
        meaning they've had their warning period and should now be deleted.

        Args:
            library_config: Library configuration dict
            plex_library: Plex library section

        Returns:
            List of Plex media items that should be deleted
        """
        leaving_soon_config = library_config.get("leaving_soon")
        if not leaving_soon_config or not self.media_server:
            return []

        items_to_delete = []
        seen_keys = set()

        # Get items from collection (presence of config = enabled)
        collection_config = leaving_soon_config.get("collection")
        if collection_config:
            collection_name = collection_config.get("name", "Leaving Soon")
            try:
                collection = plex_library.collection(collection_name)
                for item in collection.items():
                    if item.ratingKey not in seen_keys:
                        items_to_delete.append(item)
                        seen_keys.add(item.ratingKey)
            except Exception:
                # Collection doesn't exist (first run) - this is expected
                pass

        # Get items with label (presence of config = enabled)
        labels_config = leaving_soon_config.get("labels")
        if labels_config:
            label_name = labels_config.get("name", "leaving-soon")
            labeled_items = self.media_server.get_items_with_label(plex_library, label_name)
            for item in labeled_items:
                if item.ratingKey not in seen_keys:
                    items_to_delete.append(item)
                    seen_keys.add(item.ratingKey)

        return items_to_delete

    def _resolve_candidate(self, plex_library, media_data):
        """Get the current Plex item of a deletion candidate, or None if it can't be read."""
        rating_key = media_data.get(PLEX_RATING_KEY)
        if rating_key is None:
            return self.media_server.find_item(
                plex_library,
                tmdb_id=media_data.get("tmdbId"),
                tvdb_id=media_data.get("tvdbId"),
                imdb_id=media_data.get("imdbId"),
                title=media_data.get("title"),
                year=media_data.get("year"),
            )
        try:
            # Fetch it again: adding a label also writes back the labels the item had when it was read.
            return plex_library.fetchItem(rating_key)
        except Exception as e:
            logger.warning(f"Could not read '{media_data.get('title')}' from Plex for leaving_soon: {e}")
            return None

    def process_leaving_soon(self, library_config, plex_library, items_to_tag, media_type, deletion_date=None, preserve_plex_items=None, tagged_dates=None, protected_keys=None, sync_days_left=True):
        """
        Update leaving soon collection and labels for preview items.

        This is called AFTER deletions to tag new preview candidates for the next run.

        Args:
            library_config: Library configuration dict
            plex_library: Plex library section
            items_to_tag: List of media items from Radarr/Sonarr to tag
            media_type: 'movie' or 'show'
            deletion_date: Optional datetime when items will be deleted
            preserve_plex_items: List of Plex items from other library entries sharing the
                                 same Plex library name. These are kept in the collection/labels
                                 but not treated as newly tagged items.
            tagged_dates: Optional {rating_key: iso timestamp} map used for days-left labels.
            protected_keys: Rating keys owned by a sibling rule. Countdown writes and
                            leftover cleanup must leave these items untouched.
            sync_days_left: When False, write only the base Leaving Soon label. Callers
                            that confirm death-row membership afterwards should sync
                            countdown labels themselves.

        Returns:
            List of resolved Plex items (same order as items_to_tag, None for unresolved)
        """
        leaving_soon_config = library_config.get("leaving_soon")
        if not leaving_soon_config:
            return []

        if not self.media_server:
            logger.warning("Media server not configured, cannot process leaving_soon")
            return []

        library_name = library_config.get("name", "Unknown")

        # Find Plex items for the preview candidates
        # resolved_plex_items maintains 1:1 mapping with items_to_tag (None for unresolved)
        plex_items = []
        resolved_plex_items = []
        for item in items_to_tag:
            plex_item = self._resolve_candidate(plex_library, item)
            resolved_plex_items.append(plex_item)
            if plex_item:
                plex_items.append(plex_item)
            else:
                logger.debug(
                    f"Could not find '{item.get('title')}' ({item.get('year')}) in Plex for leaving_soon"
                )

        logger.info(
            f"Processing leaving_soon for library '{library_name}': {len(plex_items)} items to tag"
        )

        # Combine own items with preserved foreign items for collection/label updates
        all_collection_items = list(plex_items)
        if preserve_plex_items:
            # Avoid duplicates by ratingKey
            existing_keys = {item.ratingKey for item in plex_items}
            for item in preserve_plex_items:
                if item.ratingKey not in existing_keys:
                    all_collection_items.append(item)
            if len(all_collection_items) > len(plex_items):
                logger.debug(
                    "Preserving %d foreign items in leaving_soon collection/labels for library '%s'",
                    len(all_collection_items) - len(plex_items),
                    library_name,
                )

        # Update collection (presence of config = enabled)
        collection_config = leaving_soon_config.get("collection")
        if collection_config is not None:
            self._update_leaving_soon_collection(
                plex_library, all_collection_items, collection_config, deletion_date=deletion_date
            )

        # Update labels (presence of config = enabled)
        labels_config = leaving_soon_config.get("labels")
        if labels_config is not None:
            self._update_leaving_soon_labels(
                plex_library, all_collection_items, labels_config,
                library_config=library_config, tagged_dates=tagged_dates,
                protected_keys=protected_keys, sync_days_left=sync_days_left,
            )

        return resolved_plex_items

    def _update_leaving_soon_collection(self, plex_library, plex_items, collection_config, deletion_date=None):
        """
        Update the leaving soon collection with the given items.

        Args:
            plex_library: Plex library section
            plex_items: List of Plex media items to add to collection
            collection_config: Collection configuration dict
            deletion_date: Optional datetime when items will be deleted
        """
        collection_name = collection_config.get("name", "Leaving Soon")
        promote_home = collection_config.get("promote_home", True)
        promote_shared = collection_config.get("promote_shared", True)

        try:
            collection = self.media_server.get_or_create_collection(
                plex_library, collection_name, items=plex_items if plex_items else None
            )

            if collection is None:
                # No existing collection and no items - nothing to do
                logger.debug(f"Collection '{collection_name}' does not exist and no items to tag")
                return

            if not plex_items:
                # Collection exists but no items - clear it
                collection, _ = self.media_server.set_collection_items(
                    collection, [], library=plex_library
                )
            else:
                collection, _ = self.media_server.set_collection_items(
                    collection, plex_items, library=plex_library
                )

            self.media_server.set_collection_visibility(
                collection, home=promote_home, shared=promote_shared
            )

            # Set collection summary with deletion date if available
            if plex_items and deletion_date:
                date_str = deletion_date.strftime("%B %d, %Y").replace(" 0", " ")
                summary = f"These items will be removed on {date_str}. Watch them before then!"
                self.media_server.set_collection_summary(collection, summary)

            if plex_items:
                logger.info(
                    f"Updated collection '{collection_name}' with {len(plex_items)} items"
                )
            else:
                logger.info(f"Cleared collection '{collection_name}' (no items to tag)")
        except Exception as e:
            logger.error(
                f"Failed to update leaving_soon collection '{collection_name}': {e}. "
                "Users will not see updated leaving_soon notifications in Plex."
            )

    def _days_left_enabled(self, labels_config):
        """days_left labels run only when a Leaving Soon label name is configured."""
        if not isinstance(labels_config, dict):
            return False
        if not labels_config.get("name", "leaving-soon"):
            return False
        return bool(labels_config.get("days_left"))

    def _update_leaving_soon_labels(self, plex_library, plex_items, labels_config, library_config=None, tagged_dates=None, protected_keys=None, sync_days_left=True):
        """
        Update leaving soon labels on media items.

        Clears all existing labels and adds them to the new preview items.
        This is part of the death row pattern where items are tagged, then deleted next run.

        Args:
            plex_library: Plex library section
            plex_items: List of Plex media items to label
            labels_config: Labels configuration dict
            library_config: Full library configuration, used for days-left labels
            tagged_dates: Optional {rating_key: iso timestamp} map for days-left labels
            protected_keys: Sibling-owned rating keys whose countdown labels stay untouched
        """
        label_name = labels_config.get("name", "leaving-soon")
        dry_run = bool(self.config.settings.get("dry_run", True))
        days_left_on = self._days_left_enabled(labels_config)

        # Build set of item keys for quick lookup
        current_item_keys = {item.ratingKey for item in plex_items}

        # Clear all existing labels first (items that had the label were already deleted)
        existing_labeled = self.media_server.get_items_with_label(
            plex_library, label_name
        )
        removed_count = 0
        departed_items = []
        for item in existing_labeled:
            if item.ratingKey not in current_item_keys:
                departed_items.append(item)
                self.media_server.remove_label(item, label_name)
                logger.debug(f"Removed label '{label_name}' from '{item.title}'")
                removed_count += 1

        # Add labels to current preview items
        for item in plex_items:
            # Check if item already has the label
            existing_labels = [label.tag.lower() for label in item.labels]
            if label_name.lower() not in existing_labels:
                self.media_server.add_label(item, label_name)
                logger.debug(f"Added label '{label_name}' to '{item.title}'")

        if plex_items:
            logger.info(f"Updated labels: {len(plex_items)} items now have '{label_name}'")
        else:
            if removed_count > 0:
                logger.info(f"Cleared '{label_name}' label from {removed_count} items")
            else:
                logger.debug(f"No items had '{label_name}' label to clear")

        if days_left_on and sync_days_left:
            if dry_run:
                logger.info(
                    "[DRY-RUN] Skipping Plex days-left label writes for library '%s'",
                    (library_config or {}).get("name", "Unknown"),
                )
            self._sync_days_left_labels(
                plex_library,
                plex_items,
                departed_items,
                library_config or {},
                tagged_dates or {},
                dry_run=dry_run,
                protected_keys=protected_keys,
            )

    def _item_label_tags(self, item):
        tags = []
        for label in getattr(item, "labels", None) or []:
            tag = getattr(label, "tag", label)
            if tag:
                tags.append(str(tag))
        return tags

    def _days_left_labels_on_item(self, item):
        """Return the item's countdown labels, or None if full metadata can't be read."""
        # Plex listings truncate labels, and plexapi only reloads automatically
        # when the label list is empty (#499).
        is_partial = getattr(item, "isPartialObject", None)
        if callable(is_partial) and is_partial() is True:
            try:
                item.reload()
            except Exception as e:
                logger.warning(
                    "Could not load full Plex metadata for '%s', leaving its days-left labels unchanged: %s",
                    getattr(item, "title", "Unknown"),
                    e,
                )
                return None
        return [tag for tag in self._item_label_tags(item) if is_days_left_label(tag)]

    def _parse_tagged_at(self, tagged_dates, rating_key):
        raw = (tagged_dates or {}).get(str(rating_key))
        if raw is None:
            raw = (tagged_dates or {}).get(rating_key)
        if not raw:
            return None
        try:
            return datetime.fromisoformat(raw)
        except (ValueError, TypeError):
            logger.warning(
                "Invalid tagged date '%s' for rating key %s while computing days-left labels",
                raw,
                rating_key,
            )
            return None

    def _deadline_for_days_left(self, item, duration_str, schedule, tagged_dates, now=None):
        tagged_at = self._parse_tagged_at(tagged_dates, getattr(item, "ratingKey", None))
        # Newly tagged items are not in state yet; their clock starts at the shared now.
        if duration_str and tagged_at is None:
            tagged_at = now or datetime.now()
        return item_leaving_soon_deadline(
            duration_str=duration_str, schedule=schedule, tagged_at=tagged_at
        )

    def _collection_groups_for_days_left(self, plex_library, plex_items, library_config):
        """Map ratingKey -> set of Leaving Soon ratingKeys that share a Plex collection.

        Used when keep_collections_together is on so staggered timers share the
        latest due date. The Leaving Soon collection itself is ignored.
        """
        identity = {
            str(item.ratingKey): {str(item.ratingKey)}
            for item in plex_items
        }
        if not library_config.get("keep_collections_together") or not plex_items:
            return identity

        membership = self._collection_membership_for(plex_library)
        if membership is None:
            membership = self.load_collection_membership(
                plex_library, "keep_collections_together"
            )
            self._store_collection_membership(plex_library, membership)
        if membership is COLLECTIONS_UNAVAILABLE or not isinstance(membership, dict):
            logger.warning(
                "Could not load Plex collections while computing days-left labels; "
                "using each item's own deadline"
            )
            return identity

        leaving_soon_name = (
            ((library_config.get("leaving_soon") or {}).get("collection") or {}).get(
                "name", "Leaving Soon"
            )
        )
        keys = [str(item.ratingKey) for item in plex_items]
        parent = {key: key for key in keys}

        def find(key):
            while parent[key] != key:
                parent[key] = parent[parent[key]]
                key = parent[key]
            return key

        def union(left, right):
            root_left, root_right = find(left), find(right)
            if root_left != root_right:
                parent[root_right] = root_left

        by_collection = {}
        key_set = set(keys)
        for key in keys:
            for title in membership.get(key, ()) or ():
                if title == leaving_soon_name:
                    continue
                by_collection.setdefault(title, []).append(key)
        for members in by_collection.values():
            members = [key for key in members if key in key_set]
            for other in members[1:]:
                union(members[0], other)

        groups = {}
        for key in keys:
            groups.setdefault(find(key), set()).add(key)
        return {key: groups[find(key)] for key in keys}

    def _desired_days_left_labels(self, plex_library, plex_items, library_config, tagged_dates):
        leaving_soon = library_config.get("leaving_soon") or {}
        duration_str = leaving_soon.get("duration")
        schedule = (self.config.settings.get("scheduler") or {}).get("schedule")
        now = datetime.now()
        deadlines = {}
        missing = []
        for item in plex_items:
            deadline = self._deadline_for_days_left(
                item, duration_str, schedule, tagged_dates, now=now
            )
            if deadline is None:
                missing.append(item)
            else:
                deadlines[str(item.ratingKey)] = deadline

        if missing:
            titles = ", ".join(
                getattr(item, "title", str(getattr(item, "ratingKey", "?")))
                for item in missing
            )
            logger.warning(
                "Skipping leaving-<N>d labels for %d item(s) because no Leaving Soon "
                "deadline could be computed (set leaving_soon.duration or scheduler.schedule): %s",
                len(missing),
                titles,
            )

        groups = self._collection_groups_for_days_left(
            plex_library, plex_items, library_config
        )
        desired = {}
        for item in plex_items:
            key = str(item.ratingKey)
            group_deadlines = [
                deadlines[member] for member in groups.get(key, {key}) if member in deadlines
            ]
            if not group_deadlines:
                continue
            days = compute_days_left(max(group_deadlines), now=now)
            if days is None:
                continue
            desired[key] = days_left_label_name(days)
        return desired

    def _base_leaving_soon_label(self, library_config):
        labels_config = ((library_config or {}).get("leaving_soon") or {}).get("labels") or {}
        if not isinstance(labels_config, dict):
            return None
        return labels_config.get("name", "leaving-soon")

    def _apply_days_left_label(self, item, desired, dry_run, base_label=None):
        current = self._days_left_labels_on_item(item)
        if current is None:
            return
        stale = [tag for tag in current if tag != desired]
        if base_label:
            stale = [
                tag for tag in stale
                if str(tag).lower() != str(base_label).lower()
            ]
        # Add first: plexapi addLabel sends back the labels cached on the item,
        # so adding after removing would restore the removed countdown labels.
        if desired and desired not in current:
            if dry_run:
                logger.info(
                    "[DRY-RUN] Would add label '%s' to '%s'",
                    desired,
                    getattr(item, "title", "Unknown"),
                )
            else:
                self.media_server.add_label(item, desired)
                logger.debug(
                    "Added days-left label '%s' to '%s'",
                    desired,
                    getattr(item, "title", "Unknown"),
                )

        for tag in stale:
            if dry_run:
                logger.info(
                    "[DRY-RUN] Would remove label '%s' from '%s'",
                    tag,
                    getattr(item, "title", "Unknown"),
                )
            else:
                self.media_server.remove_label(item, tag)
                logger.debug(
                    "Removed stale days-left label '%s' from '%s'",
                    tag,
                    getattr(item, "title", "Unknown"),
                )

    def _clear_days_left_labels(self, item, dry_run, base_label=None):
        for tag in self._days_left_labels_on_item(item) or []:
            if base_label and str(tag).lower() == str(base_label).lower():
                continue
            if dry_run:
                logger.info(
                    "[DRY-RUN] Would remove label '%s' from '%s'",
                    tag,
                    getattr(item, "title", "Unknown"),
                )
            else:
                self.media_server.remove_label(item, tag)
                logger.debug(
                    "Removed days-left label '%s' from '%s'",
                    tag,
                    getattr(item, "title", "Unknown"),
                )

    def _items_with_days_left_labels(self, plex_library):
        """Find library items that currently carry a leaving-<N>d label."""
        found = {}
        try:
            choices = plex_library.listFilterChoices("label")
        except Exception as e:
            logger.debug("Could not list Plex labels while cleaning days-left labels: %s", e)
            return []
        try:
            iterator = list(choices)
        except Exception as e:
            logger.debug("Could not read Plex label choices while cleaning days-left labels: %s", e)
            return []
        for choice in iterator:
            title = str(getattr(choice, "title", choice) or "")
            if not is_days_left_label(title):
                continue
            for item in self.media_server.get_items_with_label(plex_library, title):
                found[getattr(item, "ratingKey", id(item))] = item
        return list(found.values())

    def _sync_days_left_labels(self, plex_library, plex_items, departed_items, library_config, tagged_dates, dry_run=False, protected_keys=None):
        """Keep exactly one leaving-<N>d label on each Leaving Soon item."""
        protected = {str(key) for key in (protected_keys or ())}
        owned_items = [
            item for item in plex_items
            if str(getattr(item, "ratingKey", "")) not in protected
        ]
        desired = self._desired_days_left_labels(
            plex_library, owned_items, library_config, tagged_dates
        )
        current_keys = {item.ratingKey for item in plex_items}
        base_label = self._base_leaving_soon_label(library_config)

        for item in owned_items:
            key = str(item.ratingKey)
            label = desired.get(key)
            if label is None:
                # No deadline: leave any existing countdown labels alone rather than guessing.
                continue
            self._apply_days_left_label(item, label, dry_run, base_label=base_label)

        seen = set()
        leftovers = list(departed_items) + self._items_with_days_left_labels(plex_library)
        for item in leftovers:
            key = getattr(item, "ratingKey", None)
            if key in current_keys or key in seen or str(key) in protected:
                continue
            seen.add(key)
            self._clear_days_left_labels(item, dry_run, base_label=base_label)

    def preview_days_left_labels(self, library_config, plex_library, items_to_tag, tagged_dates=None, preserve_plex_items=None, protected_keys=None):
        """Log days-left label changes for a dry run without writing to Plex."""
        leaving_soon_config = library_config.get("leaving_soon") or {}
        labels_config = leaving_soon_config.get("labels")
        if not self._days_left_enabled(labels_config) or not self.media_server:
            return

        plex_items = []
        for item in items_to_tag or []:
            plex_item = self._resolve_candidate(plex_library, item)
            if plex_item:
                plex_items.append(plex_item)

        if preserve_plex_items:
            existing_keys = {item.ratingKey for item in plex_items}
            for item in preserve_plex_items:
                if item.ratingKey not in existing_keys:
                    plex_items.append(item)

        label_name = labels_config.get("name", "leaving-soon")
        existing_labeled = self.media_server.get_items_with_label(plex_library, label_name)
        current_keys = {item.ratingKey for item in plex_items}
        departed = [item for item in existing_labeled if item.ratingKey not in current_keys]
        self._sync_days_left_labels(
            plex_library,
            plex_items,
            departed,
            library_config,
            tagged_dates or {},
            dry_run=True,
            protected_keys=protected_keys,
        )

    def refresh_days_left_labels(self, library_config, plex_library, plex_items, tagged_dates=None, dry_run=False, protected_keys=None):
        """Refresh countdown labels on a waiting Leaving Soon batch without rewriting collections."""
        leaving_soon_config = library_config.get("leaving_soon") or {}
        labels_config = leaving_soon_config.get("labels")
        if not self._days_left_enabled(labels_config) or not self.media_server:
            return
        self._sync_days_left_labels(
            plex_library,
            list(plex_items or []),
            [],
            library_config,
            tagged_dates or {},
            dry_run=dry_run,
            protected_keys=protected_keys,
        )

    def get_library_config(self, config, show):
        return next(
            (
                library
                for library in config.config.get("libraries", [])
                if library.get("name") == show
            ),
            None,
        )

    def get_plex_item(
        self,
        plex_library,
        guid=None,
        title=None,
        year=None,
        alternate_titles=None,
        imdb_id=None,
        tvdb_id=None,
        tmdb_id=None,
        index=None,
        original_title=None,
        path=None,
    ):
        """
        Find a Plex media item using various identifiers.

        Args:
            plex_library: Either a list of (guids, plex_media_item) tuples or a PlexLibraryIndex
            guid: Plex GUID to search for
            title: Title to search for
            year: Release year
            alternate_titles: List of alternate titles
            imdb_id: IMDB ID
            tvdb_id: TVDB ID
            tmdb_id: TMDB ID
            index: Optional PlexLibraryIndex for O(1) lookups
            original_title: Original language title (e.g., for foreign films)
            path: File path from Radarr/Sonarr for filename matching as last resort

        Returns:
            Plex media item or None
        """
        if alternate_titles is None:
            alternate_titles = []

        # Use index for O(1) lookups if available
        if index is not None:
            return self._get_plex_item_indexed(
                index, guid, title, year, alternate_titles, imdb_id, tvdb_id, tmdb_id, original_title, path
            )

        # Fallback to O(n) iteration-based lookups
        if guid:
            plex_media_item = self.find_by_guid(plex_library, guid)
            if plex_media_item:
                return plex_media_item

        if tvdb_id:
            plex_media_item = self.find_by_tvdb_id(plex_library, tvdb_id)
            if plex_media_item:
                return plex_media_item

        if imdb_id:
            plex_media_item = self.find_by_imdb_id(plex_library, imdb_id)
            if plex_media_item:
                return plex_media_item

        if tmdb_id:
            plex_media_item = self.find_by_tmdb_id(plex_library, tmdb_id)
            if plex_media_item:
                return plex_media_item

        plex_media_item = self.find_by_title_and_year(
            plex_library, title, year, alternate_titles
        )

        return plex_media_item

    def _get_plex_item_indexed(
        self, index, guid, title, year, alternate_titles, imdb_id, tvdb_id, tmdb_id, original_title=None, path=None
    ):
        """
        Find a Plex media item using the PlexLibraryIndex for O(1) lookups.

        Matching order:
        1. GUID (direct Plex identifier)
        2. TVDB ID (for TV shows)
        3. IMDB ID (normalized to handle tt prefix)
        4. TMDB ID
        5. Title + year (exact, then normalized for fuzzy matching)
        6. Filename (if path provided, as last resort)
        """
        if guid:
            plex_media_item = index.find_by_guid(guid)
            if plex_media_item:
                return plex_media_item

        if tvdb_id:
            plex_media_item = index.find_by_tvdb_id(tvdb_id)
            if plex_media_item:
                return plex_media_item

        if imdb_id:
            plex_media_item = index.find_by_imdb_id(imdb_id)
            if plex_media_item:
                return plex_media_item

        if tmdb_id:
            plex_media_item = index.find_by_tmdb_id(tmdb_id)
            if plex_media_item:
                return plex_media_item

        plex_media_item = index.find_by_title_and_year(title, year, alternate_titles, original_title)
        if plex_media_item:
            return plex_media_item

        # Last resort: try to match by filename
        if path:
            plex_media_item = index.find_by_filename(path)
            if plex_media_item:
                logger.debug(f"Matched '{title}' via filename from path: {path}")
                return plex_media_item

        return None

    def find_by_guid(self, plex_library, guid):
        for guids, plex_media_item in plex_library:
            for plex_guid in guids:
                if guid in plex_guid:
                    return plex_media_item
        logger.debug(f"{guid} not found in Plex")
        return None

    def match_title_and_year(self, plex_media_item, title, year):
        if not title:
            return False
        if (
                title.lower() == plex_media_item.title.lower()
                or f"{title.lower()} ({year})" == plex_media_item.title.lower()
        ):
            return True
        return False

    def match_year(self, plex_media_item, year):
        if (
                not year
                or not plex_media_item.year
                or plex_media_item.year == year
                or (abs(plex_media_item.year - year)) <= 2  # Allow 2 years of difference in the release date
        ):
            return True
        return False

    def find_by_title_and_year(self, plex_library, title, year, alternate_titles):
        # Filter out None values to prevent AttributeError
        all_titles = [t for t in [title] + alternate_titles if t is not None]
        for _, plex_media_item in plex_library:
            for t in all_titles:
                if self.match_title_and_year(
                        plex_media_item, t, year
                ) and self.match_year(plex_media_item, year):
                    return plex_media_item
        return None

    def find_by_tvdb_id(self, plex_library, tvdb_id):
        for _, plex_media_item in plex_library:
            for guid in plex_media_item.guids:
                if f"tvdb://{tvdb_id}" in guid.id:
                    return plex_media_item
        return None

    def find_by_imdb_id(self, plex_library, imdb_id):
        for _, plex_media_item in plex_library:
            for guid in plex_media_item.guids:
                if f"imdb://{imdb_id}" in guid.id:
                    return plex_media_item
        return None

    def find_by_tmdb_id(self, plex_library, tmdb_id):
        for _, plex_media_item in plex_library:
            for guid in plex_media_item.guids:
                if f"tmdb://{tmdb_id}" in guid.id:
                    return plex_media_item
        return None

    def process_library_rules(
            self, library_config, plex_library, all_data, activity_data, trakt_movies,
            radarr_instance=None, sonarr_instance=None, mdblist_items=None,
            imdb_items=None, plex_watchlist_items=None,
    ):
        # One immutable snapshot serves collection protection, sorting and rules.
        activity_data = WatchActivityIndex(activity_data)
        self._report_library = library_config.get("name")
        self._plan_library = library_config
        self._metadata_reload_failed = False

        # get the time thresholds from the config
        last_watched_threshold = library_config.get("last_watched_threshold", None)
        added_at_threshold = library_config.get("added_at_threshold", None)
        apply_last_watch_threshold_to_collections = library_config.get(
            "apply_last_watch_threshold_to_collections", False
        )
        keep_collections_together = bool(library_config.get("keep_collections_together"))
        qualified = []

        plex_guid_item_pair = [
            (
                [plex_media_item.guid] + [g.id for g in plex_media_item.guids],
                plex_media_item,
            )
            for plex_media_item in plex_library.all()
        ]

        # Build index once for O(1) lookups instead of O(n) iterations per item
        plex_index = PlexLibraryIndex(plex_guid_item_pair)
        logger.debug(
            f"Built Plex library index: {len(plex_index.by_tmdb_id)} TMDB, "
            f"{len(plex_index.by_tvdb_id)} TVDB, {len(plex_index.by_imdb_id)} IMDB, "
            f"{len(plex_index.by_title_year)} title+year, "
            f"{len(plex_index.by_normalized_title_year)} normalized, "
            f"{len(plex_index.by_filename)} filename entries"
        )

        self.watched_collections = set()
        self._collection_membership = None
        self._collection_membership_library = None
        if apply_last_watch_threshold_to_collections or keep_collections_together:
            self._store_collection_membership(
                plex_library,
                self.load_collection_membership(
                    plex_library,
                    " and ".join(
                        name for name, on in (
                            ("apply_last_watch_threshold_to_collections", apply_last_watch_threshold_to_collections),
                            ("keep_collections_together", keep_collections_together),
                        ) if on
                    ),
                ),
            )

        if (
                apply_last_watch_threshold_to_collections
                and self._collection_membership is not COLLECTIONS_UNAVAILABLE
        ):
            logger.debug("Gathering collection watched status")
            # Walk Plex items through find_watched_data so Tracearr keys
            # (rating keys, movie:tmdb:..., show:tvdb:...) match the same
            # way deletion rules do. Looking up activity keys as Plex GUIDs
            # misses those entries and can fail to protect a collection.
            for _guids, plex_media_item in plex_guid_item_pair:
                watched_data = find_watched_data(plex_media_item, activity_data)
                if watched_data is None:
                    continue
                last_watched = (datetime.now() - watched_data["last_watched"]).days
                item_collections = self.get_item_collections(plex_media_item)
                if (
                        item_collections
                        and last_watched_threshold is not None
                        and last_watched < last_watched_threshold
                ):
                    logger.debug(
                        f"{watched_data['title']} watched {last_watched} days ago, adding collection {item_collections} to watched collections"
                    )
                    self.watched_collections = self.watched_collections | item_collections

        inclusions = InclusionIndex(library_config.get("include"), plex_library, radarr_instance, sonarr_instance)
        candidates = inclusions.first(
            (media_data, self._find_plex_item(plex_guid_item_pair, plex_index, media_data))
            for media_data in sort_media(all_data, library_config.get("sort", {}), activity_data, plex_guid_item_pair)
        )

        unmatched = 0
        keep_entry = keeps_arr_entry(library_config)
        if radarr_instance is not None and (
            moves_to_archive(library_config) or library_root_folder(library_config) is not None
        ):
            # One command list covers every movie in this rule.
            self._radarr_commands(
                radarr_instance, library_config.get("name", "Movies"), refresh=True
            )
        outstanding_moves = {}
        if radarr_instance is not None and library_root_folder(library_config) is not None:
            # One state read covers every archive candidate in this rule.
            outstanding_moves = self._state().get_archive_moves()
        for media_data, plex_media_item in candidates:
            if (radarr_instance or sonarr_instance, media_data.get("id")) in self.files_deleted:
                logger.debug(f"{media_data['title']} ({media_data['year']}) was already handled by another rule, skipping")
                continue

            if (radarr_instance or sonarr_instance, media_data.get("id")) in self.files_moved:
                logger.debug(f"{media_data['title']} ({media_data['year']}) was already moved by another rule, skipping")
                continue

            if keep_entry and not has_files(media_data):
                # Left by an earlier delete_unmonitor run, or never downloaded. There is nothing to delete.
                logger.debug(f"{media_data['title']} ({media_data['year']}) has no files left, skipping")
                self._plan_note(library_config, media_data, "already deleted")
                continue

            archive_root = move_root_folder(library_config)
            if moves_to_archive(library_config) and archive_root and item_in_root_folder(media_data, archive_root):
                command_state = "absent"
                if radarr_instance is not None:
                    command_state = self._radarr_move_state(
                        radarr_instance, media_data.get("id"), media_data.get("title", "Unknown")
                    )
                unfinished = item_move_unfinished(media_data, archive_root) or command_state in {
                    "running", "unknown",
                }
                if not unfinished and command_state != "failed":
                    logger.debug(
                        f"{media_data['title']} ({media_data['year']}) is already in '{archive_root}', skipping"
                    )
                    self._plan_note(library_config, media_data, "already moved")
                    continue
                if unfinished:
                    logger.debug(
                        f"{media_data['title']} ({media_data['year']}) is still moving to '{archive_root}', skipping"
                    )
                    continue

            only_root = library_root_folder(library_config)
            command_state = "absent"
            if only_root and radarr_instance is not None:
                command_state = self._radarr_move_state(
                    radarr_instance, media_data.get("id"), media_data.get("title", "Unknown")
                )
            unconfirmed_move = False
            missing_movie_file = False
            if only_root and radarr_instance is not None:
                move_key = self._archive_move_key(
                    library_config, media_data.get("id"), "movie"
                )
                # A completed command can still leave the record outstanding when
                # the destination movie file never arrived.
                unconfirmed_move = move_key in outstanding_moves
                missing_movie_file = destination_movie_file_missing(media_data, only_root)
            if only_root is not None and (
                not only_root
                or not item_in_root_folder(media_data, only_root)
                or item_move_unfinished(media_data, only_root)
                or command_state in {"running", "unknown", "failed"}
                or unconfirmed_move
                or missing_movie_file
            ):
                logger.debug(
                    f"{media_data['title']} ({media_data['year']}) is not ready in '{only_root}', skipping"
                )
                continue

            if plex_media_item is None:
                if not media_data.get("movieFileId", {}) and media_data.get("statistics", {}).get("episodeFileCount", 0) == 0:
                    logger.debug(
                        f"{media_data['title']} ({media_data['year']}) not found in Plex, but has no episodes, skipping"
                    )
                else:
                    # Build debug info for unmatched items
                    ids_tried = []
                    if media_data.get("tmdbId"):
                        ids_tried.append(f"TMDB:{media_data['tmdbId']}")
                    if media_data.get("imdbId"):
                        ids_tried.append(f"IMDB:{media_data['imdbId']}")
                    if media_data.get("tvdbId"):
                        ids_tried.append(f"TVDB:{media_data['tvdbId']}")

                    logger.warning(
                        f"UNMATCHED: {media_data['title']} ({media_data['year']}) not found in Plex. "
                        f"IDs tried: {', '.join(ids_tried) if ids_tried else 'none'}. "
                        f"Normalized title: '{normalize_title(media_data['title'])}'"
                    )
                    unmatched += 1
                self._plan_note(library_config, media_data, "not found in Plex")
                continue
            if not self.is_movie_actionable(
                    library_config,
                    activity_data,
                    media_data,
                    trakt_movies,
                    plex_media_item,
                    last_watched_threshold,
                    added_at_threshold,
                    apply_last_watch_threshold_to_collections,
                    radarr_instance,
                    sonarr_instance,
                    mdblist_items=mdblist_items,
                    imdb_items=imdb_items,
                    plex_watchlist_items=plex_watchlist_items,
                    plex_library_key=plex_library.key,
                    inclusion=inclusions.match(media_data, plex_media_item),
            ):
                continue

            if not self._plan_allows(library_config, media_data):
                continue

            media_data[PLEX_RATING_KEY] = plex_media_item.ratingKey
            if keep_collections_together:
                qualified.append((media_data, plex_media_item))
            else:
                yield media_data

        logger.info(f"Found {len(all_data)} items, {unmatched} unmatched")
        if keep_collections_together:
            yield from self._keep_collections_together(library_config, qualified)

    def _find_plex_item(self, plex_guid_item_pair, plex_index, media_data):
        return self.get_plex_item(
            plex_guid_item_pair,
            title=media_data["title"],
            year=media_data["year"],
            alternate_titles=[t["title"] for t in media_data["alternateTitles"]],
            imdb_id=media_data.get("imdbId"),
            tvdb_id=media_data.get("tvdbId"),
            tmdb_id=media_data.get("tmdbId"),
            index=plex_index,
            original_title=media_data.get("originalTitle"),
            path=media_data.get("path"),  # Used for filename matching as last resort
        )

    def _keep_collections_together(self, library_config, qualified):
        """Yield qualifying movies, dropping any whose Plex collection is not fully qualifying (#425).

        Collections that share a movie are one unit. Members that are not
        candidates (excluded, protected, not in Radarr, gone) keep the unit.
        Units are yielded contiguously and tagged with COLLECTION_GROUP_KEY.
        """
        if self._collection_membership is COLLECTIONS_UNAVAILABLE:
            # The warning was logged when loading failed, and nothing is deleted.
            # Record the reason for a report and for --apply skip notes.
            for media_data, _ in qualified:
                self._rejected(
                    media_data, "keep_collections_together", "Plex collections could not be loaded"
                )
            return
        leaving_soon = ((library_config.get("leaving_soon") or {}).get("collection") or {}).get(
            "name", "Leaving Soon"
        )
        members = {}
        for key, titles in self._collection_membership.items():
            for title in titles - {leaving_soon}:
                members.setdefault(title, set()).add(key)

        units = []
        for title, keys in members.items():
            titles = {title}
            for unit in [u for u in units if u[0] & keys]:
                units.remove(unit)
                keys, titles = keys | unit[0], titles | unit[1]
            units.append((keys, titles))

        qualifying = {str(item.ratingKey) for _, item in qualified}
        label_of, blocked = {}, set()
        for keys, titles in units:
            if keys <= qualifying:
                if len(keys) > 1:
                    label_of.update(dict.fromkeys(keys, ", ".join(sorted(titles))))
            else:
                blocked |= keys

        ordered = [
            (media_data, str(item.ratingKey))
            for media_data, item in qualified
            if str(item.ratingKey) not in blocked
        ]
        logger.debug(
            f"{len(qualified) - len(ordered)} movies kept because another member of their collection does not qualify"
        )
        if self.report is not None or getattr(self, "plan", None) is not None:
            for media_data, item in qualified:
                if str(item.ratingKey) in blocked:
                    self._rejected(
                        media_data, "keep_collections_together",
                        "another title of its collection does not qualify",
                    )
        groups = {}
        for media_data, key in ordered:
            if key in label_of:
                groups.setdefault(label_of[key], []).append(media_data)
        for media_data, key in ordered:
            label = label_of.get(key)
            if label is None:
                yield media_data
            elif label in groups:
                for member in groups.pop(label):
                    member[COLLECTION_GROUP_KEY] = label
                    yield member

    def is_movie_actionable(
            self,
            library,
            activity_data,
            media_data,
            trakt_movies,
            plex_media_item,
            last_watched_threshold,
            added_at_threshold,
            apply_last_watch_threshold_to_collections,
            radarr_instance=None,
            sonarr_instance=None,
            mdblist_items=None,
            imdb_items=None,
            plex_watchlist_items=None,
            plex_library_key=None,
            inclusion=None,
    ):
        if inclusion:
            logger.info(f"{media_data['title']} is {inclusion.detail}, so the watch and age thresholds do not apply")
        elif not self.check_watched_status(
                library,
                activity_data,
                media_data,
                plex_media_item,
                last_watched_threshold,
        ):
            return False
        elif not self.check_collections(
                apply_last_watch_threshold_to_collections,
                media_data,
                plex_media_item,
        ):
            return False

        if not self.check_exclusions(library, media_data, plex_media_item, radarr_instance, sonarr_instance, plex_library_key=plex_library_key):
            return False

        if not self.check_quality(library, media_data, radarr_instance, sonarr_instance):
            return False

        if not inclusion and not self.check_added_date(media_data, plex_media_item, added_at_threshold):
            return False

        if not self.check_trakt_movies(media_data, trakt_movies):
            return False

        if not self.check_mdblist_items(media_data, mdblist_items):
            return False

        if not self.check_imdb_items(media_data, imdb_items):
            return False

        if not self.check_plex_watchlist_items(media_data, plex_media_item, plex_watchlist_items):
            return False

        if self.report is not None:
            self._record_matched(library, activity_data, media_data, plex_media_item, inclusion)
        return True

    def check_watched_status(
            self,
            library,
            activity_data,
            media_data,
            plex_media_item,
            last_watched_threshold,
    ):
        if watched_data := find_watched_data(plex_media_item, activity_data):
            last_watched = (datetime.now() - watched_data["last_watched"]).days
            if last_watched_threshold and last_watched < last_watched_threshold:
                logger.debug(
                    f"{media_data['title']} watched {last_watched} days ago, skipping"
                )
                return self._rejected(media_data, "last_watched_threshold", f"watched {last_watched} days ago")
            if library.get("watch_status") == "unwatched":
                logger.debug(f"{media_data['title']} watched, skipping")
                return self._rejected(media_data, "watch_status", "watched, and the library only deletes unwatched titles")
        elif library.get("watch_status") == "watched":
            logger.debug(f"{media_data['title']} not watched, skipping")
            return self._rejected(media_data, "watch_status", "not watched, and the library only deletes watched titles")

        return True

    def _plex_library_identity(self, plex_library):
        """Stable identity for a Plex library section, used to key collection caches."""
        key = getattr(plex_library, "key", None)
        if key is not None:
            try:
                hash(key)
            except TypeError:
                return ("key", str(key))
            return ("key", key)
        return ("id", id(plex_library))

    def _store_collection_membership(self, plex_library, membership):
        self._collection_membership = membership
        self._collection_membership_library = self._plex_library_identity(plex_library)

    def _collection_membership_for(self, plex_library):
        """Return cached membership only when it belongs to this Plex library."""
        if self._collection_membership is None:
            return None
        if self._collection_membership_library != self._plex_library_identity(plex_library):
            return None
        return self._collection_membership

    def load_collection_membership(self, plex_library, needed_by="apply_last_watch_threshold_to_collections"):
        """Map each item's ratingKey to the titles of its Plex collections.

        Library listings return partial items whose ``collections`` can be
        missing or truncated, so membership comes from the library's
        collections instead: one request for the collections plus one per
        collection, rather than reloading every item. If it can't be fetched,
        returns COLLECTIONS_UNAVAILABLE so no item is deleted (fail safe).
        """
        membership = {}
        try:
            for collection in plex_library.collections():
                for child in collection.items():
                    membership.setdefault(str(child.ratingKey), set()).add(collection.title)
        except Exception as e:
            logger.warning(
                f"Could not load Plex collections for library "
                f"'{getattr(plex_library, 'title', plex_library)}': {e}. "
                f"{needed_by} can't be verified, "
                f"so no items will be deleted from this library this run."
            )
            return COLLECTIONS_UNAVAILABLE
        logger.debug(f"Loaded membership for {len(membership)} items in Plex collections")
        return membership

    def get_item_collections(self, plex_media_item):
        """Collection titles for an item, from loaded membership when available."""
        if isinstance(self._collection_membership, dict):
            return set(self._collection_membership.get(str(plex_media_item.ratingKey), ()))
        return {c.tag for c in plex_media_item.collections}

    def check_collections(
            self,
            apply_last_watch_threshold_to_collections,
            media_data,
            plex_media_item,
    ):
        if apply_last_watch_threshold_to_collections:
            if self._collection_membership is COLLECTIONS_UNAVAILABLE:
                logger.debug(
                    f"{media_data['title']} skipped: Plex collections unavailable"
                )
                return self._rejected(
                    media_data, "apply_last_watch_threshold_to_collections", "Plex collections unavailable"
                )
            if already_watched := self.watched_collections.intersection(
                    self.get_item_collections(plex_media_item)
            ):
                logger.debug(
                    f"{media_data['title']} has watched collections ({already_watched}), skipping"
                )
                return self._rejected(
                    media_data, "apply_last_watch_threshold_to_collections",
                    f"a title of collection {', '.join(sorted(already_watched))} was watched recently",
                )

        return True

    def check_trakt_movies(self, media_data, trakt_movies):
        if not trakt_movies:
            return True

        # Check by tmdbId (movies) or tvdbId (shows)
        for media_id in (media_data.get("tmdbId"), media_data.get("tvdbId")):
            if media_id and media_id in trakt_movies:
                logger.debug(
                    f"{media_data['title']} found in trakt watched list {trakt_movies[media_id]['list']}, skipping"
                )
                return self._rejected(media_data, "exclude.trakt", f"on list {trakt_movies[media_id]['list']}")

        return True

    def check_mdblist_items(self, media_data, mdblist_items):
        if not mdblist_items:
            return True

        # Lists are indexed by tmdbId (movies) or tvdbId (shows); Sonarr series carry both
        id_key = "tvdbId" if "tvdbId" in media_data else "tmdbId"
        media_id = media_data.get(id_key)
        if media_id and media_id in mdblist_items:
            logger.debug(
                f"{media_data['title']} found in mdblist list {mdblist_items[media_id]['list']}, skipping"
            )
            return self._rejected(media_data, "exclude.mdblist", f"on list {mdblist_items[media_id]['list']}")

        return True

    def check_imdb_items(self, media_data, imdb_items):
        if not imdb_items:
            return True

        imdb_id = media_data.get("imdbId")
        if not imdb_id:
            return True

        # Match both raw and tt-prefixed forms (case-insensitive)
        text = str(imdb_id).strip().lower()
        candidates = {text}
        if text.startswith("tt"):
            candidates.add(text)
        elif text.isdigit():
            candidates.add(f"tt{text}")

        for key in candidates:
            if key in imdb_items:
                logger.debug(
                    f"{media_data['title']} found in imdb list {imdb_items[key]['list']}, skipping"
                )
                return self._rejected(
                    media_data, "exclude.imdb", f"on list {imdb_items[key]['list']}"
                )

        return True

    def check_plex_watchlist_items(self, media_data, plex_media_item, watchlist_items):
        if not watchlist_items:
            return True

        match = None
        tmdb_id = media_data.get("tmdbId")
        tvdb_id = media_data.get("tvdbId")
        if tmdb_id and tmdb_id in watchlist_items.get("tmdb", {}):
            match = watchlist_items["tmdb"][tmdb_id]
        elif tvdb_id and tvdb_id in watchlist_items.get("tvdb", {}):
            match = watchlist_items["tvdb"][tvdb_id]
        else:
            imdb_id = media_data.get("imdbId")
            if imdb_id:
                text = str(imdb_id).strip().lower()
                candidates = {text}
                if text.isdigit():
                    candidates.add(f"tt{text}")
                for key in candidates:
                    if key in watchlist_items.get("imdb", {}):
                        match = watchlist_items["imdb"][key]
                        break

        if match is None and plex_media_item is not None:
            guid_map = watchlist_items.get("guids", {})
            item_guids = []
            guid = getattr(plex_media_item, "guid", None)
            if guid:
                item_guids.append(str(guid))
            for extra in getattr(plex_media_item, "guids", None) or []:
                extra_id = getattr(extra, "id", extra)
                if extra_id:
                    item_guids.append(str(extra_id))
            for guid in item_guids:
                if guid in guid_map:
                    match = guid_map[guid]
                    break
                match = self._watchlist_match_from_provider_guid(guid, watchlist_items)
                if match:
                    break

        if match:
            user = match.get("user", "a Plex user")
            logger.debug(
                f"{media_data['title']} is on the Plex watchlist of {user}, skipping"
            )
            return self._rejected(
                media_data, "exclude.plex_watchlist", f"on the Plex watchlist of {user}"
            )

        return True

    def _watchlist_match_from_provider_guid(self, guid, watchlist_items):
        tmdb_id, tvdb_id, imdb_id = provider_ids_from_guid(guid)
        if tmdb_id is not None and tmdb_id in watchlist_items.get("tmdb", {}):
            return watchlist_items["tmdb"][tmdb_id]
        if tvdb_id is not None and tvdb_id in watchlist_items.get("tvdb", {}):
            return watchlist_items["tvdb"][tvdb_id]
        if imdb_id:
            candidates = {imdb_id}
            if imdb_id.isdigit():
                candidates.add(f"tt{imdb_id}")
            for key in candidates:
                if key in watchlist_items.get("imdb", {}):
                    return watchlist_items["imdb"][key]
        return None

    def check_added_date(self, media_data, plex_media_item, added_at_threshold):
        date_added = (datetime.now() - plex_media_item.addedAt).days
        if added_at_threshold and date_added < added_at_threshold:
            logger.debug(f"{media_data['title']} added {date_added} days ago, skipping")
            return self._rejected(media_data, "added_at_threshold", f"added {date_added} days ago")

        return True

    def check_plex_tag_exclusions_on_full_item(self, media_data, plex_media_item, exclude):
        """Re-run Plex tag exclusions on the item's full metadata.

        Library listings truncate tag lists (e.g. the first two collections).
        The first exclusion pass may therefore miss a match. Reload when the
        item is still partial; reload() updates the shared Plex object in
        place, so each item is fetched at most once per run. Always re-check
        the tag exclusions afterward: an earlier attribute access (such as
        reading labels) can auto-reload the item mid-pass, leaving
        isPartialObject() False without having re-evaluated truncated tags
        (#453). If reload fails the exclusions can't be verified, so the
        item is skipped (fail safe).
        """
        self._full_item_match = None
        if not any(exclude.get(key) for key in PLEX_TAG_EXCLUSION_KEYS):
            return True
        is_partial = getattr(plex_media_item, "isPartialObject", None)
        if callable(is_partial) and is_partial() is True:
            try:
                plex_media_item.reload()
            except Exception as e:
                logger.warning(
                    f"Could not load full Plex metadata for {media_data['title']}, "
                    f"skipping because exclusions can't be verified: {e}"
                )
                self._metadata_reload_failed = True
                return False
        for key, check in zip(PLEX_TAG_EXCLUSION_KEYS, PLEX_TAG_EXCLUSION_CHECKS):
            if not check(media_data, plex_media_item, exclude):
                self._full_item_match = key
                return False
        return True

    def check_exclusions(self, library, media_data, plex_media_item, radarr_instance=None, sonarr_instance=None, plex_library_key=None):
        exclude = library.get("exclude", {})
        exclusion_checks = [
            ("radarr", lambda m, pmi, e: check_excluded_radarr_fields(m, pmi, e, radarr_instance)),
            ("sonarr", lambda m, pmi, e: check_excluded_sonarr_fields(m, pmi, e, sonarr_instance)),
            ("titles", lambda m, pmi, e: check_excluded_titles(m, pmi, e)),
            ("genres", lambda m, pmi, e: check_excluded_genres(m, pmi, e)),
            ("collections", lambda m, pmi, e: check_excluded_collections(m, pmi, e)),
            ("plex_labels", lambda m, pmi, e: check_excluded_labels(m, pmi, e)),
            ("release_years", lambda m, pmi, e: check_excluded_release_years(m, pmi, e)),
            ("studios", lambda m, pmi, e: check_excluded_studios(m, pmi, e)),
            ("producers", lambda m, pmi, e: check_excluded_producers(m, pmi, e)),
            ("directors", lambda m, pmi, e: check_excluded_directors(m, pmi, e)),
            ("writers", lambda m, pmi, e: check_excluded_writers(m, pmi, e)),
            ("actors", lambda m, pmi, e: check_excluded_actors(m, pmi, e)),
        ]

        for name, check in exclusion_checks:
            if not check(media_data, plex_media_item, exclude):
                return self._rejected(media_data, f"exclude.{name}")

        # Library listings return partial Plex items (e.g. only the first two
        # genres), so a tag exclusion can miss. If nothing matched on the
        # partial item, re-check tag exclusions against full metadata (#317).
        if not self.check_plex_tag_exclusions_on_full_item(
            media_data, plex_media_item, exclude
        ):
            if self._full_item_match:
                return self._rejected(
                    media_data, f"exclude.{self._full_item_match}", "matched on the full Plex metadata"
                )
            return self._rejected(
                media_data, "exclude.plex_tags", "kept because the full Plex metadata could not be loaded to check it"
            )

        # JustWatch exclusion check (requires justwatch_instance)
        justwatch_instance = self.get_justwatch_instance(library)
        if not check_excluded_justwatch(
            media_data, plex_media_item, exclude, justwatch_instance
        ):
            return self._rejected(media_data, "exclude.justwatch")

        # Seerr exclusion check (requires seerr instance)
        if not check_excluded_seerr(
            media_data, plex_media_item, exclude, self.seerr
        ):
            return self._rejected(media_data, "exclude.seerr")

        # Seerr requester watch check (requires seerr + tautulli)
        why = []
        if not check_excluded_seerr_requester_watch(
            media_data, plex_media_item, exclude, self.seerr,
            self.watch_provider, plex_library_key, why=why
        ):
            return self._rejected(media_data, "exclude.seerr", "; ".join(why) or "protected requester")

        return True

    def _plan_action(self, library):
        if library.get("_archive_stage") or not moves_to_archive(library):
            return "delete"
        return "move"

    def _plan_action_failed(self, library, media_data):
        """Remember an unfinished planned delete or move so apply can keep the plan."""
        plan = getattr(self, "plan", None)
        if plan is None or not hasattr(plan, "note_failure"):
            return
        plan.note_failure(library, media_data, "the delete or move did not finish")

    def _plan_allows(self, library, media_data):
        plan = getattr(self, "plan", None)
        if plan is None or not hasattr(plan, "allows"):
            return True
        return plan.allows(library, media_data, self._plan_action(library))

    def _plan_note(self, library, media_data, reason):
        plan = getattr(self, "plan", None)
        if plan is None or not hasattr(plan, "planned_items"):
            return
        action = self._plan_action(library)
        planned = plan.planned_items(library, action)
        if any(item.get("arr_id") == media_data.get("id") for item in planned):
            plan.note_skip(library, media_data, reason)

    def _plan_defer_if_applying(self, library, media_data):
        """Mark a planned title deferred when apply hits the run limit. True while applying."""
        plan = getattr(self, "plan", None)
        if plan is None or not hasattr(plan, "note_deferred"):
            return False
        action = self._plan_action(library)
        planned = plan.planned_items(library, action)
        if any(item.get("arr_id") == media_data.get("id") for item in planned):
            plan.note_deferred(library, media_data, "deferred by max_actions_per_run")
        return True

    def _plan_recovered(self, library, space, items):
        """Keep recovered moves only when they are in the plan being applied."""
        plan = getattr(self, "plan", None)
        if plan is None or not hasattr(plan, "allows") or not items:
            return space, items
        kept = [item for item in items if self._plan_allows(library, item)]
        if len(kept) == len(items):
            return space, items
        kept_ids = {item.get("id") for item in kept}
        dropped = [item for item in items if item.get("id") not in kept_ids]
        dropped_space = sum(
            (item.get("sizeOnDisk") or (item.get("statistics") or {}).get("sizeOnDisk", 0))
            for item in dropped
        )
        return max(0, space - dropped_space), kept

    def _rejected(self, media_data, rule, detail=None):
        """Record why a title was left alone, when a report is wanted. Always rejects."""
        if self.report is not None:
            self.report.kept(self._report_library, media_data, rule, detail)
        plan = getattr(self, "plan", None)
        if plan is not None and hasattr(plan, "note_skip"):
            reason = f"{rule}: {detail}" if detail else rule
            library = {"name": self._report_library}
            # The current library dict is stored while a plan is being applied.
            library = getattr(self, "_plan_library", None) or library
            self._plan_note(library, media_data, reason)
        return False

    def _record_matched(self, library, activity_data, media_data, plex_media_item, inclusion=None):
        """Record the conditions that made a title a candidate, for the dry run report."""
        if inclusion:
            condition = {"rule": inclusion.rule, "value": inclusion.value, "detail": inclusion.detail}
            self.report.matched(self._report_library, media_data, [condition])
            return
        conditions = []
        threshold = library.get("last_watched_threshold")
        watched = find_watched_data(plex_media_item, activity_data)
        if threshold:
            detail = (
                f"last watched {(datetime.now() - watched['last_watched']).days} days ago"
                if watched else "no watch history"
            )
            conditions.append({"rule": "last_watched_threshold", "value": threshold, "detail": detail})
        if library.get("watch_status"):
            conditions.append({
                "rule": "watch_status", "value": library["watch_status"],
                "detail": "watched" if watched else "not watched",
            })
        if library.get("added_at_threshold"):
            conditions.append({
                "rule": "added_at_threshold", "value": library["added_at_threshold"],
                "detail": f"added {(datetime.now() - plex_media_item.addedAt).days} days ago",
            })
        if library.get("apply_last_watch_threshold_to_collections"):
            conditions.append({
                "rule": "apply_last_watch_threshold_to_collections", "value": True,
                "detail": "no title of its collections was watched recently",
            })
        if not conditions:
            conditions.append({
                "rule": "no_conditions",
                "detail": "the library has no watch or age conditions, so every title that is not excluded qualifies",
            })
        _, limit_rules = library_quality_rules(library)
        if limit_rules:
            conditions.append({
                "rule": "quality",
                "value": limit_rules,
                "detail": "every file matches the library quality rules",
            })
        self.report.matched(self._report_library, media_data, conditions)

    def check_quality(self, library, media_data, radarr_instance=None, sonarr_instance=None):
        """Apply exclude.quality and the library quality limit. Missing file info keeps the title."""
        exclude_rules, limit_rules = library_quality_rules(library)
        if not exclude_rules and not limit_rules:
            return True

        files = self._load_quality_files(media_data, radarr_instance, sonarr_instance)
        title = media_data.get("title")
        if not files:
            if exclude_rules:
                logger.debug(f"{title} kept because file quality could not be read")
                return self._rejected(
                    media_data, "exclude.quality", "kept because file quality could not be read"
                )
            logger.debug(f"{title} skipped because file quality could not be read")
            return self._rejected(
                media_data, "quality", "skipped because file quality could not be read"
            )

        if exclude_rules:
            matched = any_file_matches(files, exclude_rules)
            if matched is None:
                logger.debug(f"{title} kept because file quality could not be read")
                return self._rejected(
                    media_data, "exclude.quality", "kept because file quality could not be read"
                )
            if matched:
                logger.debug(f"{title} has excluded file quality, skipping")
                return self._rejected(media_data, "exclude.quality")

        if limit_rules:
            allowed = all_files_match(files, limit_rules)
            if allowed is None:
                logger.debug(f"{title} skipped because file quality could not be read")
                return self._rejected(
                    media_data, "quality", "skipped because file quality could not be read"
                )
            if not allowed:
                logger.debug(f"{title} does not match the library quality rules, skipping")
                return self._rejected(
                    media_data, "quality", "does not match the library quality rules"
                )

        return True

    def _load_quality_files(self, media_data, radarr_instance, sonarr_instance):
        """Files for quality matching, or None when they cannot be read."""
        instance = radarr_instance or sonarr_instance
        cache_key = (id(instance), media_data.get("id"))
        if cache_key in self._quality_files:
            return self._quality_files[cache_key]
        try:
            files = (
                self._radarr_quality_files(media_data, radarr_instance)
                if radarr_instance is not None
                else self._sonarr_quality_files(media_data, sonarr_instance)
            )
        except Exception as e:
            logger.warning(
                f"Could not read file quality for {media_data.get('title')}: {e}"
            )
            files = None
        self._quality_files[cache_key] = files
        return files

    def _radarr_quality_files(self, media_data, radarr_instance):
        movie_file = media_data.get("movieFile")
        if isinstance(movie_file, dict) and (
            movie_file.get("mediaInfo") or movie_file.get("quality")
        ):
            return [movie_file]
        file_id = movie_file_id(media_data)
        if not file_id:
            return []
        fetched = radarr_instance.get_movie_file(file_id)
        if isinstance(fetched, list):
            return [item for item in fetched if isinstance(item, dict)]
        if isinstance(fetched, dict):
            return [fetched]
        return None

    def _sonarr_quality_files(self, media_data, sonarr_instance):
        files = sonarr_instance.get_episode_files(media_data["id"])
        if not isinstance(files, list):
            return None
        return [item for item in files if isinstance(item, dict)]


# Exclusion keys matched against Plex tag lists, which partial items truncate
PLEX_TAG_EXCLUSION_KEYS = (
    "genres", "collections", "plex_labels", "producers", "directors", "writers", "actors",
)


def check_excluded_radarr_fields(media_data, plex_media_item, exclude, radarr_instance):
    """
    Check if a movie should be excluded based on Radarr-specific fields.

    Args:
        media_data: Media data from Radarr (already contains full movie data from get_movies())
        plex_media_item: Plex media item
        exclude: Exclusion configuration from library
        radarr_instance: Radarr instance (may be None if not configured)

    Returns:
        True if media should NOT be excluded (i.e., is actionable)
        False if media should be excluded (i.e., skip this media)
    """
    radarr_exclusions = exclude.get("radarr", {})

    if not radarr_exclusions or not radarr_instance:
        return True

    # For movies, media_data already contains the movie data from Radarr's get_movies()
    # We use this directly rather than fetching again (same pattern as check_excluded_sonarr_fields)
    radarr_media_item = media_data

    if 'monitored' in radarr_exclusions and radarr_exclusions.get("monitored") == radarr_media_item.get("monitored"):
        logger.debug(f"{media_data['title']} has excluded radarr monitored status, skipping")
        return False

    if (radarr_exclusions.get('quality_profiles')
            and radarr_instance.check_movie_has_quality_profiles(
                radarr_media_item,
                radarr_exclusions.get('quality_profiles')
            )
    ):
        logger.debug(f"{media_data['title']} has excluded radarr quality profiles, skipping")
        return False

    if radarr_exclusions.get('tags') and radarr_instance.check_movie_has_tags(radarr_media_item,
                                                                              radarr_exclusions.get('tags')):
        logger.debug(f"{media_data['title']} has excluded radarr tags, skipping")
        return False

    if radarr_exclusions.get('paths'):
        for path in radarr_exclusions.get('paths'):
            if path in radarr_media_item.get('path', ''):
                logger.debug(f"{media_data['title']} has excluded radarr path, skipping")
                return False

    return True


def check_excluded_sonarr_fields(media_data, plex_media_item, exclude, sonarr_instance):
    """
    Check if a TV show should be excluded based on Sonarr-specific fields.

    Args:
        media_data: Media data from Sonarr
        plex_media_item: Plex media item
        exclude: Exclusion configuration from library
        sonarr_instance: DSonarr instance (may be None if not configured)

    Returns:
        True if media should NOT be excluded (i.e., is actionable)
        False if media should be excluded (i.e., skip this media)
    """
    sonarr_exclusions = exclude.get("sonarr", {})

    if not sonarr_exclusions or not sonarr_instance:
        return True

    # For TV shows, media_data already contains the series data from Sonarr
    # We use this directly rather than fetching again
    sonarr_media_item = media_data

    # Check status exclusion
    if sonarr_exclusions.get('status'):
        series_status = sonarr_media_item.get("status", "").lower()
        excluded_statuses = [s.lower() for s in sonarr_exclusions.get('status')]
        if series_status in excluded_statuses:
            logger.debug(f"{media_data['title']} has excluded sonarr status '{series_status}', skipping")
            return False

    # Check monitored exclusion
    if 'monitored' in sonarr_exclusions and sonarr_exclusions.get("monitored") == sonarr_media_item.get("monitored"):
        logger.debug(f"{media_data['title']} has excluded sonarr monitored status, skipping")
        return False

    # Check quality profiles exclusion
    if (sonarr_exclusions.get('quality_profiles')
            and sonarr_instance.check_series_has_quality_profiles(
                sonarr_media_item,
                sonarr_exclusions.get('quality_profiles')
            )
    ):
        logger.debug(f"{media_data['title']} has excluded sonarr quality profiles, skipping")
        return False

    # Check tags exclusion
    if sonarr_exclusions.get('tags') and sonarr_instance.check_series_has_tags(
            sonarr_media_item,
            sonarr_exclusions.get('tags')
    ):
        logger.debug(f"{media_data['title']} has excluded sonarr tags, skipping")
        return False

    # Check paths exclusion
    if sonarr_exclusions.get('paths'):
        for path in sonarr_exclusions.get('paths'):
            if path in sonarr_media_item.get('path', ''):
                logger.debug(f"{media_data['title']} has excluded sonarr path, skipping")
                return False

    return True


def check_excluded_titles(media_data, plex_media_item, exclude):
    for title in exclude.get("titles", []):
        if title.lower() == plex_media_item.title.lower():
            logger.debug(f"{media_data['title']} has excluded title {title}, skipping")
            return False
    return True


def check_excluded_genres(media_data, plex_media_item, exclude):
    for genre in exclude.get("genres", []):
        if genre.lower() in (g.tag.lower() for g in plex_media_item.genres):
            logger.debug(f"{media_data['title']} has excluded genre {genre}, skipping")
            return False
    return True


def check_excluded_collections(media_data, plex_media_item, exclude):
    for collection in exclude.get("collections", []):
        if collection.lower() in (g.tag.lower() for g in plex_media_item.collections):
            logger.debug(
                f"{media_data['title']} has excluded collection {collection}, skipping"
            )
            return False
    return True


def check_excluded_labels(media_data, plex_media_item, exclude):
    for label in exclude.get("plex_labels", []):
        if label.lower() in (g.tag.lower() for g in plex_media_item.labels):
            logger.debug(f"{media_data['title']} has excluded label {label}, skipping")
            return False
    return True


def check_excluded_release_years(media_data, plex_media_item, exclude):
    if (
            exclude.get("release_years", 0)
            and plex_media_item.year
            and plex_media_item.year >= datetime.now().year - exclude.get("release_years")
    ):
        years = exclude.get("release_years", 0)
        logger.debug(
            f"{media_data['title']} ({plex_media_item.year}) was released within the threshold years "
            f"({datetime.now().year} - {years} = {datetime.now().year - years}), skipping"
        )
        return False
    return True


def check_excluded_studios(media_data, plex_media_item, exclude):
    excluded_studios = {s.lower() for s in exclude.get("studios", []) if s}
    if plex_media_item.studio and plex_media_item.studio.lower() in excluded_studios:
        logger.debug(
            f"{media_data['title']} has excluded studio {plex_media_item.studio}, skipping"
        )
        return False
    return True


def check_excluded_producers(media_data, plex_media_item, exclude):
    for producer in exclude.get("producers", []):
        if producer.lower() in (g.tag.lower() for g in plex_media_item.producers):
            logger.debug(
                f"{media_data['title']} [{plex_media_item}] has excluded producer {producer}, skipping"
            )
            return False
    return True


def check_excluded_directors(media_data, plex_media_item, exclude):
    for director in exclude.get("directors", []):
        if director.lower() in (g.tag.lower() for g in plex_media_item.directors):
            logger.debug(
                f"{media_data['title']} [{plex_media_item}] has excluded director {director}, skipping"
            )
            return False
    return True


def check_excluded_writers(media_data, plex_media_item, exclude):
    for writer in exclude.get("writers", []):
        if writer.lower() in (g.tag.lower() for g in plex_media_item.writers):
            logger.debug(
                f"{media_data['title']} [{plex_media_item}] has excluded writer {writer}, skipping"
            )
            return False
    return True


def check_excluded_actors(media_data, plex_media_item, exclude):
    for actor in exclude.get("actors", []):
        if actor.lower() in (g.tag.lower() for g in plex_media_item.roles):
            logger.debug(
                f"{media_data['title']} [{plex_media_item}] has excluded actor {actor}, skipping"
            )
            return False
    return True


PLEX_TAG_EXCLUSION_CHECKS = (
    lambda m, pmi, e: check_excluded_genres(m, pmi, e),
    lambda m, pmi, e: check_excluded_collections(m, pmi, e),
    lambda m, pmi, e: check_excluded_labels(m, pmi, e),
    lambda m, pmi, e: check_excluded_producers(m, pmi, e),
    lambda m, pmi, e: check_excluded_directors(m, pmi, e),
    lambda m, pmi, e: check_excluded_writers(m, pmi, e),
    lambda m, pmi, e: check_excluded_actors(m, pmi, e),
)


def check_excluded_justwatch(media_data, plex_media_item, exclude, justwatch_instance):
    """
    Check if media should be excluded based on JustWatch streaming availability.

    Args:
        media_data: Media data from Sonarr/Radarr
        plex_media_item: Plex media item
        exclude: Exclusion configuration from library
        justwatch_instance: JustWatch instance (may be None if not configured)

    Returns:
        True if media should NOT be excluded (i.e., is actionable)
        False if media should be excluded (i.e., skip this media)

    Fails safe: if the JustWatch API cannot be queried (timeout, rate limit,
    network error), the item is excluded from deletion this run rather than
    treating the outage as "not available on streaming".
    """
    jw_config = exclude.get("justwatch", {})

    if not jw_config or not justwatch_instance:
        return True

    title = media_data.get("title") or plex_media_item.title
    year = media_data.get("year") or plex_media_item.year
    # Determine media type based on data structure
    media_type = "movie" if "tmdbId" in media_data else "show"

    try:
        # Check available_on mode (exclude if available on specified providers)
        if providers := jw_config.get("available_on"):
            if justwatch_instance.available_on(title, year, media_type, providers):
                logger.debug(
                    f"{title} is available on streaming service(s) {providers}, skipping"
                )
                return False

        # Check not_available_on mode (exclude if NOT available on specified providers)
        if providers := jw_config.get("not_available_on"):
            if justwatch_instance.is_not_available_on(title, year, media_type, providers):
                logger.debug(
                    f"{title} is not available on streaming service(s) {providers}, skipping"
                )
                return False
    except JustWatchError as e:
        logger.warning(
            f"Could not check JustWatch availability for '{title}' ({year}): {e}. "
            "Failing safe and skipping this item for this run."
        )
        return False

    return True


def check_excluded_seerr(media_data, plex_media_item, exclude, seerr_instance):
    """
    Check if media should be excluded/included based on Seerr requests.

    Args:
        media_data: Media data from Sonarr/Radarr
        plex_media_item: Plex media item
        exclude: Exclusion configuration from library
        seerr_instance: Seerr instance (may be None if not configured)

    Returns:
        True if media should NOT be excluded (i.e., is actionable)
        False if media should be excluded (i.e., skip this media)
    """
    from app.modules.seerr import (
        REQUEST_STATUS_PENDING,
        REQUEST_STATUS_APPROVED,
        REQUEST_STATUS_DECLINED,
    )

    seerr_config = exclude.get("seerr", {})

    if not seerr_config or not seerr_instance:
        return True

    tmdb_id = media_data.get("tmdbId")
    if not tmdb_id:
        logger.debug(
            f"'{media_data.get('title')}' has no TMDB ID, cannot check Seerr requests"
        )
        return True

    mode = seerr_config.get("mode", "exclude")
    users = seerr_config.get("users")
    include_pending = seerr_config.get("include_pending", True)
    request_status_filter = seerr_config.get("request_status")
    min_request_age_days = seerr_config.get("min_request_age_days")

    # Map status names to constants
    status_name_map = {
        "pending": REQUEST_STATUS_PENDING,
        "approved": REQUEST_STATUS_APPROVED,
        "declined": REQUEST_STATUS_DECLINED,
    }

    # Get request data for advanced filtering
    request_data = seerr_instance.get_request_data(tmdb_id)

    # Basic request check (considering users and include_pending)
    if users:
        is_requested = seerr_instance.is_requested_by(tmdb_id, users, include_pending)
    else:
        is_requested = seerr_instance.is_requested(tmdb_id, include_pending)

    # Apply request_status filter if specified
    if is_requested and request_status_filter and request_data:
        # Convert status filter to numeric values
        allowed_statuses = [
            status_name_map.get(s.lower())
            for s in request_status_filter
            if s.lower() in status_name_map
        ]
        if allowed_statuses:
            current_status = request_data.get("status")
            if current_status not in allowed_statuses:
                # Request exists but doesn't match status filter
                is_requested = False
                logger.debug(
                    f"'{media_data.get('title')}' request status doesn't match filter {request_status_filter}, treating as not requested"
                )

    # Apply min_request_age_days filter if specified
    if is_requested and min_request_age_days and request_data:
        created_at = request_data.get("created_at")
        if created_at:
            try:
                # Parse ISO format date string
                request_date = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                age_days = (datetime.now(request_date.tzinfo) - request_date).days
                if age_days < min_request_age_days:
                    # Request is too recent
                    is_requested = False
                    logger.debug(
                        f"'{media_data.get('title')}' request is only {age_days} days old (min: {min_request_age_days}), treating as not requested"
                    )
            except (ValueError, TypeError) as e:
                logger.debug(f"Could not parse request date for '{media_data.get('title')}': {e}")

    if mode == "exclude":
        # Exclude mode: skip requested items (don't delete them)
        if is_requested:
            logger.debug(
                f"'{media_data.get('title')}' has Seerr request, skipping"
            )
            return False
    elif mode == "include_only":
        # Include-only mode: ONLY delete items that were requested
        if not is_requested:
            logger.debug(
                f"'{media_data.get('title')}' not requested via Seerr, skipping"
            )
            return False

    return True


def _resolve_tautulli_username(request_data, user_mapping):
    """
    Resolve the Tautulli username for a Seerr requester.

    Resolution order:
    1. Manual user_mapping (case-insensitive match against username, plexUsername, email)
    2. plexUsername from Seerr (most reliable auto-match)
    3. Seerr username as fallback

    Args:
        request_data: Request data from Seerr containing 'requested_by' info
        user_mapping: Dict mapping Seerr identifiers to Tautulli usernames

    Returns:
        Tautulli username string, or None if unmappable
    """
    requested_by = request_data.get("requested_by", {})
    seerr_username = requested_by.get("username", "")
    plex_username = requested_by.get("plexUsername", "")
    email = requested_by.get("email", "")

    # 1. Check manual user_mapping (case-insensitive match)
    if user_mapping:
        mapping_lower = {k.lower(): v for k, v in user_mapping.items()}
        for identifier in [seerr_username, plex_username, email]:
            if identifier and identifier.lower() in mapping_lower:
                return mapping_lower[identifier.lower()]

    # 2. Use plexUsername (most reliable auto-match with Tautulli)
    if plex_username:
        return plex_username

    # 3. Fall back to Seerr username
    if seerr_username:
        return seerr_username

    return None


def check_excluded_seerr_requester_watch(
    media_data, plex_media_item, exclude, seerr_instance, tautulli_instance, plex_library_key,
    why=None,
):
    """
    Check if media should be protected because the Seerr requester hasn't watched it.

    Args:
        media_data: Media data from Sonarr/Radarr
        plex_media_item: Plex media item
        exclude: Exclusion configuration from library
        seerr_instance: Seerr instance (may be None)
        tautulli_instance: Tautulli instance (may be None)
        plex_library_key: Plex library section key for Tautulli queries

    Returns:
        True if media should NOT be excluded (i.e., is actionable / allow deletion)
        False if media should be excluded (i.e., protect from deletion)

    why: optional list. When the title is protected, the reason is appended (for the dry run report).
    """
    seerr_config = exclude.get("seerr", {})
    protect_config = seerr_config.get("protect_unwatched_requesters", {})

    if not protect_config or not protect_config.get("enabled", True):
        return True

    if not seerr_instance or not tautulli_instance:
        return True

    tmdb_id = media_data.get("tmdbId")
    if not tmdb_id:
        return True

    # Get request data from Seerr
    request_data = seerr_instance.get_request_data(tmdb_id)
    if not request_data:
        # No request exists — not protected by this feature
        return True

    # Check request age against grace period and max protection
    created_at = request_data.get("created_at")
    if created_at:
        try:
            request_date = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            age_days = (datetime.now(request_date.tzinfo) - request_date).days

            min_age = protect_config.get("min_request_age_days", 0)
            if age_days < min_age:
                logger.debug(
                    f"'{media_data.get('title')}' request is {age_days} days old "
                    f"(grace period: {min_age} days), protecting"
                )
                if why is not None:
                    why.append(f"the request is {age_days} days old, inside min_request_age_days ({min_age})")
                return False  # Protect: within grace period

            max_days = protect_config.get("max_protection_days")
            if max_days is not None and age_days > max_days:
                logger.debug(
                    f"'{media_data.get('title')}' request is {age_days} days old "
                    f"(max protection: {max_days} days), allowing deletion"
                )
                return True  # Allow deletion: protection expired
        except (ValueError, TypeError) as e:
            logger.debug(
                f"Could not parse request date for '{media_data.get('title')}': {e}"
            )

    # Resolve Tautulli username
    user_mapping = protect_config.get("user_mapping", {})
    tautulli_user = _resolve_tautulli_username(request_data, user_mapping)

    if not tautulli_user:
        logger.debug(
            f"'{media_data.get('title')}' requested by unmappable user, protecting by default"
        )
        if why is not None:
            why.append("the requester has no Tautulli user in user_mapping, so watching cannot be checked")
        return False  # Protect: can't determine if user watched

    # Determine the appropriate rating key for the Tautulli query
    rating_key = str(plex_media_item.ratingKey)
    grandparent_rating_key = None

    # For TV shows, use grandparent_rating_key (the series key)
    if hasattr(plex_media_item, "grandparentRatingKey") and plex_media_item.grandparentRatingKey:
        grandparent_rating_key = str(plex_media_item.grandparentRatingKey)
    elif media_data.get("statistics"):
        # Sonarr data indicates TV show — the plex_media_item IS the show (grandparent)
        grandparent_rating_key = rating_key
        rating_key = None

    # Check if the requester has watched it
    watched = tautulli_instance.has_user_watched(
        section=plex_library_key,
        rating_key=rating_key,
        grandparent_rating_key=grandparent_rating_key,
        user=tautulli_user,
    )

    if not watched:
        logger.debug(
            f"'{media_data.get('title')}' not watched by requester '{tautulli_user}', protecting"
        )
        if why is not None:
            why.append(f"the requester ({tautulli_user}) has not watched it")
        return False  # Protect: requester hasn't watched

    logger.debug(
        f"'{media_data.get('title')}' watched by requester '{tautulli_user}', allowing normal rules"
    )
    return True  # Allow: requester has watched


class WatchActivityIndex:
    """Index a library's activity snapshot without scanning it for each item.

    Candidate substring lengths preserve legacy GUID alias matching without
    storing a dictionary per character. Numeric keys remain exact-only.
    Lookup work depends on the Plex GUID length, not the watch history size.
    """

    def __init__(self, activity_data):
        self.by_key = dict(activity_data)
        self.by_title_year = {}
        self.guid_key_lengths = set()
        for key, history in self.by_key.items():
            title_year = (history["title"], history["year"])
            if history["year"]:
                self._remember(self.by_title_year, title_year, history)
            if not key.isdigit():
                self.guid_key_lengths.add(len(key))

    @staticmethod
    def _remember(mapping, key, history):
        previous = mapping.get(key)
        if previous is None or (history.get("last_watched") or datetime.min) > (
            previous.get("last_watched") or datetime.min
        ):
            mapping[key] = history

    def find(self, item):
        matches = []
        for key in [item.guid, str(getattr(item, "ratingKey", "")), *provider_refs_from_plex(item)]:
            if history := self.by_key.get(key):
                matches.append(history)
        if item.year:
            for year in (item.year - 1, item.year, item.year + 1):
                if history := self.by_title_year.get((item.title, year)):
                    matches.append(history)
        matches.extend(self._guid_matches(item.guid))
        return max(matches, key=lambda history: history.get("last_watched") or datetime.min, default=None)

    def _guid_matches(self, guid):
        # Probe only lengths that can occur in this GUID, never the history keys.
        for length in range(len(guid) + 1):
            if length not in self.guid_key_lengths:
                continue
            for start in range(len(guid) - length + 1):
                fragment = guid[start:start + length]
                if not fragment.isdigit() and (history := self.by_key.get(fragment)):
                    yield history


def find_watched_data(plex_media_item, activity_data):
    """Return the most recent matching history entry for a Plex item.

    A title, rating-key, or GUID alias can be older than a provider-ref
    play of the same item. Collect every match and keep the newest
    last_watched so a later Tracearr key cannot be hidden by an earlier
    alias. Tautulli and Plex still resolve to the same entry they did
    before when every alias shares one timestamp.
    """
    if isinstance(activity_data, WatchActivityIndex):
        return activity_data.find(plex_media_item)
    matches = []

    if resp := activity_data.get(plex_media_item.guid):
        matches.append(resp)

    # Match by Plex rating key - needed for TV shows where the activity data
    # GUID is the episode GUID, not the show GUID
    rating_key = getattr(plex_media_item, "ratingKey", None)
    if rating_key and (resp := activity_data.get(str(rating_key))):
        matches.append(resp)

    for guid, history in activity_data.items():
        # Numeric keys are rating keys, matched exactly above. A substring test
        # would find "40" inside an unrelated item's hex GUID.
        if (
                not guid.isdigit() and guid_matches(plex_media_item, guid)
        ) or title_and_year_match(plex_media_item, history):
            matches.append(history)

    # Tracearr keys plays by provider refs (movie:tmdb:27205).
    for ref in provider_refs_from_plex(plex_media_item):
        if resp := activity_data.get(ref):
            matches.append(resp)

    if not matches:
        return None
    return max(matches, key=lambda item: item.get("last_watched") or datetime.min)


_PROVIDER_GUID = re.compile(
    r"(?:com\.plexapp\.agents\.)?(themoviedb|tmdb|thetvdb|tvdb|imdb)://([^/?]+)",
    re.IGNORECASE,
)
_PROVIDER_MAP = {
    "themoviedb": "tmdb",
    "tmdb": "tmdb",
    "thetvdb": "tvdb",
    "tvdb": "tvdb",
    "imdb": "imdb",
}


def _tracearr_kind(plex_type):
    if plex_type in ("movie", "show", "episode"):
        return plex_type
    return None


def _plex_guid_strings(plex_media_item):
    values = []
    guid = getattr(plex_media_item, "guid", None)
    if guid:
        values.append(guid)
    for entry in getattr(plex_media_item, "guids", None) or []:
        value = entry.id if hasattr(entry, "id") else entry
        if value:
            values.append(value)
    return values


def _parse_provider_guid(raw):
    match = _PROVIDER_GUID.search(str(raw))
    if not match:
        return None
    return _PROVIDER_MAP[match.group(1).lower()], match.group(2)


def provider_refs_from_plex(plex_media_item):
    kind = _tracearr_kind(getattr(plex_media_item, "type", None))
    if not kind:
        return []
    refs = []
    seen = set()
    for raw in _plex_guid_strings(plex_media_item):
        parsed = _parse_provider_guid(raw)
        if not parsed:
            continue
        ref = f"{kind}:{parsed[0]}:{parsed[1]}"
        if ref not in seen:
            seen.add(ref)
            refs.append(ref)
    return refs


def guid_matches(plex_media_item, guid):
    return guid in plex_media_item.guid


def title_and_year_match(plex_media_item, history):
    return bool(
            history["title"] == plex_media_item.title
            and history["year"]
            and plex_media_item.year
            and (abs(plex_media_item.year - history["year"])) <= 1
    )


def sort_media(media_list, sort_config, activity_data=None, plex_guid_item_pair=None):
    """Sort media by one or more fields with configurable order per field.

    Special handling for 'last_watched' field:
    - Unwatched items (inf) ALWAYS come first, regardless of order setting
    - The order setting only affects how watched items are sorted among themselves
    - This ensures unwatched content is prioritized for deletion before recently-watched content
    """
    from functools import cmp_to_key

    field_str = sort_config.get("field", "title")
    order_str = sort_config.get("order", "asc")

    fields = [f.strip() for f in field_str.split(",")]
    orders = [o.strip() for o in order_str.split(",")]

    # Extend orders to match fields length (reuse last order)
    while len(orders) < len(fields):
        orders.append(orders[-1])

    logger.debug(f"Sorting media by {fields} with orders {orders}")

    def compare_items(a, b):
        """Compare two media items using multi-level sort criteria."""
        for field, order in zip(fields, orders):
            key_func = get_sort_key_function(field, activity_data, plex_guid_item_pair)
            val_a = key_func(a)
            val_b = key_func(b)

            if val_a == val_b:
                continue

            # Handle None values - push to end
            if val_a is None:
                return 1 if order == "asc" else -1
            if val_b is None:
                return -1 if order == "asc" else 1

            # Special handling for last_watched: unwatched items (inf) ALWAYS come first
            # This ensures unwatched content is deleted before watched content, regardless
            # of the order setting. The order only affects sorting among watched items.
            if field == "last_watched":
                a_unwatched = val_a == float('inf')
                b_unwatched = val_b == float('inf')
                if a_unwatched and not b_unwatched:
                    return -1  # Unwatched 'a' comes first
                if b_unwatched and not a_unwatched:
                    return 1   # Unwatched 'b' comes first
                # Both watched or both unwatched - apply normal order

            # Compare values
            if val_a < val_b:
                return -1 if order == "asc" else 1
            else:
                return 1 if order == "asc" else -1

        return 0

    return sorted(media_list, key=cmp_to_key(compare_items))


def get_sort_key_function(sort_field, activity_data=None, plex_guid_item_pair=None):
    """Get the sort key function for a given field."""

    def get_last_watched_days(media_item):
        """Return days since last watched, or infinity for unwatched items."""
        if activity_data is None or plex_guid_item_pair is None:
            return float('inf')

        plex_item = get_plex_item_for_sort(media_item, plex_guid_item_pair)
        if plex_item is None:
            return float('inf')

        watched_data = find_watched_data(plex_item, activity_data)
        if watched_data is None:
            return float('inf')

        return (datetime.now() - watched_data["last_watched"]).days

    sort_key_functions = {
        "title": lambda media_item: media_item.get("sortTitle", ""),
        "size": lambda media_item: media_item.get("sizeOnDisk")
                                   or media_item.get("statistics", {}).get("sizeOnDisk", 0),
        "release_year": lambda media_item: media_item.get("year", 0),
        "runtime": lambda media_item: media_item.get("runtime", 0),
        "added_date": lambda media_item: media_item.get("added", ""),
        "rating": lambda media_item: get_rating(media_item),
        "seasons": lambda media_item: media_item.get("statistics", {}).get(
            "seasonCount", 1
        ),
        "episodes": lambda media_item: media_item.get("statistics", {}).get(
            "totalEpisodeCount", 1
        ),
        "last_watched": get_last_watched_days,
    }

    return sort_key_functions.get(sort_field, sort_key_functions["title"])


def get_plex_item_for_sort(media_data, plex_guid_item_pair):
    """Lightweight Plex item lookup for sorting purposes."""
    for plex_guid, plex_item in plex_guid_item_pair:
        # Try GUID-based matching (most reliable)
        if media_data.get("imdbId") and f"imdb://{media_data['imdbId']}" in plex_guid:
            return plex_item
        if media_data.get("tmdbId") and f"tmdb://{media_data['tmdbId']}" in plex_guid:
            return plex_item
        if media_data.get("tvdbId") and f"tvdb://{media_data['tvdbId']}" in plex_guid:
            return plex_item

    # Fallback to title+year matching
    media_title = media_data.get("title")
    if media_title:
        for plex_guid, plex_item in plex_guid_item_pair:
            if (plex_item.title.lower() == media_title.lower()
                and media_data.get("year")
                and plex_item.year
                and abs(plex_item.year - media_data["year"]) <= 2):
                return plex_item

    return None


def get_rating(media_item):
    ratings = media_item.get("ratings", {})
    return (
            ratings.get("imdb", {}).get("value", 0)
            or ratings.get("tmdb", {}).get("value", 0)
            or ratings.get("value", 0)
    )


def _get_config_value(config, key, default=None):
    return config[key] if key in config else default


class PartialDeletionError(Exception):
    """A library stopped after confirmed deletions; keep those results with the original failure."""

    def __init__(self, error, saved_space, deleted_items, moved=False):
        super().__init__(str(error))
        self.error = error
        self.saved_space = saved_space
        self.deleted_items = tuple(deleted_items)
        self.moved = moved


class ConfigurationError(Exception):
    """Raised when there's a configuration error that prevents processing."""
    pass


class WatchDataError(Exception):
    """Raised when watch activity data looks unusable for deletion decisions.

    An empty activity set makes every item look never-watched, which with
    unwatched/threshold rules turns the entire library into deletion
    candidates. Callers must handle this error and skip the library instead.
    """
    pass


def library_meets_disk_space_threshold(library, dpyarr_instance):
    for item in library.get("disk_size_threshold", []):
        path = item.get("path")
        threshold = item.get("threshold")
        disk_space = dpyarr_instance.get_disk_space()
        folder_found = False
        for folder in disk_space:
            if folder["path"] == path:
                folder_found = True
                free_space = folder["freeSpace"]
                logger.debug(
                    f"Free space for '{path}': {print_readable_freed_space(free_space)} (threshold: {threshold})"
                )
                if free_space > parse_size_to_bytes(threshold):
                    logger.info(
                        f"Skipping library '{library.get('name')}' as free space is above threshold ({print_readable_freed_space(free_space)} > {threshold})"
                    )
                    return False
        if not folder_found:
            raise ConfigurationError(
                f"Could not find folder '{path}' in server instance for library '{library.get('name')}'. "
                f"Check that the path matches a root folder in your Radarr/Sonarr settings."
            )
    return True
