# encoding: utf-8

import unicodedata
from datetime import datetime
from typing import Dict, Optional

from plexapi.server import PlexServer

from app import logger
from app.modules.tautulli import TautulliApiError

_METADATA_KEY_PREFIX = "/library/metadata/"


class PlexWatchHistoryError(TautulliApiError):
    """Raised when Plex watch history can't be tied back to library items.

    Treating those plays as missing would make watched items look never
    watched (fail open), so the library must be skipped instead. Subclasses
    TautulliApiError so the existing per-library watch-provider error handling
    (scheduled runs and --free-up) skips the library.
    """


def _rating_key_value(value) -> Optional[str]:
    """Normalize a Plex ratingKey to a digit string, or None if missing."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value or not value.is_integer():
            return None
        return str(int(value))
    if isinstance(value, str) and value.isdigit():
        return value
    return None


def _metadata_key_id(value) -> Optional[str]:
    """Extract a rating key from a /library/metadata/<id> path."""
    if isinstance(value, str) and value.startswith(_METADATA_KEY_PREFIX):
        candidate = value[len(_METADATA_KEY_PREFIX):].strip("/")
        if candidate.isdigit():
            return candidate
    return None


def _show_rating_key(item) -> Optional[str]:
    """Return the show rating key for an episode history entry.

    Plex's history endpoint omits grandparentRatingKey for episodes, but
    grandparentKey ('/library/metadata/<ratingKey>') is present (#317).
    """
    rating_key = _rating_key_value(getattr(item, "grandparentRatingKey", None))
    if rating_key:
        return rating_key
    return _metadata_key_id(getattr(item, "grandparentKey", None))


def _has_live_metadata(item) -> bool:
    """True when the history row still points at library metadata.

    Deleted items keep a history row but lose ratingKey/key and, for
    episodes, the season and show identifiers. A surviving season or
    show key means the play is still live metadata.
    """
    return bool(
        _rating_key_value(getattr(item, "ratingKey", None))
        or _metadata_key_id(getattr(item, "key", None))
        or _rating_key_value(getattr(item, "parentRatingKey", None))
        or _metadata_key_id(getattr(item, "parentKey", None))
        or _show_rating_key(item)
    )


def _parse_year(value) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _history_year(item, is_episode) -> Optional[int]:
    """Return the movie year, or the show year for an episode play.

    Episode air year is not the show premiere year, so it must not be
    used to decide whether a deleted play belongs to a current show.
    """
    if not is_episode:
        return _parse_year(getattr(item, "year", None))
    year = _parse_year(getattr(item, "grandparentYear", None))
    if year:
        return year
    data = getattr(item, "_data", None)
    attrib = getattr(data, "attrib", None)
    if isinstance(attrib, dict):
        return _parse_year(attrib.get("grandparentYear"))
    return None


def _normalize_title(title) -> Optional[str]:
    """Return a comparable title, or None when the value is missing or blank."""
    if not isinstance(title, str):
        return None
    normalized = unicodedata.normalize("NFC", title).strip().casefold()
    return normalized or None


def _library_guids(item):
    """Return the GUID strings a current library item can be matched by."""
    values = []
    guid = getattr(item, "guid", None)
    if isinstance(guid, str) and guid.strip():
        values.append(guid.strip())
    for entry in getattr(item, "guids", None) or []:
        extra = getattr(entry, "id", entry)
        if isinstance(extra, str) and extra.strip():
            values.append(extra.strip())
    return values


def _retained_deleted_guid(item, is_episode) -> Optional[str]:
    """Return a leftover GUID that can still identify a deleted play.

    Episode rows keep an episode GUID, which does not identify the show.
    The show identity is grandparentGuid. Movie rows keep the movie GUID.
    """
    value = getattr(item, "grandparentGuid" if is_episode else "guid", None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _unique_library_items(items):
    unique = []
    seen = set()
    for item in items:
        marker = id(item)
        if marker not in seen:
            seen.add(marker)
            unique.append(item)
    return unique


def _index_library_items(library_items):
    """Map current library titles and GUIDs to Plex items, or None if unknown."""
    if library_items is None:
        return None
    by_title = {}
    by_guid = {}
    for item in library_items:
        title = _normalize_title(getattr(item, "title", None))
        if title:
            by_title.setdefault(title, []).append(item)
        for guid in _library_guids(item):
            by_guid.setdefault(guid, []).append(item)
    return {"by_title": by_title, "by_guid": by_guid}


def _years_compatible(library_item, activity_entry) -> bool:
    """True when a deleted play can belong to this library item.

    When both years are known they must be equal. A one-year difference can
    be a same-titled remake, and attaching that play would mark the remake
    as watched.
    """
    item_year = _parse_year(getattr(library_item, "year", None))
    entry_year = _parse_year(activity_entry.get("year"))
    if not item_year or not entry_year:
        return True
    return item_year == entry_year


def _play_predates_item(library_item, activity_entry) -> bool:
    """True when the play happened before the current item existed."""
    item_year = _parse_year(getattr(library_item, "year", None))
    last_watched = activity_entry.get("last_watched")
    if not item_year or not isinstance(last_watched, datetime):
        return False
    return last_watched.year < item_year


class PlexWatchProvider:
    """Watch data provider using Plex API directly (no Tautulli needed)."""

    def __init__(self, plex_url, plex_token, ssl_verify=False):
        session = None
        if not ssl_verify:
            import requests

            session = requests.Session()
            session.verify = False
        self.plex = PlexServer(plex_url, plex_token, session=session)
        self._account_id_cache = {}

    def test_connection(self):
        self.plex.library.sections()

    def refresh_library(self, section_id):
        self.plex.library.sectionByID(int(section_id)).refresh()

    def get_activity(self, section, library_items=None) -> Dict[str, Dict]:
        """Get watch activity for a library section.

        Fetches history from Plex and transforms into the same format as
        Tautulli: a dict keyed by GUID and rating key, with values containing
        last_watched, title, and year.

        library_items is the current Plex library. It is used to reattach
        historical plays whose metadata was deleted (including shows later
        re-added under a new rating key, or renamed while keeping the same
        GUID) without treating those plays as unresolvable live history.
        """
        history = self.plex.history(librarySectionID=int(section), maxresults=100000)

        if not history:
            return {}

        last_activity = {}
        unresolved_shows = set()
        deleted_plays = []
        library_index = _index_library_items(library_items)
        for item in history:
            viewed_at = item.viewedAt
            if not viewed_at:
                continue
            if isinstance(viewed_at, datetime):
                last_watched = viewed_at
            else:
                last_watched = datetime.fromtimestamp(float(viewed_at))

            is_episode = item.type == "episode"
            title = item.grandparentTitle if is_episode else item.title
            year = _history_year(item, is_episode)

            activity_entry = {
                "last_watched": last_watched,
                "title": title,
                "year": year,
            }

            live_metadata = _has_live_metadata(item)
            # Deleted rows can keep a stale guid. Storing that alias leaves the
            # original title and year in activity, and the ±1-year fallback can
            # mark a same-titled remake as watched. Reattachment stores the
            # compatibility-checked copy instead.
            guid = getattr(item, "guid", None)
            if live_metadata and isinstance(guid, str) and guid:
                self._update_if_newer(last_activity, guid, activity_entry)

            # Key by rating key (the show's for episodes, ratingKey for movies)
            if is_episode:
                show_guid = getattr(item, "grandparentGuid", None)
                if live_metadata and isinstance(show_guid, str) and show_guid:
                    self._update_if_newer(last_activity, show_guid, activity_entry)
                show_key = _show_rating_key(item)
                if show_key:
                    self._update_if_newer(last_activity, show_key, activity_entry)
                elif not live_metadata:
                    deleted_plays.append(
                        ("episode", activity_entry, _retained_deleted_guid(item, True))
                    )
                elif not (isinstance(show_guid, str) and show_guid):
                    unresolved_shows.add(title or "<unknown show>")
            else:
                rating_key = _rating_key_value(getattr(item, "ratingKey", None))
                if rating_key:
                    self._update_if_newer(
                        last_activity, rating_key, activity_entry
                    )
                elif not live_metadata:
                    deleted_plays.append(
                        ("movie", activity_entry, _retained_deleted_guid(item, False))
                    )

        self._apply_deleted_plays(
            last_activity, deleted_plays, library_index, unresolved_shows, section
        )

        if unresolved_shows:
            names = ", ".join(sorted(str(n) for n in unresolved_shows)[:5])
            raise PlexWatchHistoryError(
                f"Plex watch history for section {section} has plays that "
                f"can't be matched to a library item ({names}"
                f"{', ...' if len(unresolved_shows) > 5 else ''}). Treating those "
                f"items as unwatched could delete watched content, so this library "
                f"is skipped."
            )

        logger.debug("Processed %d unique items from Plex history", len(last_activity))
        return last_activity

    def has_user_watched(self, section, rating_key, grandparent_rating_key, user):
        """Check if a specific user has watched a media item.

        Args:
            section: Plex library section ID
            rating_key: Rating key for movies
            grandparent_rating_key: Grandparent rating key for TV shows
            user: Plex username to check

        Returns:
            True if the user has watched the item, False otherwise
        """
        if not user:
            return False

        key = grandparent_rating_key or rating_key
        if not key:
            return False

        account_id = self._get_account_id(user)
        if account_id is None:
            logger.warning(f"Could not find Plex account for user '{user}'")
            return False

        try:
            results = self.plex.history(
                librarySectionID=int(section),
                ratingKey=int(key),
                accountID=account_id,
                maxresults=1,
            )
            return len(results) > 0
        except Exception as e:
            logger.warning(
                f"Failed to check Plex watch history for user '{user}' "
                f"(key: {key}): {e}"
            )
            return False

    def _get_account_id(self, username) -> Optional[int]:
        """Resolve a Plex username to a SystemAccount ID, with caching."""
        if username in self._account_id_cache:
            return self._account_id_cache[username]

        try:
            for account in self.plex.systemAccounts():
                if account.name == username:
                    self._account_id_cache[username] = account.id
                    return account.id
            # Lookup succeeded but user was not found - cache the negative result
            self._account_id_cache[username] = None
            return None
        except Exception as e:
            # Do not cache on failure so subsequent calls can retry the API
            logger.warning(f"Failed to fetch Plex system accounts: {e}")
            return None

    def _apply_deleted_plays(
        self, last_activity, deleted_plays, library_index, unresolved_shows, section
    ):
        """Keep deleted-item history from aborting the library or looking unwatched.

        Plays whose Plex metadata is gone cannot be keyed by rating key. A
        leftover GUID that matches exactly one current library item identifies
        that item even if its title changed. Otherwise, if the title still
        matches one current library item, and the play could belong to that
        item, attach it. A play from before the item's premiere, or with a
        different year, belongs to content that is no longer in the library.
        """
        if not deleted_plays:
            return

        unmatched = 0
        for kind, activity_entry, retained_guid in deleted_plays:
            title = activity_entry.get("title")
            normalized_title = _normalize_title(title)

            if library_index is None:
                if not normalized_title:
                    unresolved_shows.add(
                        "<unknown show>" if kind == "episode" else "<unknown movie>"
                    )
                    continue
                self._store_unmatched_deleted_play(last_activity, kind, activity_entry)
                continue

            guid_matches = []
            if retained_guid:
                guid_matches = _unique_library_items(
                    library_index["by_guid"].get(retained_guid, [])
                )
            if len(guid_matches) > 1:
                unresolved_shows.add(
                    title.strip()
                    if isinstance(title, str) and title.strip()
                    else (retained_guid or "<unknown item>")
                )
                continue
            if len(guid_matches) == 1:
                self._attach_deleted_play(last_activity, guid_matches[0], activity_entry)
                continue

            if not normalized_title:
                # Without a title or a current GUID we cannot prove the play
                # is unrelated to a current library item.
                unresolved_shows.add(
                    "<unknown show>" if kind == "episode" else "<unknown movie>"
                )
                continue

            matches = [
                library_item
                for library_item in library_index["by_title"].get(normalized_title, [])
                if _years_compatible(library_item, activity_entry)
                and not _play_predates_item(library_item, activity_entry)
            ]
            if not matches:
                # Keep the play so a library whose remaining titles were never
                # watched is not treated as having empty watch history.
                # Drop the year so find_watched_data cannot rematch this play
                # to a same-titled current item through the ±1-year fallback.
                unmatched += 1
                self._store_unmatched_deleted_play(
                    last_activity, kind, activity_entry, clear_year=True
                )
                logger.debug(
                    "Keeping unmatched Plex history for deleted %s %r in section %s",
                    kind,
                    title,
                    section,
                )
                continue

            if len(matches) > 1:
                # Title-only matching cannot tell a re-added show from a remake.
                # Assigning the play to every match would mark an unwatched
                # remake as watched.
                unresolved_shows.add(title.strip() if isinstance(title, str) else title)
                continue

            self._attach_deleted_play(last_activity, matches[0], activity_entry)

        if unmatched:
            logger.info(
                "Kept %d Plex history play(s) in section %s for items that "
                "are no longer in the library",
                unmatched,
                section,
            )

    def _attach_deleted_play(self, last_activity, library_item, activity_entry):
        # Key the play to this item only. Clearing the year stops
        # find_watched_data from also matching a same-titled remake
        # whose year is within one year of this play. Store the current
        # item's aliases, not a leftover history GUID.
        attached = dict(activity_entry)
        attached["year"] = None
        guid = getattr(library_item, "guid", None)
        if isinstance(guid, str) and guid:
            self._update_if_newer(last_activity, guid, attached)
        rating_key = _rating_key_value(getattr(library_item, "ratingKey", None))
        if rating_key:
            self._update_if_newer(last_activity, rating_key, attached)

    def _store_unmatched_deleted_play(
        self, last_activity, kind, activity_entry, clear_year=False
    ):
        title = activity_entry.get("title")
        entry = activity_entry
        year = activity_entry.get("year")
        if clear_year:
            entry = dict(activity_entry)
            entry["year"] = None
            year = None
        synthetic_key = f"deleted:{kind}:{title}:{year}"
        self._update_if_newer(last_activity, synthetic_key, entry)

    @staticmethod
    def _update_if_newer(activity_dict, key, entry):
        """Only update the entry if it's newer than the existing one."""
        if key not in activity_dict or entry["last_watched"] > activity_dict[key]["last_watched"]:
            activity_dict[key] = entry
