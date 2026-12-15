# encoding: utf-8

from datetime import datetime

from tautulli import RawAPI

from app import logger

HISTORY_PAGE_SIZE = 300
USERS_PAGE_SIZE = 200


class TautulliApiError(Exception):
    """Raised when Tautulli returns an invalid or unexpected API response."""


def filter_by_most_recent(data, key, sort_key):
    # Create an empty dictionary to hold the highest stopped value for each id
    max_sort_key = {}

    # Go through each dictionary in the list
    for item in data:
        id_ = item[key]
        sort_key_value = item[sort_key]

        # If the id isn't in max_sort_key, add it
        # If it is, but the current sort_key value is higher than the saved one, replace it
        if id_ not in max_sort_key or sort_key_value > max_sort_key[id_][sort_key]:
            max_sort_key[id_] = item

    # Convert the resulting max_sort_key dictionary to a list
    return list(max_sort_key.values())


class Tautulli:
    def __init__(self, url, api_key, ssl_verify=True):
        self.api = RawAPI(url, api_key, verify=ssl_verify)

    def test_connection(self):
        self.api.status()

    def get_users(self):
        """Every Tautulli user as {username, friendly_name}."""
        users, start = [], 0
        while True:
            page = self.api.get_users_table(start=start, length=USERS_PAGE_SIZE)
            if not isinstance(page, dict) or "data" not in page:
                raise TautulliApiError(
                    f"Tautulli returned an invalid users response: expected a dict with a 'data' key, got {type(page).__name__}"
                )
            users += [{"username": u.get("username"), "friendly_name": u.get("friendly_name")} for u in page["data"]]
            if len(page["data"]) < USERS_PAGE_SIZE:
                return users
            start += USERS_PAGE_SIZE

    def refresh_library(self, section_id):
        self.api.get_library_media_info(section_id=section_id, refresh=True)

    def get_activity(self, section, library_items=None):
        """
        Get watch activity for a library section.

        Fetches all history data from Tautulli and extracts GUID, title, year directly
        from the history response (no separate metadata API calls needed).

        Args:
            section: Plex library section ID

        Returns:
            Dictionary mapping GUID to activity data (last_watched, title, year)
        """
        logger.debug("Fetching all activity history for section %s", section)
        raw_data = self._fetch_history_data(section)

        # Return empty dictionary if no data is found
        if not raw_data:
            return {}

        key = self._determine_key(raw_data)
        filtered_data = filter_by_most_recent(raw_data, key, "stopped")

        # Extract data directly from history response - no metadata API calls needed!
        # The get_history endpoint already returns guid, title, year, grandparent_title
        last_activity = {}
        for entry in filtered_data:
            activity_entry = self._prepare_activity_entry(entry)

            guid = entry.get("guid")
            if guid:
                last_activity[guid] = activity_entry

            # For TV shows, the guid from history is the episode GUID, not the
            # show GUID. Store a second entry keyed by the show's rating key so
            # find_watched_data can match via plex_media_item.ratingKey.
            rating_key = str(entry.get(key, ""))
            if rating_key:
                last_activity[rating_key] = activity_entry

        logger.debug("Processed %d unique items from history", len(last_activity))
        return last_activity

    def _fetch_history_data(self, section):
        start = 0
        raw_data = []
        while True:
            try:
                history = self.api.get_history(
                    section_id=section,
                    order_column="date",
                    order_direction="asc",
                    start=start,
                    length=HISTORY_PAGE_SIZE,
                    include_activity=1,
                )
            except Exception as e:
                # Never return the pages collected so far as complete history.
                # Do not include provider exception text, which may contain a key.
                raise TautulliApiError(
                    f"Tautulli history request failed for section {section} "
                    f"(offset {start}, {type(e).__name__}); incomplete history "
                    "cannot be used for deletion decisions."
                ) from e
            if not isinstance(history, dict) or "data" not in history:
                raise TautulliApiError(
                    f"Tautulli returned an invalid history response for section "
                    f"{section} (offset {start}): expected a dict with a 'data' "
                    f"key, got {type(history).__name__}. Check that Tautulli is "
                    f"reachable and healthy before retrying."
                )
            if not history["data"]:
                break

            start += len(history["data"])
            raw_data.extend(history["data"])

        logger.debug("Fetched %s history entries", len(raw_data))

        return raw_data

    def _determine_key(self, raw_data):
        return (
            "grandparent_rating_key"
            if raw_data[0].get("grandparent_rating_key", "")
            else "rating_key"
        )

    def has_user_watched(self, section, rating_key, grandparent_rating_key, user):
        """
        Check if a specific user has watched a media item.

        Args:
            section: Plex library section ID
            rating_key: Rating key for movies
            grandparent_rating_key: Grandparent rating key for TV shows
            user: Tautulli username to check

        Returns:
            True if the user has watched the item, False otherwise
        """
        if not user:
            return False

        # For TV shows, use grandparent_rating_key; for movies, use rating_key
        key = grandparent_rating_key or rating_key
        if not key:
            return False

        try:
            history = self.api.get_history(
                section_id=section,
                user=user,
                grandparent_rating_key=grandparent_rating_key if grandparent_rating_key else None,
                rating_key=rating_key if not grandparent_rating_key else None,
                length=1,
            )
            data = history.get("data", [])
            return len(data) > 0
        except Exception as e:
            logger.warning(
                f"Failed to check watch history for user '{user}' (key: {key}): {e}"
            )
            return False

    def _prepare_activity_entry(self, entry):
        """
        Prepare activity entry from history data.

        For TV shows, uses grandparent_title (series name).
        For movies, uses title directly.

        Args:
            entry: History entry from Tautulli get_history

        Returns:
            Dict with last_watched, title, and year
        """
        # For TV shows, grandparent_title is the series name
        # For movies, title is the movie name
        title = entry.get("grandparent_title") or entry.get("title")
        return {
            "last_watched": datetime.fromtimestamp(entry["stopped"]),
            "title": title,
            "year": int(entry.get("year") or 0),
        }
