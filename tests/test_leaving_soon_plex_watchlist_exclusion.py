"""Leaving Soon honours exclude.plex_watchlist like the normal deletion flow."""

from datetime import datetime
from unittest.mock import MagicMock, patch

from app.deleterr import Deleterr
from app.media_cleaner import MediaCleaner
from app.modules.plex_watchlist import PlexWatchlistError

LEAVING_SOON = {"collection": {"name": "Leaving Soon"}, "batch_size": 5}
WATCHLIST = {
    "tmdb": {2: {"user": "friend", "title": "Beta"}},
    "tvdb": {},
    "imdb": {},
    "guids": {},
}


def _plex_item(rating_key, title):
    return MagicMock(
        guid=f"plex://movie/{rating_key}", guids=[], ratingKey=rating_key,
        title=title, year=2001, collections=[], genres=[], labels=[],
        studio=None, addedAt=datetime(2015, 1, 1),
    )


def _build():
    settings = {"plex": {"url": "http://plex", "token": "t"}, "dry_run": True}
    config = MagicMock(settings=settings)
    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)
    cleaner.watch_provider = MagicMock()
    cleaner.watch_provider.get_activity.return_value = {}
    cleaner.trakt.get_all_items_for_url = MagicMock(return_value={})
    cleaner.plex_watchlist.get_items = MagicMock(return_value=WATCHLIST)

    deleterr = object.__new__(Deleterr)
    deleterr.config = config
    deleterr.media_cleaner = cleaner
    deleterr.media_server = MagicMock()
    deleterr.media_server.find_item.side_effect = (
        lambda lib, tmdb_id=None, tvdb_id=None, **kw: MagicMock(ratingKey=tmdb_id or tvdb_id)
    )
    deleterr.state_manager = MagicMock()
    deleterr._get_death_row_items = MagicMock(return_value=[])
    return deleterr


def _movie_setup(deleterr):
    items = [_plex_item(k, t) for k, t in ((1, "Alpha"), (2, "Beta"), (3, "Gamma"))]
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = items
    plex_library.collections.return_value = []
    deleterr.media_server.get_library.return_value = plex_library
    deleterr.media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
    radarr = MagicMock()
    radarr.get_movies.return_value = [
        {"id": k, "title": t, "year": 2001, "tmdbId": k, "imdbId": f"tt000000{k}",
         "alternateTitles": [], "movieFileId": 1, "sizeOnDisk": 100, "path": f"/movies/{t}"}
        for k, t in ((1, "Alpha"), (2, "Beta"), (3, "Gamma"))
    ]
    return radarr


def test_watchlisted_movie_is_not_tagged():
    deleterr = _build()
    radarr = _movie_setup(deleterr)
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON,
               "exclude": {"plex_watchlist": True}}

    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        _, _, preview, *_ = deleterr._process_death_row(library, radarr, "movie")

    assert sorted(m["title"] for m in preview) == ["Alpha", "Gamma"]


def test_omitted_option_does_not_protect_watchlisted_movie():
    deleterr = _build()
    radarr = _movie_setup(deleterr)
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON}

    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        _, _, preview, *_ = deleterr._process_death_row(library, radarr, "movie")

    assert sorted(m["title"] for m in preview) == ["Alpha", "Beta", "Gamma"]
    deleterr.media_cleaner.plex_watchlist.get_items.assert_not_called()


def test_watchlist_fetch_failure_does_not_tag_or_delete():
    deleterr = _build()
    radarr = _movie_setup(deleterr)
    deleterr.media_cleaner.plex_watchlist.get_items.side_effect = PlexWatchlistError("watchlist down")
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON,
               "exclude": {"plex_watchlist": True}}

    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        try:
            deleterr._process_death_row(library, radarr, "movie")
            raised = False
        except PlexWatchlistError:
            raised = True

    assert raised
    radarr.del_movie.assert_not_called()
