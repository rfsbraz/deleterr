"""Leaving Soon honours the empty watch history guard (fixes a bypass of the normal path)."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.deleterr import Deleterr
from app.media_cleaner import MediaCleaner, WatchDataError

LEAVING_SOON = {"collection": {"name": "Leaving Soon"}, "batch_size": 5}
TITLES = {1: "Alpha", 2: "Beta", 3: "Gamma"}


def _plex_item(rating_key, title):
    return MagicMock(
        guid=f"plex://movie/{rating_key}", guids=[], ratingKey=rating_key,
        title=title, year=2001, collections=[], genres=[], labels=[],
        studio=None, addedAt=datetime(2015, 1, 1),
    )


def _build(activity):
    """Real Deleterr and MediaCleaner. Only Plex, Radarr and the watch provider are faked."""
    config = MagicMock(settings={"plex": {"url": "http://plex", "token": "t"}, "dry_run": True})
    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)

    items = [_plex_item(k, t) for k, t in TITLES.items()]
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = items
    plex_library.collections.return_value = []
    cleaner.watch_provider = MagicMock()
    cleaner.watch_provider.get_activity.return_value = activity

    radarr = MagicMock()
    radarr.get_movies.return_value = [
        {"id": k, "title": t, "year": 2001, "tmdbId": k, "alternateTitles": [],
         "movieFileId": 1, "sizeOnDisk": 100, "path": f"/movies/{t}"}
        for k, t in TITLES.items()
    ]

    deleterr = object.__new__(Deleterr)
    deleterr.config = config
    deleterr.media_cleaner = cleaner
    deleterr.media_server = MagicMock()
    deleterr.media_server.get_library.return_value = plex_library
    deleterr.media_server.find_item.side_effect = (
        lambda lib, tmdb_id=None, **kw: MagicMock(ratingKey=tmdb_id)
    )
    deleterr.state_manager = MagicMock()
    deleterr._get_death_row_items = MagicMock(return_value=[])
    return deleterr, radarr


def _death_row(deleterr, radarr, library):
    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        return deleterr._process_death_row(library, radarr, "movie")


def _library(**extra):
    return {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON, **extra}


def test_empty_watch_history_stops_leaving_soon_when_watch_rules_are_set():
    deleterr, radarr = _build(activity={})

    with pytest.raises(WatchDataError, match="allow_empty_watch_history"):
        _death_row(deleterr, radarr, _library(last_watched_threshold=30))


def test_empty_watch_history_stops_leaving_soon_for_unwatched_libraries():
    deleterr, radarr = _build(activity={})

    with pytest.raises(WatchDataError):
        _death_row(deleterr, radarr, _library(watch_status="unwatched"))


def test_allow_empty_watch_history_lets_leaving_soon_tag_everything():
    deleterr, radarr = _build(activity={})
    library = _library(last_watched_threshold=30, allow_empty_watch_history=True)

    _, deleted, preview, *_ = _death_row(deleterr, radarr, library)

    assert deleted == []
    assert sorted(m["title"] for m in preview) == sorted(TITLES.values())


def test_leaving_soon_without_watch_rules_ignores_empty_history_as_before():
    deleterr, radarr = _build(activity={})

    _, _, preview, *_ = _death_row(deleterr, radarr, _library())

    assert sorted(m["title"] for m in preview) == sorted(TITLES.values())


def test_leaving_soon_with_watch_history_is_unchanged():
    recent = {"plex://movie/2": {"last_watched": datetime.now() - timedelta(days=5),
                                 "title": "Beta", "year": 2001}}
    deleterr, radarr = _build(activity=recent)

    _, _, preview, *_ = _death_row(deleterr, radarr, _library(last_watched_threshold=30))

    assert sorted(m["title"] for m in preview) == ["Alpha", "Gamma"]


def test_expired_death_row_is_not_deleted_when_the_guard_trips():
    deleterr, radarr = _build(activity={})
    deleterr.config.settings["dry_run"] = False
    deleterr._get_death_row_items.return_value = [MagicMock(ratingKey=1, title="Alpha")]
    expired = (datetime.now() - timedelta(days=30)).isoformat()
    deleterr.state_manager.get_tagged_dates.return_value = {"1": expired}
    library = _library(last_watched_threshold=30)
    library["leaving_soon"] = {**LEAVING_SOON, "duration": "7d"}

    with pytest.raises(WatchDataError):
        _death_row(deleterr, radarr, library)

    radarr.del_movie.assert_not_called()
    deleterr.state_manager.remove_items.assert_not_called()


def test_empty_watch_history_stops_leaving_soon_for_shows_too():
    deleterr, sonarr = _build(activity={})
    library = {"name": "TV", "sonarr": "Sonarr", "leaving_soon": LEAVING_SOON,
               "last_watched_threshold": 30}

    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True), \
            pytest.raises(WatchDataError):
        deleterr._process_death_row(library, sonarr, "show", all_data=[])
