# encoding: utf-8
"""A dry run must never write the leaving_soon state file (#291)."""

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.state import StateManager


@pytest.fixture
def state_file(tmp_path):
    path = tmp_path / ".deleterr_state.json"
    state = {
        "version": 1,
        "leaving_soon": {
            # Tagged long ago, so its duration has elapsed and it would be deleted
            "Movies": {"100": (datetime.now() - timedelta(days=30)).isoformat()},
            # Belongs to another library, must survive any cleanup untouched
            "Shows": {"900": "2026-01-01T00:00:00"},
        },
    }
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return path


@pytest.fixture
def deleterr_instance(state_file):
    from app.deleterr import Deleterr

    d = Deleterr.__new__(Deleterr)
    d.config = MagicMock()
    d.config.settings = {"dry_run": True}
    d.media_server = MagicMock()
    d.media_cleaner = MagicMock()
    d.notifications = MagicMock()
    d.notifications.is_leaving_soon_enabled.return_value = True
    d.state_manager = StateManager(state_file=str(state_file))
    d.run_result = MagicMock()
    return d


def _plex_item(rating_key, title):
    item = MagicMock()
    item.ratingKey = rating_key
    item.title = title
    item.year = 2024
    return item


def test_dry_run_leaves_state_file_byte_identical(deleterr_instance, state_file, assert_no_deletions):
    before = state_file.read_bytes()

    elapsed = _plex_item(100, "Elapsed Movie")
    # On death row in Plex but missing from state (e.g. tagged by an older version)
    untracked = _plex_item(200, "Untracked Movie")
    fresh = _plex_item(300, "Fresh Movie")

    candidates = {
        "tt100": {"id": 1, "title": "Elapsed Movie", "tmdbId": "tt100", "year": 2024, "sizeOnDisk": 1000},
        "tt200": {"id": 2, "title": "Untracked Movie", "tmdbId": "tt200", "year": 2024, "sizeOnDisk": 1000},
        "tt300": {"id": 3, "title": "Fresh Movie", "tmdbId": "tt300", "year": 2024, "sizeOnDisk": 1000},
    }
    plex_by_tmdb = {"tt100": elapsed, "tt200": untracked, "tt300": fresh}

    d = deleterr_instance
    d.media_server.get_library.return_value = MagicMock()
    d.media_server.find_item.side_effect = lambda lib, **kw: plex_by_tmdb.get(kw.get("tmdb_id"))
    d._get_death_row_items = MagicMock(return_value=[elapsed, untracked])
    d._get_deletion_candidates = MagicMock(return_value=list(candidates.values()))
    d._get_universe_ids = MagicMock(return_value={"tmdb": set(), "tvdb": set(), "imdb": set(), "scanned": 0})
    d._is_universe_member = MagicMock(return_value=True)
    d.media_cleaner.process_leaving_soon.return_value = [untracked, fresh]

    library = {
        "name": "Movies",
        "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
    }

    media_instance = MagicMock()
    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        _, deleted, preview, _, prior, foreign = d._process_death_row(library, media_instance, "movie")
    d._process_library_leaving_soon(
        library, preview or [], "movie", death_row_plex_items=prior, foreign_plex_items=foreign
    )

    # The elapsed item is reported as a would-be deletion, nothing is actually deleted
    assert [m["title"] for m in deleted] == ["Elapsed Movie"]
    assert_no_deletions(media_instance.del_movie, d.media_cleaner.delete_series)
    assert state_file.read_bytes() == before


def test_dry_run_simulates_legacy_v1_adoption_without_writing(tmp_path, assert_no_deletions):
    """First dry run after upgrade must preview deletions using adopted v1 timers."""
    from app.deleterr import Deleterr

    state_path = tmp_path / ".deleterr_state.json"
    tagged_at = (datetime.now() - timedelta(days=30)).isoformat()
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "leaving_soon": {
                    # v1 key = library name; rule now uses an explicit id
                    "Movies": {"100": tagged_at},
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    before = state_path.read_bytes()

    d = Deleterr.__new__(Deleterr)
    d.config = MagicMock()
    d.config.settings = {
        "dry_run": True,
        "libraries": [
            {
                "id": "movies-hd",
                "name": "Movies",
                "radarr": "Radarr",
                "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            }
        ],
    }
    d.media_server = MagicMock()
    d.media_cleaner = MagicMock()
    d.notifications = MagicMock()
    d.state_manager = StateManager(state_file=str(state_path))
    d.run_result = MagicMock()

    elapsed = _plex_item(100, "Elapsed Movie")
    media = {
        "id": 1,
        "title": "Elapsed Movie",
        "tmdbId": "tt100",
        "year": 2024,
        "sizeOnDisk": 1000,
    }
    d.media_server.get_library.return_value = MagicMock()
    d.media_server.find_item.return_value = elapsed
    d.media_server.get_guids.return_value = {
        "tmdb_id": "tt100",
        "tvdb_id": None,
        "imdb_id": None,
    }
    d._get_death_row_items = MagicMock(return_value=[elapsed])
    d._get_deletion_candidates = MagicMock(return_value=[media])
    media_instance = MagicMock()
    media_instance.get_movies.return_value = [media]

    library = d.config.settings["libraries"][0]
    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        _, deleted, _preview, _saved, _prior, _foreign = d._process_death_row(
            library, media_instance, "movie"
        )

    assert [m["title"] for m in deleted] == ["Elapsed Movie"]
    assert_no_deletions(media_instance.del_movie, d.media_cleaner.delete_series)
    assert state_path.read_bytes() == before
    # Overlay reflects the simulated adoption; disk is unchanged.
    disk = json.loads(state_path.read_text(encoding="utf-8"))
    assert disk["leaving_soon"]["Movies"] == {"100": tagged_at}
    assert "movies-hd" not in disk["leaving_soon"]


def test_dry_run_sibling_rules_share_legacy_adoption(tmp_path, assert_no_deletions):
    """A dry run must not let a later sibling re-adopt a timer the first rule claimed."""
    from app.deleterr import Deleterr

    state_path = tmp_path / ".deleterr_state.json"
    tagged_at = (datetime.now() - timedelta(days=4)).isoformat()
    state_path.write_text(
        json.dumps(
            {"version": 1, "leaving_soon": {"Movies": {"100": tagged_at}}},
            indent=2,
        ),
        encoding="utf-8",
    )
    before = state_path.read_bytes()

    rule_7d = {
        "id": "movies-7d",
        "name": "Movies",
        "radarr": "Radarr",
        "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        "max_actions_per_run": 10,
    }
    rule_3d = {
        "id": "movies-3d",
        "name": "Movies",
        "radarr": "Radarr",
        "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "3d"},
        "max_actions_per_run": 10,
    }

    d = Deleterr.__new__(Deleterr)
    d.config = MagicMock()
    d.config.settings = {
        "dry_run": True,
        "libraries": [rule_7d, rule_3d],
    }
    d.media_server = MagicMock()
    d.media_cleaner = MagicMock()
    d.notifications = MagicMock()
    d.state_manager = StateManager(state_file=str(state_path))
    d.run_result = MagicMock()

    plex_100 = _plex_item(100, "Shared Movie")
    media = {
        "id": 1,
        "title": "Shared Movie",
        "tmdbId": 100,
        "year": 2024,
        "sizeOnDisk": 1000,
    }
    d.media_server.get_library.return_value = MagicMock()
    d.media_server.find_item.return_value = plex_100
    d.media_server.get_guids.return_value = {
        "tmdb_id": 100,
        "tvdb_id": None,
        "imdb_id": None,
    }
    d._get_death_row_items = MagicMock(return_value=[plex_100])
    d._get_deletion_candidates = MagicMock(return_value=[media])
    media_instance = MagicMock()
    media_instance.get_movies.return_value = [media]

    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        _, deleted_7d, _p, _s, _pr, _f = d._process_death_row(
            rule_7d, media_instance, "movie"
        )
        _, deleted_3d, _p, _s, _pr, foreign_3d = d._process_death_row(
            rule_3d, media_instance, "movie"
        )

    # 4 days elapsed: 7d rule still waiting; 3d must not steal and predict deletion.
    assert deleted_7d == []
    assert deleted_3d == []
    assert any(item.ratingKey == 100 for item in foreign_3d)
    assert_no_deletions(media_instance.del_movie, d.media_cleaner.delete_series)
    assert state_path.read_bytes() == before
