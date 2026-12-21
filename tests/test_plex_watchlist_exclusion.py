"""exclude.plex_watchlist keeps watchlisted titles and stays off by default."""

from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from app.media_cleaner import MediaCleaner
from app.modules.plex_watchlist import PlexWatchlistError
from app.schema import Exclusions


WATCHLIST = {
    "tmdb": {2: {"user": "friend", "title": "Beta"}},
    "tvdb": {12: {"user": "friend", "title": "Show B"}},
    "imdb": {"tt0000002": {"user": "friend", "title": "Beta"}},
    "guids": {"plex://movie/2": {"user": "friend", "title": "Beta"}},
}


def _plex_item(rating_key, title, kind):
    return MagicMock(
        guid=f"plex://{kind}/{rating_key}", guids=[], ratingKey=rating_key,
        title=title, year=2001, collections=[], genres=[], labels=[],
        studio=None, addedAt=datetime(2015, 1, 1),
    )


@pytest.fixture
def cleaner():
    settings = {"plex": {"url": "http://plex", "token": "t"}, "dry_run": True}
    config = MagicMock(settings=settings)
    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        instance = MediaCleaner(config)
    instance.watch_provider = MagicMock()
    instance.watch_provider.get_activity.return_value = {}
    instance.trakt.get_all_items_for_url = MagicMock(return_value={})
    instance.plex_watchlist.get_items = MagicMock(return_value=WATCHLIST)
    return instance


def test_option_defaults_to_off():
    assert Exclusions().plex_watchlist is False


def test_omitted_option_does_not_fetch_watchlists(cleaner):
    library = {"name": "Movies", "exclude": {"titles": ["Other"]}}

    assert cleaner.get_plex_watchlist_items("movie", library) == {}
    cleaner.plex_watchlist.get_items.assert_not_called()


def test_enabled_option_fetches_watchlists(cleaner):
    library = {"name": "Movies", "exclude": {"plex_watchlist": True}}

    items = cleaner.get_plex_watchlist_items("movie", library)

    assert items["tmdb"][2]["user"] == "friend"
    cleaner.plex_watchlist.get_items.assert_called_once_with("movie")


def test_movie_on_a_friend_watchlist_is_kept(cleaner):
    media = {"title": "Beta", "tmdbId": 2, "imdbId": "tt0000002"}
    plex_item = _plex_item(2, "Beta", "movie")

    assert cleaner.check_plex_watchlist_items(media, plex_item, WATCHLIST) is False


def test_movie_not_on_any_watchlist_is_not_kept(cleaner):
    media = {"title": "Alpha", "tmdbId": 1, "imdbId": "tt0000001"}
    plex_item = _plex_item(1, "Alpha", "movie")

    assert cleaner.check_plex_watchlist_items(media, plex_item, WATCHLIST) is True


def test_show_on_a_watchlist_matches_tvdb(cleaner):
    media = {"title": "Show B", "tvdbId": 12}
    plex_item = _plex_item(12, "Show B", "show")

    assert cleaner.check_plex_watchlist_items(media, plex_item, WATCHLIST) is False


def test_guid_match_protects_a_title_without_arr_ids(cleaner):
    media = {"title": "Beta"}
    plex_item = _plex_item(2, "Beta", "movie")

    assert cleaner.check_plex_watchlist_items(media, plex_item, WATCHLIST) is False


def test_extra_plex_imdb_guid_matches_watchlist_provider_index(cleaner):
    media = {"title": "Show B"}
    plex_item = _plex_item(99, "Show B", "show")
    plex_item.guid = "plex://show/library"
    plex_item.guids = [MagicMock(id="imdb://tt0000012")]
    watchlist = {
        "tmdb": {},
        "tvdb": {},
        "imdb": {"tt0000012": {"user": "friend", "title": "Show B"}},
        "guids": {"plex://show/watchlist": {"user": "friend", "title": "Show B"}},
    }

    assert cleaner.check_plex_watchlist_items(media, plex_item, watchlist) is False


def test_extra_plex_tmdb_guid_matches_watchlist_provider_index(cleaner):
    media = {"title": "Beta"}
    plex_item = _plex_item(99, "Beta", "movie")
    plex_item.guid = "plex://movie/library"
    plex_item.guids = [MagicMock(id="tmdb://2")]

    assert cleaner.check_plex_watchlist_items(media, plex_item, WATCHLIST) is False


def test_fetch_failure_is_not_treated_as_an_empty_watchlist(cleaner):
    cleaner.plex_watchlist.get_items.side_effect = PlexWatchlistError("watchlist down")
    library = {"name": "Movies", "exclude": {"plex_watchlist": True}}

    with pytest.raises(PlexWatchlistError, match="watchlist down"):
        cleaner.get_plex_watchlist_items("movie", library)


def test_process_library_rules_skips_watchlisted_movie(cleaner):
    plex_items = [_plex_item(1, "Alpha", "movie"), _plex_item(2, "Beta", "movie")]
    plex_library = MagicMock()
    plex_library.all.return_value = plex_items
    plex_library.collections.return_value = []
    plex_library.key = 1
    movies = [
        {"id": 1, "title": "Alpha", "year": 2001, "tmdbId": 1, "imdbId": "tt0000001",
         "alternateTitles": [], "movieFileId": 1, "sizeOnDisk": 100, "path": "/movies/Alpha"},
        {"id": 2, "title": "Beta", "year": 2001, "tmdbId": 2, "imdbId": "tt0000002",
         "alternateTitles": [], "movieFileId": 2, "sizeOnDisk": 100, "path": "/movies/Beta"},
    ]
    library = {
        "name": "Movies",
        "radarr": "Radarr",
        "exclude": {"plex_watchlist": True},
    }

    candidates = list(cleaner.process_library_rules(
        library, plex_library, movies, {}, {},
        radarr_instance=MagicMock(),
        plex_watchlist_items=WATCHLIST,
    ))

    assert [item["title"] for item in candidates] == ["Alpha"]
