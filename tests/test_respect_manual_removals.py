# encoding: utf-8
"""Manual Leaving Soon removals, including respect_manual_removals."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.state import StateManager


@pytest.fixture
def deleterr_instance(tmp_path):
    """Deleterr with a real state file and mocked Plex, Radarr, and cleaner."""
    state_file = str(tmp_path / ".deleterr_state.json")
    with patch("app.deleterr.MediaCleaner", return_value=MagicMock()), \
         patch("app.deleterr.PlexMediaServer", return_value=MagicMock()), \
         patch("app.deleterr.NotificationManager", return_value=MagicMock()):
        from app.deleterr import Deleterr

        instance = Deleterr.__new__(Deleterr)
        instance.config = MagicMock()
        instance.config.settings = {
            "dry_run": False,
            "plex": {"url": "http://localhost:32400", "token": "test"},
            "radarr": [],
            "sonarr": [],
            "libraries": [],
        }
        instance.media_server = MagicMock()
        instance.media_cleaner = MagicMock()
        instance.notifications = MagicMock()
        instance.state_manager = StateManager(state_file=state_file)
        instance.run_result = MagicMock()
        instance.radarr = {}
        instance.sonarr = {}
        instance.libraries_processed = 0
        instance.libraries_failed = 0
        instance.items_tagged = 0
        return instance


def _plex_item(rating_key, title):
    item = MagicMock()
    item.ratingKey = rating_key
    item.title = title
    return item


def _movie(movie_id, title, tmdb_id):
    return {
        "id": movie_id,
        "title": title,
        "tmdbId": tmdb_id,
        "sizeOnDisk": 1000,
    }


def _library(respect=None, duration=None, labels=False):
    leaving_soon = {"collection": {"name": "Leaving Soon"}}
    if duration:
        leaving_soon["duration"] = duration
    if labels:
        leaving_soon["labels"] = {"name": "leaving-soon"}
    if respect is not None:
        leaving_soon["respect_manual_removals"] = respect
    library = {
        "name": "Movies",
        "radarr": "Radarr",
        "leaving_soon": leaving_soon,
        "preview_next": 10,
    }
    return library


def _wire_movies(instance, collection_items, movies, plex_by_tmdb, labeled_items=None):
    collection = MagicMock()
    collection.items.return_value = collection_items
    instance.media_server.get_library.return_value = MagicMock()
    instance.media_server.get_collection.return_value = collection
    if labeled_items is not None:
        instance.media_server.get_items_with_label.return_value = labeled_items
    instance._get_deletion_candidates = MagicMock(return_value=list(movies))

    def find_item(lib, tmdb_id=None, imdb_id=None, title=None, year=None):
        return plex_by_tmdb.get(tmdb_id)

    instance.media_server.find_item.side_effect = find_item
    instance.media_server.get_guids.side_effect = lambda item: {
        "tmdb_id": next(
            tmdb_id for tmdb_id, plex in plex_by_tmdb.items() if plex.ratingKey == item.ratingKey
        ),
        "tvdb_id": None,
        "imdb_id": None,
    }


def _run(instance, library, movies):
    radarr = MagicMock()
    radarr.get_movies.return_value = movies
    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        return instance._process_death_row(library, radarr, "movie")


class TestRespectManualRemovals:
    def test_omitted_option_still_retags_a_removed_title(self, deleterr_instance):
        """Existing configs keep tagging a title again after it leaves Leaving Soon."""
        kept = _plex_item(1001, "Movie A")
        removed = _plex_item(1002, "Movie B")
        movie_a = _movie(101, "Movie A", 550)
        movie_b = _movie(102, "Movie B", 551)
        library = _library()
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies",
            {
                "1001": (datetime.now() - timedelta(days=2)).isoformat(),
                "1002": (datetime.now() - timedelta(days=2)).isoformat(),
            },
        )
        _wire_movies(
            deleterr_instance,
            [kept],
            [movie_a, movie_b],
            {550: kept, 551: removed},
        )

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_a, movie_b])

        assert [item["title"] for item in deleted] == ["Movie A"]
        assert [item["title"] for item in preview] == ["Movie B"]
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == set()

    def test_enabled_option_skips_and_does_not_retag(self, deleterr_instance, caplog):
        """A removed title is skipped and is not put back on the next batch."""
        kept = _plex_item(1001, "Movie A")
        removed = _plex_item(1002, "Movie B")
        movie_a = _movie(101, "Movie A", 550)
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies",
            {
                "1001": (datetime.now() - timedelta(days=2)).isoformat(),
                "1002": (datetime.now() - timedelta(days=2)).isoformat(),
            },
        )
        _wire_movies(
            deleterr_instance,
            [kept],
            [movie_a, movie_b],
            {550: kept, 551: removed},
        )

        with caplog.at_level("INFO"):
            _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_a, movie_b])

        assert [item["title"] for item in deleted] == ["Movie A"]
        assert preview == []
        assert "Skipped Movie B - manually removed from leaving_soon" in caplog.text
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == {"1002"}

    def test_remembered_removal_survives_timer_cleanup(self, deleterr_instance):
        """After the timer is cleaned up, a later run still skips the title."""
        removed = _plex_item(1002, "Movie B")
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"1002": (datetime.now() - timedelta(days=2)).isoformat()}
        )
        _wire_movies(deleterr_instance, [], [movie_b], {551: removed})

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])
        assert deleted == []
        assert preview == []

        deleterr_instance.state_manager.cleanup_library("Movies", set())
        assert deleterr_instance.state_manager.get_tagged_dates("Movies") == {}

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])
        assert deleted == []
        assert preview == []
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == {"1002"}

    def test_label_removal_is_respected_when_only_labels_are_configured(self, deleterr_instance):
        kept = _plex_item(1001, "Show A")
        removed = _plex_item(1002, "Show B")
        show_a = {"id": 201, "title": "Show A", "tvdbId": 10, "statistics": {"sizeOnDisk": 1000}}
        show_b = {"id": 202, "title": "Show B", "tvdbId": 11, "statistics": {"sizeOnDisk": 1000}}
        library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "leaving_soon": {
                "labels": {"name": "leaving-soon"},
                "respect_manual_removals": True,
            },
            "preview_next": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_tagged_dates(
            "TV Shows",
            {
                "1001": (datetime.now() - timedelta(days=2)).isoformat(),
                "1002": (datetime.now() - timedelta(days=2)).isoformat(),
            },
        )
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance.media_server.get_items_with_label.return_value = [kept]
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[show_a, show_b])
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, tvdb_id=None, imdb_id=None, title=None, year=None: kept if tvdb_id == 10 else removed
        )
        sonarr = MagicMock()
        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _space, deleted, preview, *_ = deleterr_instance._process_death_row(
                library, sonarr, "show", [show_a, show_b]
            )

        assert [item["title"] for item in deleted] == ["Show A"]
        assert preview == []
        assert deleterr_instance.state_manager.get_manual_removals("TV Shows") == {"1002"}

    def test_removing_only_the_collection_is_not_a_removal_when_the_label_remains(
        self, deleterr_instance
    ):
        labeled = _plex_item(1002, "Movie B")
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True, labels=True)
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"1002": (datetime.now() - timedelta(days=8)).isoformat()}
        )
        _wire_movies(
            deleterr_instance,
            [],
            [movie_b],
            {551: labeled},
            labeled_items=[labeled],
        )

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])

        assert [item["title"] for item in deleted] == ["Movie B"]
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == set()

    def test_duration_wait_records_a_removal_before_timers_are_cleaned(self, deleterr_instance):
        """A title pulled during a waiting batch is remembered even though cleanup is skipped."""
        waiting = _plex_item(1001, "Waiting Movie")
        removed = _plex_item(1002, "Removed Movie")
        waiting_movie = _movie(101, "Waiting Movie", 550)
        removed_movie = _movie(102, "Removed Movie", 551)
        library = _library(respect=True, duration="7d")
        deleterr_instance.config.settings["libraries"] = [library]
        tagged_at = (datetime.now() - timedelta(days=2)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"1001": tagged_at, "1002": tagged_at}
        )
        plex_library = MagicMock()
        plex_library.fetchItem.side_effect = lambda key: removed if key == 1002 else waiting
        deleterr_instance.media_server.get_library.return_value = plex_library
        collection = MagicMock()
        collection.items.return_value = [waiting]
        deleterr_instance.media_server.get_collection.return_value = collection
        deleterr_instance._get_deletion_candidates = MagicMock(
            return_value=[waiting_movie, removed_movie]
        )

        _space, deleted, preview, *_ = _run(
            deleterr_instance, library, [waiting_movie, removed_movie]
        )

        assert deleted == []
        assert preview is None
        deleterr_instance._get_deletion_candidates.assert_not_called()
        assert "1002" in deleterr_instance.state_manager.get_tagged_dates("Movies")
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == {"1002"}

    def test_title_that_no_longer_matches_is_not_kept_as_a_manual_removal(self, deleterr_instance):
        """A watched title leaves the removal list so it can be tagged if it matches later."""
        removed = _plex_item(1002, "Movie B")
        library = _library(respect=True)
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"1002": (datetime.now() - timedelta(days=2)).isoformat()}
        )
        _wire_movies(deleterr_instance, [], [], {551: removed})

        _run(deleterr_instance, library, [])

        assert deleterr_instance.state_manager.get_manual_removals("Movies") == set()

    def test_putting_the_title_back_on_death_row_clears_the_keep(self, deleterr_instance):
        restored = _plex_item(1002, "Movie B")
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_manual_removals("Movies", {"1002"})
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"1002": (datetime.now() - timedelta(days=2)).isoformat()}
        )
        _wire_movies(deleterr_instance, [restored], [movie_b], {551: restored})

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])

        assert [item["title"] for item in deleted] == ["Movie B"]
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == set()

    def test_library_name_removal_survives_a_second_rule(self, deleterr_instance):
        """A keep stored under the library name is still honored after a sibling rule is added."""
        removed = _plex_item(1002, "Movie B")
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        sibling = {
            "name": "Movies",
            "radarr": "Radarr4K",
            "leaving_soon": {"collection": {"name": "Leaving Soon 4K"}},
            "preview_next": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library, sibling]
        deleterr_instance.state_manager.set_manual_removals("Movies", {"1002"})
        _wire_movies(deleterr_instance, [], [movie_b], {551: removed})

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])

        assert deleted == []
        assert preview == []
        state_key = "Movies::radarr=Radarr"
        assert deleterr_instance.state_manager.get_manual_removals(state_key) == {"1002"}
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == set()

    def test_kept_collection_member_blocks_the_rest_of_the_group(self, deleterr_instance):
        """keep_collections_together must not delete the other movies of a kept collection."""
        kept = _plex_item(1001, "Movie A")
        removed = _plex_item(1002, "Movie B")
        movie_a = _movie(101, "Movie A", 550)
        movie_b = _movie(102, "Movie B", 551)
        movie_a["_collection_group"] = "Pair"
        movie_b["_collection_group"] = "Pair"
        library = _library(respect=True)
        library["keep_collections_together"] = True
        deleterr_instance.config.settings["libraries"] = [library]
        tagged_at = (datetime.now() - timedelta(days=2)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"1001": tagged_at, "1002": tagged_at}
        )
        _wire_movies(
            deleterr_instance,
            [kept],
            [movie_a, movie_b],
            {550: kept, 551: removed},
        )

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_a, movie_b])

        assert deleted == []
        assert [item["title"] for item in preview] == []
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == {"1002"}

    def test_failed_plex_lookup_does_not_clear_a_keep(self, deleterr_instance):
        """A search miss must not forget a removal or tag the title again."""
        removed = _plex_item(1002, "Movie B")
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_manual_removals("Movies", {"1002"})
        _wire_movies(deleterr_instance, [], [movie_b], {551: removed})
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, tmdb_id=None, imdb_id=None, title=None, year=None: None
        )

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])

        assert deleted == []
        assert preview == []
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == {"1002"}

    def test_legacy_timer_is_adopted_when_a_removal_is_recorded(self, deleterr_instance):
        """A multi-rule removal must not leave the old library-name timer behind."""
        removed = _plex_item(1002, "Movie B")
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        sibling = {
            "name": "Movies",
            "radarr": "Radarr4K",
            "leaving_soon": {"collection": {"name": "Leaving Soon 4K"}},
            "preview_next": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library, sibling]
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"1002": (datetime.now() - timedelta(days=2)).isoformat()}
        )
        _wire_movies(deleterr_instance, [], [movie_b], {551: removed})

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])
        assert deleted == []
        assert preview == []
        assert "1002" not in deleterr_instance.state_manager.get_tagged_dates("Movies")
        state_key = "Movies::radarr=Radarr"
        assert deleterr_instance.state_manager.get_manual_removals(state_key) == {"1002"}

        deleterr_instance.state_manager.cleanup_library(state_key, set())
        _wire_movies(deleterr_instance, [], [], {551: removed})
        _run(deleterr_instance, library, [])
        assert deleterr_instance.state_manager.get_manual_removals(state_key) == set()

        _wire_movies(deleterr_instance, [], [movie_b], {551: removed})
        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])
        assert deleted == []
        assert [item["title"] for item in preview] == ["Movie B"]

    def test_unresolved_kept_movie_holds_the_rest_of_the_collection(self, deleterr_instance):
        """A failed lookup of the kept movie must not let the other member be deleted."""
        kept = _plex_item(1001, "Movie A")
        movie_a = _movie(101, "Movie A", 550)
        movie_b = _movie(102, "Movie B", 551)
        movie_a["_collection_group"] = "Pair"
        movie_b["_collection_group"] = "Pair"
        library = _library(respect=True)
        library["keep_collections_together"] = True
        deleterr_instance.config.settings["libraries"] = [library]
        tagged_at = (datetime.now() - timedelta(days=2)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates("Movies", {"1001": tagged_at})
        deleterr_instance.state_manager.set_manual_removals("Movies", {"1002"})
        _wire_movies(deleterr_instance, [kept], [movie_a, movie_b], {550: kept})
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, tmdb_id=None, imdb_id=None, title=None, year=None: kept if tmdb_id == 550 else None
        )

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_a, movie_b])

        assert deleted == []
        assert preview == []
        assert deleterr_instance.state_manager.get_manual_removals("Movies") == {"1002"}

    def test_disabled_sibling_removal_does_not_block_this_rule(self, deleterr_instance):
        """A sibling that turned the option off must not keep blocking other rules."""
        movie = _plex_item(1002, "Movie B")
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        sibling = {
            "name": "Movies",
            "radarr": "Radarr4K",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon 4K"},
                "respect_manual_removals": False,
            },
            "preview_next": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library, sibling]
        deleterr_instance.state_manager.set_manual_removals("Movies::radarr=Radarr4K", {"1002"})
        _wire_movies(deleterr_instance, [], [movie_b], {551: movie})

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])

        assert deleted == []
        assert [item["title"] for item in preview] == ["Movie B"]

    def test_sibling_keep_under_a_previous_key_is_honored(self, deleterr_instance):
        """A sibling keep left under the old fingerprint still blocks re-tagging."""
        movie = _plex_item(1002, "Movie B")
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        sibling = {
            "id": "movies-4k",
            "name": "Movies",
            "radarr": "Radarr4K",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon 4K"},
                "respect_manual_removals": True,
            },
            "preview_next": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library, sibling]
        deleterr_instance.state_manager.set_manual_removals("Movies::radarr=Radarr4K", {"1002"})
        _wire_movies(deleterr_instance, [], [movie_b], {551: movie})

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])

        assert deleted == []
        assert preview == []
        assert deleterr_instance.state_manager.get_manual_removals("movies-4k") == {"1002"}

    def test_sibling_kept_movie_is_not_retagged_with_its_collection(self, deleterr_instance):
        """A sibling keep must hold the rest of the collection and stay untagged."""
        tagged = _plex_item(1001, "Movie A")
        kept = _plex_item(1002, "Movie B")
        movie_a = _movie(101, "Movie A", 550)
        movie_b = _movie(102, "Movie B", 551)
        movie_a["_collection_group"] = "Pair"
        movie_b["_collection_group"] = "Pair"
        library = _library(respect=True)
        library["keep_collections_together"] = True
        sibling = {
            "name": "Movies",
            "radarr": "Radarr4K",
            "keep_collections_together": True,
            "leaving_soon": {
                "collection": {"name": "Leaving Soon 4K"},
                "respect_manual_removals": True,
            },
            "preview_next": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library, sibling]
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies::radarr=Radarr",
            {"1001": (datetime.now() - timedelta(days=2)).isoformat()},
        )
        deleterr_instance.state_manager.set_manual_removals("Movies::radarr=Radarr4K", {"1002"})
        _wire_movies(
            deleterr_instance,
            [tagged],
            [movie_a, movie_b],
            {550: tagged, 551: kept},
        )

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_a, movie_b])

        assert deleted == []
        assert [item["title"] for item in preview] == []

    def test_incomplete_collection_scan_does_not_clear_keeps(self, deleterr_instance):
        """An empty candidate list from a failed collection scan must not expire keeps."""
        from app.media_cleaner import COLLECTIONS_UNAVAILABLE

        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        library["keep_collections_together"] = True
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_manual_removals("Movies", {"1002"})
        _wire_movies(deleterr_instance, [], [], {})
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[])
        deleterr_instance.media_cleaner._collection_membership = COLLECTIONS_UNAVAILABLE

        _run(deleterr_instance, library, [movie_b])

        assert deleterr_instance.state_manager.get_manual_removals("Movies") == {"1002"}

    def test_failed_collection_watch_scan_does_not_clear_keeps(self, deleterr_instance):
        """A failed collection scan for watched-collection protection must not expire keeps."""
        from app.media_cleaner import COLLECTIONS_UNAVAILABLE

        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        library["apply_last_watch_threshold_to_collections"] = True
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_manual_removals("Movies", {"1002"})
        _wire_movies(deleterr_instance, [], [], {})
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[])
        deleterr_instance.media_cleaner._collection_membership = COLLECTIONS_UNAVAILABLE

        _run(deleterr_instance, library, [movie_b])

        assert deleterr_instance.state_manager.get_manual_removals("Movies") == {"1002"}

    def test_metadata_reload_failure_does_not_clear_keeps(self, deleterr_instance):
        """A title skipped because Plex metadata could not be reloaded keeps its removal."""
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.state_manager.set_manual_removals("Movies", {"1002"})
        _wire_movies(deleterr_instance, [], [], {})
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[])
        deleterr_instance.media_cleaner._metadata_reload_failed = True

        _run(deleterr_instance, library, [movie_b])

        assert deleterr_instance.state_manager.get_manual_removals("Movies") == {"1002"}

    def test_unresolved_sibling_keep_is_not_retagged(self, deleterr_instance):
        """A sibling keep whose Plex lookup failed must not stay in the preview."""
        movie_b = _movie(102, "Movie B", 551)
        library = _library(respect=True)
        sibling = {
            "name": "Movies",
            "radarr": "Radarr4K",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon 4K"},
                "respect_manual_removals": True,
            },
            "preview_next": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library, sibling]
        deleterr_instance.state_manager.set_manual_removals("Movies::radarr=Radarr4K", {"1002"})
        _wire_movies(deleterr_instance, [], [movie_b], {})
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, tmdb_id=None, imdb_id=None, title=None, year=None: None
        )

        _space, deleted, preview, *_ = _run(deleterr_instance, library, [movie_b])

        assert deleted == []
        assert preview == []
        assert deleterr_instance.state_manager.get_manual_removals("Movies::radarr=Radarr4K") == {"1002"}


class TestManualRemovalState:
    def test_old_state_file_without_removals_loads(self, tmp_path):
        state_file = tmp_path / ".deleterr_state.json"
        state_file.write_text(
            '{"version": 2, "leaving_soon": {"Movies": {"1001": "2026-03-01T00:00:00"}}}',
            encoding="utf-8",
        )
        manager = StateManager(state_file=str(state_file))

        assert manager.get_tagged_dates("Movies") == {"1001": "2026-03-01T00:00:00"}
        assert manager.get_manual_removals("Movies") == set()

    def test_cleanup_library_does_not_drop_manual_removals(self, tmp_path):
        manager = StateManager(state_file=str(tmp_path / ".deleterr_state.json"))
        manager.set_tagged_dates("Movies", {"1002": "2026-03-01T00:00:00"})
        manager.set_manual_removals("Movies", {"1002"})

        manager.cleanup_library("Movies", set())

        assert manager.get_tagged_dates("Movies") == {}
        assert manager.get_manual_removals("Movies") == {"1002"}

    def test_adopt_manual_removals_moves_keys_in_one_save(self, tmp_path):
        manager = StateManager(state_file=str(tmp_path / ".deleterr_state.json"))
        manager.set_manual_removals("Movies", {"1002"})

        remembered = manager.adopt_manual_removals(
            "Movies::radarr=Radarr", previous_keys=["Movies"]
        )

        assert remembered == {"1002"}
        assert manager.get_manual_removals("Movies") == set()
        assert manager.get_manual_removals("Movies::radarr=Radarr") == {"1002"}
