"""Configs that omit quality rules keep the previous deletion behaviour."""

import os
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import yaml

from app.media_cleaner import MediaCleaner
from app.quality import library_quality_rules

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIGS = [
    os.path.join(REPO_ROOT, "config", "settings.yaml.example"),
    *sorted(
        os.path.join(REPO_ROOT, "tests", "configs", name)
        for name in os.listdir(os.path.join(REPO_ROOT, "tests", "configs"))
        if name.endswith(".yaml")
    ),
]
OPTED_IN = "0.3.6_quality_matching.yaml"


def _libraries(path):
    with open(path) as handle:
        return (yaml.safe_load(handle) or {}).get("libraries") or []


LIBRARIES = [
    pytest.param(lib, id=f"{os.path.basename(path)}:{lib['name']}")
    for path in CONFIGS
    if not path.endswith(OPTED_IN)
    for lib in _libraries(path)
]


def test_configs_in_the_wild_do_not_set_quality_rules():
    for path in CONFIGS:
        if path.endswith(OPTED_IN):
            continue
        for library in _libraries(path):
            assert library_quality_rules(library) == (None, None)


@pytest.mark.parametrize("library", LIBRARIES)
def test_omitted_quality_rules_do_not_fetch_file_info(library):
    config = MagicMock(settings={"plex": {"url": "http://plex", "token": "t"}, "dry_run": True})
    with patch("app.media_cleaner.PlexServer"), \
            patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)

    title = "Compat Film"
    item = MagicMock(
        guid="plex://movie/1", guids=[], ratingKey=1, title=title, year=2001,
        collections=[], genres=[], labels=[], studio=None,
        addedAt=datetime(2015, 1, 1), isPartialObject=lambda: False,
    )
    plex_library = MagicMock(key=1, totalSize=1)
    plex_library.all.return_value = [item]
    cleaner.get_plex_library = MagicMock(return_value=plex_library)
    cleaner.watch_provider = MagicMock()
    cleaner.watch_provider.get_activity.return_value = {
        "plex://movie/1": {
            "last_watched": datetime.now() - timedelta(days=800),
            "title": title,
            "year": 2001,
        }
    }
    cleaner.get_trakt_items = MagicMock(return_value={})
    cleaner.get_mdblist_items = MagicMock(return_value={})
    cleaner.get_imdb_items = MagicMock(return_value={})

    instance = MagicMock()
    movie = {
        "id": 1, "title": title, "year": 2001, "alternateTitles": [],
        "movieFileId": 1, "sizeOnDisk": 100, "path": "/movies/compat",
        "tmdbId": 1, "seriesType": library.get("series_type", "standard"),
        "tvdbId": 1, "statistics": {"sizeOnDisk": 100, "episodeFileCount": 1},
    }
    instance.get_movies.return_value = [movie]
    instance.get_series.return_value = [movie]
    media_type = "movie" if library.get("radarr") else "show"
    scan_library = {
        **library,
        "last_watched_threshold": library.get("last_watched_threshold") or 30,
        "watch_status": None,
        "exclude": {},
        "include": None,
        "leaving_soon": None,
        "keep_collections_together": False,
        "apply_last_watch_threshold_to_collections": False,
    }

    candidates = cleaner.get_ordered_candidates(scan_library, instance, media_type)

    assert [item["title"] for item in candidates] == [title]
    instance.get_movie_file.assert_not_called()
    instance.get_episode_files.assert_not_called()
