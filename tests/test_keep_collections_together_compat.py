"""keep_collections_together is off by default and changes nothing then (#425)."""

import os
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import yaml

from app.config import Config, load_config
from app.constants import COLLECTION_GROUP_KEY
from app.media_cleaner import MediaCleaner

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIGS = [
    os.path.join(REPO_ROOT, "config", "settings.yaml.example"),
    *sorted(
        os.path.join(REPO_ROOT, "tests", "configs", name)
        for name in os.listdir(os.path.join(REPO_ROOT, "tests", "configs"))
        if name.endswith(".yaml")
    ),
]
OPTED_IN = "0.3.4_keep_collections_together.yaml"


def _radarr_libraries(path):
    with open(path) as f:
        libraries = (yaml.safe_load(f) or {}).get("libraries") or []
    return [lib for lib in libraries if "radarr" in lib]


LIBRARIES = [
    pytest.param(lib, id=f"{os.path.basename(path)}:{lib['name']}")
    for path in CONFIGS
    if not path.endswith(OPTED_IN)
    for lib in _radarr_libraries(path)
]


def test_configs_in_the_wild_do_not_set_the_option():
    """The example and every older config load as they are, without the key."""
    for path in CONFIGS:
        if path.endswith(OPTED_IN):
            continue
        for lib in _radarr_libraries(path):
            assert "keep_collections_together" not in lib, path


def test_opted_in_config_loads_and_sets_the_option():
    path = os.path.join(REPO_ROOT, "tests", "configs", OPTED_IN)
    assert any(lib.get("keep_collections_together") is True for lib in _radarr_libraries(path))
    assert load_config(path).settings["libraries"]


def test_schema_default_is_off():
    from app.schema import LibraryConfig

    assert LibraryConfig.model_fields["keep_collections_together"].default is False


def _validate_library(extra):
    library = {"name": "Lib", "action_mode": "delete", **extra}
    settings = {
        "plex": {"url": "http://localhost:32400", "token": "TOKEN"},
        "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        "sonarr": [{"name": "Sonarr", "url": "http://localhost:8989", "api_key": "KEY"}],
        "libraries": [library],
    }
    return Config(settings).validate_libraries()


def test_option_is_accepted_on_a_radarr_library():
    _validate_library({"radarr": "Radarr", "keep_collections_together": True})


def test_option_is_rejected_on_a_sonarr_library():
    with patch("app.config.hang_on_error", side_effect=SystemExit(1)), pytest.raises(SystemExit):
        _validate_library({"sonarr": "Sonarr", "keep_collections_together": True})


@pytest.fixture
def media_cleaner():
    config = MagicMock(settings={"plex": {"url": "http://plex", "token": "t"}, "dry_run": True})
    with patch("app.media_cleaner.PlexServer"), \
            patch("app.modules.plex_watch_provider.PlexServer"):
        yield MediaCleaner(config)


def _scenario(media_cleaner):
    """Four movies, two in a collection, one of those watched recently."""
    items = []
    for key, title in enumerate(["Alpha", "Bravo", "Charlie", "Delta"], start=1):
        items.append(MagicMock(
            guid=f"plex://movie/{key}", guids=[], ratingKey=key, title=title, year=2001,
            collections=[], genres=[], labels=[], studio=None, addedAt=datetime(2015, 1, 1),
        ))
    collection = MagicMock(title="Franchise")
    collection.items.return_value = items[:2]
    plex_library = MagicMock(key=1, totalSize=4)
    plex_library.all.return_value = items
    plex_library.collections.return_value = [collection]
    media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
    media_cleaner.watch_provider = MagicMock()
    media_cleaner.watch_provider.get_activity.return_value = {
        "plex://movie/2": {"last_watched": datetime.now() - timedelta(days=2), "title": "Bravo", "year": 2001},
        "plex://movie/3": {"last_watched": datetime.now() - timedelta(days=4000), "title": "Charlie", "year": 2001},
    }
    radarr = MagicMock()
    radarr.get_movies.return_value = [
        {"id": i, "title": t, "year": 2001, "alternateTitles": [], "movieFileId": 1,
         "sizeOnDisk": 1, "path": f"/movies/{t}"}
        for i, t in enumerate(["Alpha", "Bravo", "Charlie", "Delta"], start=1)
    ]
    return plex_library, radarr


def _run(media_cleaner, library):
    plex_library, radarr = _scenario(media_cleaner)
    candidates = media_cleaner.get_ordered_candidates(library, radarr, "movie")
    return [dict(c) for c in candidates], plex_library.collections.call_count


@pytest.mark.parametrize("library", LIBRARIES)
def test_default_off_leaves_candidates_unchanged(media_cleaner, library):
    """Same candidates whether the key is absent or false, for every bundled library."""
    library = {k: v for k, v in library.items() if k not in ("exclude", "leaving_soon", "disk_size_threshold")}
    library["allow_empty_watch_history"] = True

    absent, absent_calls = _run(media_cleaner, library)
    off, off_calls = _run(media_cleaner, dict(library, keep_collections_together=False))

    assert [c["title"] for c in absent] == [c["title"] for c in off]
    assert all(COLLECTION_GROUP_KEY not in c for c in absent + off)
    # Collections are only fetched when the older collection setting asks for it.
    expected_calls = 1 if library.get("apply_last_watch_threshold_to_collections") else 0
    assert absent_calls == off_calls == expected_calls


# --- leaving_soon preview and process_movies limits, off vs main's slices ------

from app.deleterr import Deleterr  # noqa: E402
from app.media_cleaner import PartialDeletionError  # noqa: E402

LIMIT_VALUES = ["absent", None, 0, -1, 1, 2, 5, 20]


def _movies(count=6):
    return [
        {"id": i, "title": f"M{i}", "year": 2001, "tmdbId": i, "sizeOnDisk": 1,
         "alternateTitles": [], "movieFileId": 1, "path": f"/m/{i}"}
        for i in range(1, count + 1)
    ]


def _main_preview_limit(library):
    """The limit main slices the Leaving Soon preview with."""
    batch_size = (library.get("leaving_soon") or {}).get("batch_size")
    if batch_size is not None:
        return batch_size
    preview_next = library.get("preview_next")
    if preview_next is None:
        preview_next = library.get("max_actions_per_run", 10)
    return preview_next


def _death_row_preview(library):
    deleterr = object.__new__(Deleterr)
    deleterr.config = MagicMock(settings={"dry_run": True, "libraries": []})
    deleterr.media_server = MagicMock()
    deleterr.media_cleaner = MagicMock()
    deleterr.state_manager = MagicMock()
    deleterr.notifications = MagicMock()
    deleterr._get_death_row_items = MagicMock(return_value=[])
    deleterr._get_deletion_candidates = MagicMock(return_value=_movies())
    deleterr.media_server.find_item.side_effect = (
        lambda lib, tmdb_id=None, **kw: MagicMock(ratingKey=tmdb_id)
    )
    return deleterr._process_death_row(library, MagicMock(), "movie")[2]


@pytest.mark.parametrize("max_actions", LIMIT_VALUES)
@pytest.mark.parametrize("preview_next", LIMIT_VALUES)
@pytest.mark.parametrize("batch_size", LIMIT_VALUES)
def test_leaving_soon_preview_matches_main_slice(batch_size, preview_next, max_actions):
    leaving_soon = {"collection": {"name": "Leaving Soon"}}
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": leaving_soon}
    for key, value in (("preview_next", preview_next), ("max_actions_per_run", max_actions)):
        if value != "absent":
            library[key] = value
    if batch_size != "absent":
        leaving_soon["batch_size"] = batch_size

    expected = _movies()[:_main_preview_limit(library)]

    assert _death_row_preview(library) == expected


def test_leaving_soon_with_blank_max_actions_previews_everything():
    """leaving_soon with no batch_size or preview_next and a blank max_actions_per_run."""
    library = {"name": "Movies", "radarr": "Radarr", "max_actions_per_run": None,
               "leaving_soon": {"collection": {"name": "Leaving Soon"}}}

    assert len(_death_row_preview(library)) == 6


def _process_movies(library, max_actions, preview_next):
    config = MagicMock(settings={"plex": {"url": "http://p", "token": "t"}, "dry_run": True})
    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)
    cleaner.process_library_rules = lambda *a, **k: iter(_movies())
    radarr = MagicMock()
    radarr.get_movies.return_value = _movies()
    _, deleted, preview = cleaner.process_movies(library, radarr, MagicMock(), {}, {}, max_actions, preview_next)
    return [m["title"] for m in deleted], [m["title"] for m in preview]


M = ["M1", "M2", "M3", "M4", "M5", "M6"]


@pytest.mark.parametrize(
    "max_actions, preview_next, deleted, preview",
    [
        (None, 0, M, []),
        (None, 5, M, []),
        (0, 5, M, []),
        (-1, 0, [], []),
        (-1, 2, [], ["M1", "M2"]),
        (-1, -1, [], []),
        (1, 0, ["M1"], []),
        (1, 2, ["M1"], ["M2", "M3"]),
        (1, -1, ["M1"], []),
        (2, 20, ["M1", "M2"], ["M3", "M4", "M5", "M6"]),
        (5, 2, M[:5], ["M6"]),
        (20, 5, M, []),
    ],
)
def test_process_movies_limits_match_main(max_actions, preview_next, deleted, preview):
    library = {"name": "Movies", "radarr": "Radarr"}

    assert _process_movies(library, max_actions, preview_next) == (deleted, preview)
    assert _process_movies(dict(library, keep_collections_together=False), max_actions, preview_next) == (
        deleted, preview,
    )


def test_process_movies_with_none_preview_matches_main():
    library = {"name": "Movies", "radarr": "Radarr"}

    assert _process_movies(library, None, None) == (M, [])
    with pytest.raises(TypeError):
        _process_movies(library, -1, None)
    with pytest.raises(PartialDeletionError):
        _process_movies(library, 2, None)


# --- mixed leaving_soon.duration expiry, option off, same as main --------------

OLD_TAG = (datetime.now() - timedelta(days=30)).isoformat()
NEW_TAG = datetime.now().isoformat()


def _mixed_expiry(states, dry_run, duration, extra):
    deleterr = object.__new__(Deleterr)
    deleterr.config = MagicMock(settings={"dry_run": dry_run, "libraries": []})
    deleterr.media_server = MagicMock()
    deleterr.media_cleaner = MagicMock()
    deleterr.state_manager = MagicMock()
    deleterr.notifications = MagicMock()
    tagged = [i for i, s in enumerate(states, 1) if s != "untagged"]
    dates = {str(i): (OLD_TAG if s == "old" else NEW_TAG)
             for i, s in enumerate(states, 1) if s in ("old", "recent")}
    deleterr._get_death_row_items = MagicMock(
        return_value=[MagicMock(ratingKey=i, title=f"M{i}") for i in tagged]
    )
    deleterr._get_deletion_candidates = MagicMock(return_value=_movies(4))
    deleterr.state_manager.get_tagged_dates.return_value = dates
    deleterr.media_server.find_item.side_effect = lambda lib, tmdb_id=None, **kw: MagicMock(ratingKey=tmdb_id)
    leaving_soon = {"collection": {"name": "Leaving Soon"}, "batch_size": 3}
    if duration:
        leaving_soon["duration"] = duration
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": leaving_soon, **extra}
    result = deleterr._process_death_row(library, MagicMock(), "movie")
    preview = result[2]
    preview_titles = None if preview is None else [m["title"] for m in preview]
    return [m["title"] for m in result[1]], preview_titles, [p.ratingKey for p in result[3]]


@pytest.mark.parametrize("extra", [{}, {"keep_collections_together": False}], ids=["absent", "false"])
@pytest.mark.parametrize(
    "states, dry_run, duration, deleted, preview",
    [
        ("old/old/recent/untagged", True, "7d", ["M1", "M2"], ["M3"]),
        ("old/old/recent/untagged", False, "7d", ["M1", "M2"], ["M3"]),
        # All tagged items are still waiting: early-return skips the candidate scan
        # (preview is None so the collection/state update is left alone).
        ("recent/untagged/untagged/untagged", True, "7d", [], None),
        ("old/untagged/old/old", True, None, ["M1", "M3", "M4"], ["M2"]),
        ("old/recent/nodate/untagged", True, "7d", ["M1"], ["M2", "M3"]),
        ("old/old/old/old", True, "7d", ["M1", "M2", "M3", "M4"], []),
    ],
)
def test_mixed_expiry_matches_main(states, dry_run, duration, deleted, preview, extra):
    result = _mixed_expiry(states.split("/"), dry_run, duration, extra)

    assert (sorted(result[0]), result[1]) == (deleted, preview)
    assert result[2] == []
