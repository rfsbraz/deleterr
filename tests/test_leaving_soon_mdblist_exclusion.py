"""Leaving Soon honours exclude.mdblist like the normal deletion flow."""

from datetime import datetime
from unittest.mock import MagicMock, patch

from app.deleterr import Deleterr
from app.media_cleaner import MediaCleaner

LEAVING_SOON = {"collection": {"name": "Leaving Soon"}, "batch_size": 5}
LIST_URL = "https://mdblist.com/lists/someone/keep-these"
MOVIES = {1: "Alpha", 2: "Beta", 3: "Gamma"}
SHOWS = {11: "Show A", 12: "Show B", 13: "Show C"}
MDBLIST = {"lists": [LIST_URL]}


def _plex_item(rating_key, title, kind):
    return MagicMock(
        guid=f"plex://{kind}/{rating_key}", guids=[], ratingKey=rating_key,
        title=title, year=2001, collections=[], genres=[], labels=[],
        studio=None, addedAt=datetime(2015, 1, 1),
    )


def _mdblist_response(url, **kwargs):
    """MDBList says Beta (tmdb 2) and Show B (tvdb 12) are on the list."""
    response = MagicMock(headers={})
    response.json.return_value = {"movies": [{"id": 2}], "shows": [{"tvdb_id": 12}]}
    return response


def _build(mdblist_key="KEY"):
    """Real Deleterr and MediaCleaner. Only Plex, Radarr, Sonarr, the watch provider and MDBList HTTP are faked."""
    settings = {"plex": {"url": "http://plex", "token": "t"}, "dry_run": True}
    if mdblist_key:
        settings["mdblist"] = {"api_key": mdblist_key}
    config = MagicMock(settings=settings)
    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)
    cleaner.watch_provider = MagicMock()
    cleaner.watch_provider.get_activity.return_value = {}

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
    items = [_plex_item(k, t, "movie") for k, t in MOVIES.items()]
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = items
    plex_library.collections.return_value = []
    deleterr.media_server.get_library.return_value = plex_library
    deleterr.media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
    radarr = MagicMock()
    radarr.get_movies.return_value = [
        {"id": k, "title": t, "year": 2001, "tmdbId": k, "alternateTitles": [],
         "movieFileId": 1, "sizeOnDisk": 100, "path": f"/movies/{t}"}
        for k, t in MOVIES.items()
    ]
    return radarr


def _show_setup(deleterr):
    items = [_plex_item(k, t, "show") for k, t in SHOWS.items()]
    plex_library = MagicMock(key=2, totalSize=len(items))
    plex_library.all.return_value = items
    plex_library.collections.return_value = []
    deleterr.media_server.get_library.return_value = plex_library
    deleterr.media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
    shows = [
        {"id": k, "title": t, "year": 2001, "tvdbId": k, "alternateTitles": [],
         "seriesType": "standard", "path": f"/tv/{t}",
         "statistics": {"sizeOnDisk": 100, "episodeFileCount": 3}}
        for k, t in SHOWS.items()
    ]
    return MagicMock(), shows


def _death_row(deleterr, instance, library, media_type, all_data=None):
    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True), \
            patch("app.modules.mdblist.requests.get", side_effect=_mdblist_response):
        return deleterr._process_death_row(library, instance, media_type, all_data)


def _movie_library(**extra):
    return {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON, **extra}


def _show_library(**extra):
    return {"name": "TV", "sonarr": "Sonarr", "leaving_soon": LEAVING_SOON, **extra}


def _titles(items):
    return sorted(m["title"] for m in items)


def test_mdblist_excluded_movie_is_not_tagged():
    deleterr = _build()
    radarr = _movie_setup(deleterr)
    library = _movie_library(exclude={"mdblist": MDBLIST})

    _, _, preview, *_ = _death_row(deleterr, radarr, library, "movie")

    assert _titles(preview) == ["Alpha", "Gamma"]


def test_mdblist_excluded_show_is_not_tagged():
    deleterr = _build()
    sonarr, shows = _show_setup(deleterr)
    library = _show_library(exclude={"mdblist": MDBLIST})

    _, _, preview, *_ = _death_row(deleterr, sonarr, library, "show", shows)

    assert _titles(preview) == ["Show A", "Show C"]


def test_mdblist_excluded_movie_on_death_row_is_not_deleted():
    deleterr = _build()
    radarr = _movie_setup(deleterr)
    deleterr.config.settings["dry_run"] = False
    deleterr._get_death_row_items.return_value = [MagicMock(ratingKey=2, title="Beta")]
    deleterr.state_manager.get_tagged_dates.return_value = {"2": "2020-01-01T00:00:00"}
    library = _movie_library(exclude={"mdblist": MDBLIST})

    _, deleted, *_ = _death_row(deleterr, radarr, library, "movie")

    assert deleted == []
    radarr.del_movie.assert_not_called()


def test_leaving_soon_candidates_match_the_normal_flow():
    deleterr = _build()
    radarr = _movie_setup(deleterr)
    library = _movie_library(exclude={"mdblist": MDBLIST})

    with patch("app.modules.mdblist.requests.get", side_effect=_mdblist_response):
        normal = deleterr.media_cleaner.get_ordered_candidates(library, radarr, "movie")
    _, _, preview, *_ = _death_row(deleterr, radarr, library, "movie")

    assert _titles(preview) == _titles(normal) == ["Alpha", "Gamma"]


def test_no_mdblist_config_changes_nothing():
    deleterr = _build()
    radarr = _movie_setup(deleterr)

    with patch("app.modules.mdblist.requests.get") as get:
        _, _, preview, *_ = _death_row(deleterr, radarr, _movie_library(), "movie")

    assert _titles(preview) == sorted(MOVIES.values())
    get.assert_not_called()


def test_mdblist_without_an_api_key_behaves_like_the_normal_flow():
    deleterr = _build(mdblist_key=None)
    radarr = _movie_setup(deleterr)
    library = _movie_library(exclude={"mdblist": MDBLIST})

    with patch("app.modules.mdblist.requests.get") as get:
        normal = deleterr.media_cleaner.get_ordered_candidates(library, radarr, "movie")
        _, _, preview, *_ = _death_row(deleterr, radarr, library, "movie")

    assert _titles(preview) == _titles(normal) == sorted(MOVIES.values())
    get.assert_not_called()
