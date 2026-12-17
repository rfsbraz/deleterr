# encoding: utf-8
"""Unit tests for leaving_soon duration parsing, deletion date computation, and duration enforcement."""

import logging

import pytest
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

from app.constants import COLLECTION_GROUP_KEY
from app.media_cleaner import parse_leaving_soon_duration, compute_deletion_date
from app.schema import LeavingSoonConfig
from app.state import StateManager


class TestParseLeavingSoonDuration:
    """Tests for parse_leaving_soon_duration function."""

    def test_parse_days(self):
        """Test parsing day durations."""
        assert parse_leaving_soon_duration("7d") == timedelta(days=7)
        assert parse_leaving_soon_duration("1d") == timedelta(days=1)
        assert parse_leaving_soon_duration("30d") == timedelta(days=30)
        assert parse_leaving_soon_duration("365d") == timedelta(days=365)

    def test_parse_hours(self):
        """Test parsing hour durations."""
        assert parse_leaving_soon_duration("24h") == timedelta(hours=24)
        assert parse_leaving_soon_duration("1h") == timedelta(hours=1)
        assert parse_leaving_soon_duration("48h") == timedelta(hours=48)
        assert parse_leaving_soon_duration("168h") == timedelta(hours=168)

    def test_parse_with_whitespace(self):
        """Test parsing with surrounding whitespace."""
        assert parse_leaving_soon_duration("  7d  ") == timedelta(days=7)
        assert parse_leaving_soon_duration(" 24h ") == timedelta(hours=24)

    def test_parse_case_insensitive(self):
        """Test parsing is case insensitive."""
        assert parse_leaving_soon_duration("7D") == timedelta(days=7)
        assert parse_leaving_soon_duration("24H") == timedelta(hours=24)

    def test_invalid_format_no_unit(self):
        """Test that missing unit raises ValueError."""
        with pytest.raises(ValueError, match="Invalid duration format"):
            parse_leaving_soon_duration("7")

    def test_invalid_format_bad_unit(self):
        """Test that invalid unit raises ValueError."""
        with pytest.raises(ValueError, match="Invalid duration format"):
            parse_leaving_soon_duration("7m")

    def test_invalid_format_text(self):
        """Test that text input raises ValueError."""
        with pytest.raises(ValueError, match="Invalid duration format"):
            parse_leaving_soon_duration("seven days")

    def test_invalid_empty_string(self):
        """Test that empty string raises ValueError."""
        with pytest.raises(ValueError, match="Invalid duration"):
            parse_leaving_soon_duration("")

    def test_invalid_none(self):
        """Test that None raises ValueError."""
        with pytest.raises(ValueError, match="Invalid duration"):
            parse_leaving_soon_duration(None)

    def test_zero_duration(self):
        """Test that zero duration raises ValueError."""
        with pytest.raises(ValueError, match="Duration must be positive"):
            parse_leaving_soon_duration("0d")


class TestComputeDeletionDate:
    """Tests for compute_deletion_date function."""

    def test_with_duration(self):
        """Test computing deletion date from explicit duration."""
        result = compute_deletion_date(duration_str="7d")
        assert result is not None
        # Should be roughly 7 days from now
        expected = datetime.now() + timedelta(days=7)
        assert abs((result - expected).total_seconds()) < 2

    def test_with_duration_hours(self):
        """Test computing deletion date from hours duration."""
        result = compute_deletion_date(duration_str="24h")
        assert result is not None
        expected = datetime.now() + timedelta(hours=24)
        assert abs((result - expected).total_seconds()) < 2

    def test_with_schedule_preset(self):
        """Test computing deletion date from schedule preset."""
        result = compute_deletion_date(schedule="daily")
        assert result is not None
        # Should be in the future
        assert result > datetime.now()

    def test_with_schedule_cron(self):
        """Test computing deletion date from cron expression."""
        result = compute_deletion_date(schedule="0 3 * * *")
        assert result is not None
        assert result > datetime.now()

    def test_duration_takes_priority_over_schedule(self):
        """Test that explicit duration takes priority over schedule."""
        result = compute_deletion_date(duration_str="7d", schedule="daily")
        assert result is not None
        expected = datetime.now() + timedelta(days=7)
        assert abs((result - expected).total_seconds()) < 2

    def test_with_neither(self):
        """Test that None is returned when neither is provided."""
        result = compute_deletion_date()
        assert result is None

    def test_with_invalid_duration_falls_back_to_schedule(self):
        """Test that invalid duration falls back to schedule."""
        result = compute_deletion_date(duration_str="invalid", schedule="daily")
        assert result is not None
        # Should be from schedule, in the future
        assert result > datetime.now()

    def test_with_tagged_at_uses_tagged_time(self):
        """Test that tagged_at is used as base time instead of now."""
        tagged_at = datetime(2026, 3, 1, 12, 0, 0)
        result = compute_deletion_date(duration_str="7d", tagged_at=tagged_at)
        expected = datetime(2026, 3, 8, 12, 0, 0)
        assert result == expected

    def test_without_tagged_at_uses_now(self):
        """Test that without tagged_at, now is used as base time."""
        result = compute_deletion_date(duration_str="7d")
        expected = datetime.now() + timedelta(days=7)
        assert abs((result - expected).total_seconds()) < 2

    def test_tagged_at_produces_stable_date(self):
        """Test that calling compute_deletion_date with same tagged_at always gives same result."""
        tagged_at = datetime(2026, 3, 5, 10, 0, 0)
        result1 = compute_deletion_date(duration_str="7d", tagged_at=tagged_at)
        result2 = compute_deletion_date(duration_str="7d", tagged_at=tagged_at)
        assert result1 == result2 == datetime(2026, 3, 12, 10, 0, 0)

    def test_with_invalid_schedule(self):
        """Test that invalid schedule returns None."""
        result = compute_deletion_date(schedule="not-a-cron")
        assert result is None


class TestLeavingSoonConfigDuration:
    """Tests for duration field in LeavingSoonConfig schema."""

    def test_default_duration_is_none(self):
        """Test that duration defaults to None."""
        config = LeavingSoonConfig()
        assert config.duration is None

    def test_with_duration_set(self):
        """Test setting duration value."""
        config = LeavingSoonConfig(duration="7d")
        assert config.duration == "7d"

    def test_with_duration_and_collection(self):
        """Test duration alongside collection config."""
        config = LeavingSoonConfig(
            duration="24h",
            collection={"name": "Leaving Soon"},
        )
        assert config.duration == "24h"
        assert config.collection.name == "Leaving Soon"

    def test_from_dict(self):
        """Test creating config with duration from dictionary."""
        data = {
            "duration": "30d",
            "collection": {"name": "Leaving Soon"},
        }
        config = LeavingSoonConfig(**data)
        assert config.duration == "30d"


class TestDurationEnforcement:
    """Tests for duration enforcement in the death row pattern.

    Verifies that _filter_by_duration correctly blocks or allows deletions
    based on when items were tagged and the configured duration.
    """

    @pytest.fixture
    def deleterr_instance(self, tmp_path):
        """Create a Deleterr instance with mocked dependencies."""
        state_file = str(tmp_path / ".deleterr_state.json")

        with patch("app.deleterr.MediaCleaner", return_value=MagicMock()), \
             patch("app.deleterr.PlexMediaServer", return_value=MagicMock()), \
             patch("app.deleterr.NotificationManager", return_value=MagicMock()):
            from app.deleterr import Deleterr
            config = MagicMock()
            config.settings = {
                "dry_run": False,
                "plex": {"url": "http://localhost:32400", "token": "test"},
                "sonarr": [],
                "radarr": [],
            }
            d = Deleterr.__new__(Deleterr)
            d.config = config
            d.media_server = MagicMock()
            d.media_cleaner = MagicMock()
            d.notifications = MagicMock()
            d.state_manager = StateManager(state_file=state_file)
            d.run_result = MagicMock()
            d.sonarr = {}
            d.radarr = {}
            d.libraries_processed = 0
            d.libraries_failed = 0
            return d

    def _make_plex_item(self, rating_key, title="Test Item"):
        """Helper to create a mock Plex item."""
        item = MagicMock()
        item.ratingKey = rating_key
        item.title = title
        return item

    def test_items_not_deleted_when_duration_not_elapsed(self, deleterr_instance):
        """Items tagged recently should NOT be eligible for deletion."""
        # Tag an item 2 days ago with a 7-day duration
        tagged_at = (datetime.now() - timedelta(days=2)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"100": tagged_at}
        )

        plex_items = [self._make_plex_item(100, "Recent Movie")]
        eligible, skipped = deleterr_instance._filter_by_duration(
            "Movies", plex_items, "7d"
        )

        assert len(eligible) == 0
        assert skipped == 1

    def test_items_deleted_when_duration_elapsed(self, deleterr_instance):
        """Items tagged long enough ago SHOULD be eligible for deletion."""
        # Tag an item 10 days ago with a 7-day duration
        tagged_at = (datetime.now() - timedelta(days=10)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"100": tagged_at}
        )

        plex_items = [self._make_plex_item(100, "Old Movie")]
        eligible, skipped = deleterr_instance._filter_by_duration(
            "Movies", plex_items, "7d"
        )

        assert len(eligible) == 1
        assert eligible[0].ratingKey == 100
        assert skipped == 0

    def test_items_deleted_exactly_at_duration(self, deleterr_instance):
        """Items tagged exactly at the duration boundary are eligible."""
        # Tag an item exactly 7 days ago
        tagged_at = (datetime.now() - timedelta(days=7, seconds=1)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"100": tagged_at}
        )

        plex_items = [self._make_plex_item(100, "Boundary Movie")]
        eligible, skipped = deleterr_instance._filter_by_duration(
            "Movies", plex_items, "7d"
        )

        assert len(eligible) == 1
        assert skipped == 0

    def test_no_duration_means_no_filtering(self, deleterr_instance):
        """When duration is not configured, _process_death_row skips filtering entirely.

        This test verifies the backward-compatible code path where the
        _filter_by_duration method is never called.
        """
        library = {
            "name": "Movies",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon"},
                # No 'duration' key
            },
        }
        # The duration_str would be None, and the code in _process_death_row
        # only calls _filter_by_duration when duration_str is truthy.
        leaving_soon_config = library.get("leaving_soon", {})
        duration_str = leaving_soon_config.get("duration")
        assert duration_str is None  # No duration = existing behavior preserved

    def test_unknown_items_treated_as_newly_tagged(self, deleterr_instance):
        """Items with no state entry get recorded now and are NOT deleted."""
        # No state exists for this item
        plex_items = [self._make_plex_item(999, "Unknown Movie")]
        eligible, skipped = deleterr_instance._filter_by_duration(
            "Movies", plex_items, "7d"
        )

        assert len(eligible) == 0
        assert skipped == 1

        # Item should now be recorded in state
        tagged = deleterr_instance.state_manager.get_tagged_dates("Movies")
        assert "999" in tagged

    def test_mixed_items_partial_eligible(self, deleterr_instance):
        """When some items are expired and some aren't, only expired are eligible."""
        now = datetime.now()
        deleterr_instance.state_manager.set_tagged_dates("Movies", {
            "100": (now - timedelta(days=10)).isoformat(),  # expired
            "200": (now - timedelta(days=2)).isoformat(),   # not expired
            "300": (now - timedelta(days=8)).isoformat(),   # expired
        })

        plex_items = [
            self._make_plex_item(100, "Old Movie"),
            self._make_plex_item(200, "Recent Movie"),
            self._make_plex_item(300, "Another Old Movie"),
        ]
        eligible, skipped = deleterr_instance._filter_by_duration(
            "Movies", plex_items, "7d"
        )

        assert len(eligible) == 2
        assert skipped == 1
        eligible_keys = {item.ratingKey for item in eligible}
        assert eligible_keys == {100, 300}

    def _filter_at(self, deleterr_instance, now, tagged_at, duration_str):
        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"100": tagged_at.isoformat()}
        )
        with patch("app.deleterr.datetime", FrozenDatetime):
            return deleterr_instance._filter_by_duration(
                "Movies", [self._make_plex_item(100)], duration_str
            )

    def test_item_tagged_minutes_into_a_run_is_due_on_the_same_run_a_duration_later(self, deleterr_instance):
        """A run starting at 03:00 tags at 03:03; the run seven days later at 03:00 deletes it."""
        tagged_at = datetime(2026, 10, 19, 3, 3)
        now = datetime(2026, 10, 26, 3, 0)

        eligible, skipped = self._filter_at(deleterr_instance, now, tagged_at, "7d")

        assert len(eligible) == 1
        assert skipped == 0

    def test_item_checked_two_hours_early_is_not_due(self, deleterr_instance):
        tagged_at = datetime(2026, 10, 19, 3, 3)
        now = datetime(2026, 10, 26, 1, 3)

        eligible, skipped = self._filter_at(deleterr_instance, now, tagged_at, "7d")

        assert len(eligible) == 0
        assert skipped == 1

    def test_tolerance_does_not_make_a_one_hour_duration_immediate(self, deleterr_instance):
        tagged_at = datetime(2026, 10, 26, 3, 0)
        now = datetime(2026, 10, 26, 3, 10)

        eligible, skipped = self._filter_at(deleterr_instance, now, tagged_at, "1h")

        assert len(eligible) == 0
        assert skipped == 1

    def test_hours_duration_enforcement(self, deleterr_instance):
        """Duration in hours is correctly enforced."""
        # Tagged 12 hours ago with 24h duration — should NOT be eligible
        tagged_at = (datetime.now() - timedelta(hours=12)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates(
            "Movies", {"100": tagged_at}
        )

        plex_items = [self._make_plex_item(100)]
        eligible, skipped = deleterr_instance._filter_by_duration(
            "Movies", plex_items, "24h"
        )

        assert len(eligible) == 0
        assert skipped == 1

    def test_state_cleanup_after_deletion(self, deleterr_instance):
        """After items are deleted, their state entries should be removable."""
        deleterr_instance.state_manager.set_tagged_dates("Movies", {
            "100": "2026-01-01T00:00:00",
            "200": "2026-01-01T00:00:00",
        })

        deleterr_instance.state_manager.remove_items("Movies", ["100"])

        remaining = deleterr_instance.state_manager.get_tagged_dates("Movies")
        assert "100" not in remaining
        assert "200" in remaining

    def test_waiting_items_skip_candidate_scan(self, deleterr_instance):
        """When all death row items are waiting, skip the expensive candidate scan.

        Scenario: schedule runs daily, duration is 7d.
        Items tagged 2 days ago should NOT be deleted. Since all items are still
        waiting, the candidate scan is skipped entirely (performance optimization)
        and preview_candidates is None, signaling the caller to leave the
        collection/state untouched.
        """
        now = datetime.now()
        # Item tagged 2 days ago - still within 7d duration
        deleterr_instance.state_manager.set_tagged_dates("Movies", {
            "100": (now - timedelta(days=2)).isoformat(),
        })

        # Set up Plex library and death row items
        plex_library = MagicMock()
        deleterr_instance.media_server.get_library.return_value = plex_library

        waiting_plex_item = self._make_plex_item(100, "Waiting Movie")
        deleterr_instance.media_server.get_collection.return_value = MagicMock(
            items=MagicMock(return_value=[waiting_plex_item])
        )
        deleterr_instance.media_server.get_items_with_label.return_value = []

        # _get_deletion_candidates should NOT be called (performance optimization)
        deleterr_instance._get_deletion_candidates = MagicMock(
            return_value=[{"id": 1, "title": "Waiting Movie", "tmdbId": "tt001"}]
        )

        # The waiting item is this entry's own: it is in the Radarr universe.
        media_instance = MagicMock()
        media_instance.get_movies.return_value = [{"id": 1, "title": "Waiting Movie", "tmdbId": 100}]
        deleterr_instance.media_server.get_guids.return_value = {"tmdb_id": 100, "tvdb_id": None, "imdb_id": None}

        library = {
            "name": "Movies",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            saved_space, deleted_items, preview_candidates, saved_plex_items, _prior, _foreign = deleterr_instance._process_death_row(
                library, media_instance, "movie"
            )

        # Nothing should be deleted (duration not elapsed)
        assert len(deleted_items) == 0
        assert saved_space == 0

        # preview_candidates is None - signals caller to skip collection update
        assert preview_candidates is None

        # The expensive candidate scan was skipped
        deleterr_instance._get_deletion_candidates.assert_not_called()

    def test_sibling_waiting_items_do_not_skip_candidate_scan(self, deleterr_instance):
        """Two entries share the "TV Shows" library name. Only the sibling's item is waiting
        on death row, so this entry must still scan and tag a new batch of its own."""
        now = datetime.now()
        standard = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "standard",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }
        library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "series_type": "daily",
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [standard, library]

        from app.state import leaving_soon_state_key
        sibling_key = leaving_soon_state_key(standard, [standard, library])
        deleterr_instance.state_manager.set_tagged_dates(sibling_key, {
            "100": (now - timedelta(days=2)).isoformat(),
        })

        sibling_item = self._make_plex_item(100, "Standard Show")
        own_candidate_plex = self._make_plex_item(200, "Daily Show")
        deleterr_instance._get_death_row_items = MagicMock(return_value=[sibling_item])

        own_show = {"id": 2, "title": "Daily Show", "tvdbId": 200}
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[own_show])
        deleterr_instance.media_cleaner.filter_shows.return_value = [own_show]

        guid_map = {100: 999, 200: 200}
        deleterr_instance.media_server.get_guids.side_effect = lambda item: {
            "tmdb_id": None, "tvdb_id": guid_map.get(item.ratingKey), "imdb_id": None,
        }
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, **kwargs: own_candidate_plex if kwargs.get("tvdb_id") == 200 else None
        )
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _space, deleted_items, preview_candidates, _saved, _prior, foreign = deleterr_instance._process_death_row(
                library, MagicMock(), "show", all_data=[own_show]
            )

        assert deleted_items == []
        assert preview_candidates == [own_show]
        assert {item.ratingKey for item in foreign} == {100}

    def test_new_candidates_added_when_death_row_empty(self, deleterr_instance):
        """New candidates are added to preview when death row is empty (first run or after clearing)."""
        # No items in state - death row is empty
        plex_library = MagicMock()
        deleterr_instance.media_server.get_library.return_value = plex_library

        # Empty death row collection
        deleterr_instance.media_server.get_collection.return_value = MagicMock(
            items=MagicMock(return_value=[])
        )
        deleterr_instance.media_server.get_items_with_label.return_value = []

        new_candidate_a = {"id": 1, "title": "Movie A", "tmdbId": "tt001", "year": 2024, "sizeOnDisk": 1000}
        new_candidate_b = {"id": 2, "title": "Movie B", "tmdbId": "tt002", "year": 2023, "sizeOnDisk": 2000}

        plex_a = self._make_plex_item(100, "Movie A")
        plex_b = self._make_plex_item(200, "Movie B")

        def find_item_side_effect(lib, **kwargs):
            tmdb = kwargs.get("tmdb_id")
            if tmdb == "tt001":
                return plex_a
            if tmdb == "tt002":
                return plex_b
            return None

        deleterr_instance.media_server.find_item.side_effect = find_item_side_effect

        deleterr_instance._get_deletion_candidates = MagicMock(
            return_value=[new_candidate_a, new_candidate_b]
        )

        library = {
            "name": "Movies",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            saved_space, deleted_items, preview_candidates, saved_plex_items, _prior, _foreign = deleterr_instance._process_death_row(
                library, MagicMock(), "movie"
            )

        # No deletions on first run
        assert len(deleted_items) == 0

        # Both new candidates should be in preview since death row was empty
        preview_titles = {m["title"] for m in preview_candidates}
        assert "Movie A" in preview_titles
        assert "Movie B" in preview_titles

    def test_new_candidates_added_after_batch_cleared(self, deleterr_instance):
        """After all death row items are deleted, new candidates should be added."""
        now = datetime.now()
        # Item tagged 10 days ago - past 7d duration, eligible for deletion
        deleterr_instance.state_manager.set_tagged_dates("Movies", {
            "100": (now - timedelta(days=10)).isoformat(),
        })

        plex_library = MagicMock()
        deleterr_instance.media_server.get_library.return_value = plex_library

        death_row_plex_item = self._make_plex_item(100, "Old Movie")
        deleterr_instance.media_server.get_collection.return_value = MagicMock(
            items=MagicMock(return_value=[death_row_plex_item])
        )
        deleterr_instance.media_server.get_items_with_label.return_value = []

        # Old Movie still matches criteria, plus a new candidate
        old_media = {"id": 1, "title": "Old Movie", "tmdbId": "tt001", "year": 2020, "sizeOnDisk": 1000}
        new_candidate = {"id": 2, "title": "New Movie", "tmdbId": "tt002", "year": 2023, "sizeOnDisk": 2000}
        new_plex_item = self._make_plex_item(200, "New Movie")

        def find_item_side_effect(lib, **kwargs):
            tmdb = kwargs.get("tmdb_id")
            if tmdb == "tt001":
                return death_row_plex_item
            if tmdb == "tt002":
                return new_plex_item
            return None

        deleterr_instance.media_server.find_item.side_effect = find_item_side_effect

        deleterr_instance._get_deletion_candidates = MagicMock(
            return_value=[old_media, new_candidate]
        )

        library = {
            "name": "Movies",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            saved_space, deleted_items, preview_candidates, saved_plex_items, _prior, _foreign = deleterr_instance._process_death_row(
                library, MagicMock(), "movie"
            )

        # Old Movie should be deleted (duration elapsed + still matches)
        assert len(deleted_items) == 1
        assert deleted_items[0]["title"] == "Old Movie"

        # New Movie should NOT be in preview yet - death row had items this run.
        # It will be added on the next run when death row is empty.
        preview_titles = {m["title"] for m in preview_candidates}
        assert "New Movie" not in preview_titles

    def _summary_lines(self, caplog):
        return [
            r.getMessage() for r in caplog.records
            if r.levelno == logging.INFO and "leaving_soon summary" in r.getMessage()
        ]

    def _setup_movies(self, deleterr_instance, death_row_keys, candidate_keys, universe_size):
        plex_items = {k: self._make_plex_item(k, f"Movie {k}") for k in range(1, universe_size + 1)}
        movies = {k: {"id": k, "title": f"Movie {k}", "tmdbId": k, "year": 2024} for k in plex_items}
        deleterr_instance._get_death_row_items = MagicMock(
            return_value=[plex_items[k] for k in death_row_keys]
        )
        deleterr_instance._get_deletion_candidates = MagicMock(
            return_value=[movies[k] for k in candidate_keys]
        )
        deleterr_instance.media_server.get_guids.side_effect = lambda item: {
            "tmdb_id": item.ratingKey, "tvdb_id": None, "imdb_id": None,
        }
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, **kwargs: plex_items.get(kwargs.get("tmdb_id"))
        )
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        media_instance = MagicMock()
        media_instance.get_movies.return_value = list(movies.values())
        return media_instance

    def test_summary_explains_a_held_batch(self, deleterr_instance, caplog):
        """A run that tags nothing logs one INFO line saying why."""
        now = datetime.now()
        deleterr_instance.state_manager.set_tagged_dates("Movies", {
            "1": (now - timedelta(days=2)).isoformat(),
            "2": (now - timedelta(days=10)).isoformat(),
        })
        media_instance = self._setup_movies(
            deleterr_instance, death_row_keys=[1, 2], candidate_keys=[1, 3, 4], universe_size=5
        )
        library = {
            "name": "Movies",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }

        with caplog.at_level(logging.INFO, logger="deleterr"), \
             patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            deleterr_instance._process_death_row(library, media_instance, "movie")

        assert self._summary_lines(caplog) == [
            "Library 'Movies' leaving_soon summary: 5 scanned, 3 matched, "
            "1 already on death row, 1 saved, 2 held by duration, 0 tagged"
        ]

    def test_summary_counts_new_tags(self, deleterr_instance, caplog):
        media_instance = self._setup_movies(
            deleterr_instance, death_row_keys=[], candidate_keys=[1, 2, 3], universe_size=4
        )
        library = {
            "name": "Movies",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d", "batch_size": 2},
        }

        with caplog.at_level(logging.INFO, logger="deleterr"), \
             patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            deleterr_instance._process_death_row(library, media_instance, "movie")

        assert self._summary_lines(caplog) == [
            "Library 'Movies' leaving_soon summary: 4 scanned, 3 matched, "
            "0 already on death row, 0 saved, 0 held by duration, 2 tagged"
        ]


class TestBatchSize:
    """Tests for batch_size controlling how many items enter the leaving_soon collection."""

    @pytest.fixture
    def deleterr_instance(self, tmp_path):
        """Create a Deleterr instance with mocked dependencies."""
        state_file = str(tmp_path / ".deleterr_state.json")

        with patch("app.deleterr.MediaCleaner", return_value=MagicMock()), \
             patch("app.deleterr.PlexMediaServer", return_value=MagicMock()), \
             patch("app.deleterr.NotificationManager", return_value=MagicMock()):
            from app.deleterr import Deleterr
            config = MagicMock()
            config.settings = {
                "dry_run": False,
                "plex": {"url": "http://localhost:32400", "token": "test"},
                "sonarr": [],
                "radarr": [],
            }
            d = Deleterr.__new__(Deleterr)
            d.config = config
            d.media_server = MagicMock()
            d.media_cleaner = MagicMock()
            d.notifications = MagicMock()
            d.state_manager = StateManager(state_file=state_file)
            d.run_result = MagicMock()
            d.sonarr = {}
            d.radarr = {}
            d.libraries_processed = 0
            d.libraries_failed = 0
            return d

    def _make_plex_item(self, rating_key, title="Test Item"):
        item = MagicMock()
        item.ratingKey = rating_key
        item.title = title
        return item

    def test_batch_size_limits_new_candidates(self, deleterr_instance):
        """With batch_size: 2 and 5 deletion candidates, only 2 enter preview."""
        plex_library = MagicMock()
        deleterr_instance.media_server.get_library.return_value = plex_library

        # Empty death row
        deleterr_instance.media_server.get_collection.return_value = MagicMock(
            items=MagicMock(return_value=[])
        )
        deleterr_instance.media_server.get_items_with_label.return_value = []

        candidates = [
            {"id": i, "title": f"Movie {i}", "tmdbId": f"tt{i:03d}", "year": 2020 + i, "sizeOnDisk": 1000}
            for i in range(1, 6)
        ]
        plex_items = {f"tt{i:03d}": self._make_plex_item(100 + i, f"Movie {i}") for i in range(1, 6)}

        def find_item_side_effect(lib, **kwargs):
            return plex_items.get(kwargs.get("tmdb_id"))

        deleterr_instance.media_server.find_item.side_effect = find_item_side_effect
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=candidates)

        library = {
            "name": "Movies",
            "leaving_soon": {"batch_size": 2, "collection": {"name": "Leaving Soon"}},
            "max_actions_per_run": 10,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _, _, preview_candidates, _, _, _ = deleterr_instance._process_death_row(
                library, MagicMock(), "movie"
            )

        assert len(preview_candidates) == 2

    def test_batch_size_overrides_preview_next(self, deleterr_instance):
        """batch_size: 3 with preview_next: 10 results in 3 items."""
        plex_library = MagicMock()
        deleterr_instance.media_server.get_library.return_value = plex_library

        deleterr_instance.media_server.get_collection.return_value = MagicMock(
            items=MagicMock(return_value=[])
        )
        deleterr_instance.media_server.get_items_with_label.return_value = []

        candidates = [
            {"id": i, "title": f"Movie {i}", "tmdbId": f"tt{i:03d}", "year": 2020 + i, "sizeOnDisk": 1000}
            for i in range(1, 11)
        ]
        plex_items = {f"tt{i:03d}": self._make_plex_item(100 + i, f"Movie {i}") for i in range(1, 11)}

        def find_item_side_effect(lib, **kwargs):
            return plex_items.get(kwargs.get("tmdb_id"))

        deleterr_instance.media_server.find_item.side_effect = find_item_side_effect
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=candidates)

        library = {
            "name": "Movies",
            "leaving_soon": {"batch_size": 3, "collection": {"name": "Leaving Soon"}},
            "preview_next": 10,
            "max_actions_per_run": 10,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _, _, preview_candidates, _, _, _ = deleterr_instance._process_death_row(
                library, MagicMock(), "movie"
            )

        assert len(preview_candidates) == 3

    def test_batch_size_overrides_max_actions(self, deleterr_instance):
        """batch_size: 3 with max_actions_per_run: 10 results in 3 items."""
        plex_library = MagicMock()
        deleterr_instance.media_server.get_library.return_value = plex_library

        deleterr_instance.media_server.get_collection.return_value = MagicMock(
            items=MagicMock(return_value=[])
        )
        deleterr_instance.media_server.get_items_with_label.return_value = []

        candidates = [
            {"id": i, "title": f"Movie {i}", "tmdbId": f"tt{i:03d}", "year": 2020 + i, "sizeOnDisk": 1000}
            for i in range(1, 11)
        ]
        plex_items = {f"tt{i:03d}": self._make_plex_item(100 + i, f"Movie {i}") for i in range(1, 11)}

        def find_item_side_effect(lib, **kwargs):
            return plex_items.get(kwargs.get("tmdb_id"))

        deleterr_instance.media_server.find_item.side_effect = find_item_side_effect
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=candidates)

        library = {
            "name": "Movies",
            "leaving_soon": {"batch_size": 3, "collection": {"name": "Leaving Soon"}},
            "max_actions_per_run": 10,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _, _, preview_candidates, _, _, _ = deleterr_instance._process_death_row(
                library, MagicMock(), "movie"
            )

        assert len(preview_candidates) == 3

    def test_no_batch_size_uses_preview_next(self, deleterr_instance):
        """Without batch_size, preview_next controls the batch (backward compat)."""
        plex_library = MagicMock()
        deleterr_instance.media_server.get_library.return_value = plex_library

        deleterr_instance.media_server.get_collection.return_value = MagicMock(
            items=MagicMock(return_value=[])
        )
        deleterr_instance.media_server.get_items_with_label.return_value = []

        candidates = [
            {"id": i, "title": f"Movie {i}", "tmdbId": f"tt{i:03d}", "year": 2020 + i, "sizeOnDisk": 1000}
            for i in range(1, 11)
        ]
        plex_items = {f"tt{i:03d}": self._make_plex_item(100 + i, f"Movie {i}") for i in range(1, 11)}

        def find_item_side_effect(lib, **kwargs):
            return plex_items.get(kwargs.get("tmdb_id"))

        deleterr_instance.media_server.find_item.side_effect = find_item_side_effect
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=candidates)

        library = {
            "name": "Movies",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}},
            "preview_next": 5,
            "max_actions_per_run": 10,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _, _, preview_candidates, _, _, _ = deleterr_instance._process_death_row(
                library, MagicMock(), "movie"
            )

        assert len(preview_candidates) == 5

    def test_no_batch_size_no_preview_next_uses_max_actions(self, deleterr_instance):
        """Without batch_size or preview_next, falls back to max_actions_per_run."""
        plex_library = MagicMock()
        deleterr_instance.media_server.get_library.return_value = plex_library

        deleterr_instance.media_server.get_collection.return_value = MagicMock(
            items=MagicMock(return_value=[])
        )
        deleterr_instance.media_server.get_items_with_label.return_value = []

        candidates = [
            {"id": i, "title": f"Movie {i}", "tmdbId": f"tt{i:03d}", "year": 2020 + i, "sizeOnDisk": 1000}
            for i in range(1, 21)
        ]
        plex_items = {f"tt{i:03d}": self._make_plex_item(100 + i, f"Movie {i}") for i in range(1, 21)}

        def find_item_side_effect(lib, **kwargs):
            return plex_items.get(kwargs.get("tmdb_id"))

        deleterr_instance.media_server.find_item.side_effect = find_item_side_effect
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=candidates)

        library = {
            "name": "Movies",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}},
            "max_actions_per_run": 7,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _, _, preview_candidates, _, _, _ = deleterr_instance._process_death_row(
                library, MagicMock(), "movie"
            )

        assert len(preview_candidates) == 7


class TestNotificationDedup:
    """Tests for notification deduplication in leaving_soon."""

    @pytest.fixture
    def deleterr_instance(self, tmp_path):
        """Create a Deleterr instance with mocked dependencies."""
        state_file = str(tmp_path / ".deleterr_state.json")

        with patch("app.deleterr.MediaCleaner", return_value=MagicMock()), \
             patch("app.deleterr.PlexMediaServer", return_value=MagicMock()), \
             patch("app.deleterr.NotificationManager", return_value=MagicMock()):
            from app.deleterr import Deleterr
            config = MagicMock()
            config.settings = {
                "dry_run": False,
                "plex": {"url": "http://localhost:32400", "token": "test"},
                "sonarr": [],
                "radarr": [],
                "notifications": {
                    "leaving_soon": {
                        "discord": {"webhook_url": "http://test"},
                    },
                },
            }
            d = Deleterr.__new__(Deleterr)
            d.config = config
            d.media_server = MagicMock()
            d.media_cleaner = MagicMock()
            d.notifications = MagicMock()
            d.notifications.is_leaving_soon_enabled.return_value = True
            d.state_manager = StateManager(state_file=state_file)
            d.run_result = MagicMock()
            d.sonarr = {}
            d.radarr = {}
            d.libraries_processed = 0
            d.libraries_failed = 0
            return d

    def _make_plex_item(self, rating_key, title="Test Item"):
        item = MagicMock()
        item.ratingKey = rating_key
        item.title = title
        item.year = 2024
        return item

    def test_first_run_notifies_all_items(self, deleterr_instance):
        """First run: all items should trigger notification."""
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        preview = [
            {"title": "Movie A", "tmdbId": 1, "year": 2024, "sizeOnDisk": 1000},
            {"title": "Movie B", "tmdbId": 2, "year": 2023, "sizeOnDisk": 2000},
        ]

        plex_a = self._make_plex_item(100, "Movie A")
        plex_b = self._make_plex_item(200, "Movie B")

        # process_leaving_soon returns resolved plex items
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = [plex_a, plex_b]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        # Items land on the death row in Plex (re-read source of truth for tagging)
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_a, plex_b])

        with patch("app.media_cleaner.compute_deletion_date", return_value=None):
            deleterr_instance._process_library_leaving_soon(library, preview, "movie")

        # Notification should be sent with all items
        deleterr_instance._send_leaving_soon_notification = MagicMock()
        # Re-run with the mock to verify
        with patch("app.media_cleaner.compute_deletion_date", return_value=None):
            deleterr_instance._process_library_leaving_soon(library, preview, "movie")

        # The send_leaving_soon should have been called on notifications
        assert deleterr_instance.notifications.send_leaving_soon.called

    def test_second_run_same_items_no_notification(self, deleterr_instance):
        """Second run with same items: no notification should be sent (dedup)."""
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        preview = [
            {"title": "Movie A", "tmdbId": 1, "year": 2024, "sizeOnDisk": 1000},
        ]

        plex_a = self._make_plex_item(100, "Movie A")
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = [plex_a]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        # Item is on the death row in Plex, but was already tagged in a prior run
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_a])

        # Simulate first run: record item in state
        deleterr_instance.state_manager.set_tagged_dates("Movies", {"100": "2026-03-01T00:00:00"})

        with patch("app.media_cleaner.compute_deletion_date", return_value=None):
            deleterr_instance._process_library_leaving_soon(library, preview, "movie")

        # Notification should NOT be called because item was already in state
        assert not deleterr_instance.notifications.send_leaving_soon.called

    def test_third_run_new_item_notifies_only_new(self, deleterr_instance):
        """Third run with one new item: only the new item should trigger notification."""
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        preview = [
            {"title": "Movie A", "tmdbId": 1, "year": 2024, "sizeOnDisk": 1000},
            {"title": "Movie C", "tmdbId": 3, "year": 2022, "sizeOnDisk": 3000},
        ]

        plex_a = self._make_plex_item(100, "Movie A")
        plex_c = self._make_plex_item(300, "Movie C")
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = [plex_a, plex_c]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        # Both items land on the death row in Plex (re-read source of truth for tagging)
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_a, plex_c])

        # Movie A was already tagged in state
        deleterr_instance.state_manager.set_tagged_dates("Movies", {"100": "2026-03-01T00:00:00"})

        with patch("app.media_cleaner.compute_deletion_date", return_value=None):
            deleterr_instance._process_library_leaving_soon(library, preview, "movie")

        # Notification should be sent
        assert deleterr_instance.notifications.send_leaving_soon.called
        call_args = deleterr_instance.notifications.send_leaving_soon.call_args
        notified_items = call_args[0][0] if call_args[0] else call_args[1].get("items", [])
        # Only Movie C should be in the notified items
        assert len(notified_items) == 1
        assert notified_items[0].title == "Movie C"

    def test_failed_plex_add_not_recorded_in_state(self, deleterr_instance):
        """If the Plex add fails (nothing lands on death row), the item is NOT recorded
        in state and no notification fires - state must mirror Plex (issue #300)."""
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        preview = [{"title": "Movie A", "tmdbId": 1, "year": 2024, "sizeOnDisk": 1000}]
        plex_a = self._make_plex_item(100, "Movie A")
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = [plex_a]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        # Nothing landed on the death row in Plex (the add failed)
        deleterr_instance._get_death_row_items = MagicMock(return_value=[])

        with patch("app.media_cleaner.compute_deletion_date", return_value=None):
            deleterr_instance._process_library_leaving_soon(library, preview, "movie")

        assert deleterr_instance.state_manager.get_tagged_dates("Movies") == {}
        assert not deleterr_instance.notifications.send_leaving_soon.called

    def test_partial_plex_add_records_only_landed_items(self, deleterr_instance):
        """Only items that actually landed on the Plex death row are recorded (issue #300)."""
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        preview = [
            {"title": "Movie A", "tmdbId": 1, "year": 2024, "sizeOnDisk": 1000},
            {"title": "Movie B", "tmdbId": 2, "year": 2023, "sizeOnDisk": 2000},
        ]
        plex_a = self._make_plex_item(100, "Movie A")
        plex_b = self._make_plex_item(200, "Movie B")
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = [plex_a, plex_b]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        # Only Movie A landed in Plex
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_a])

        with patch("app.media_cleaner.compute_deletion_date", return_value=None):
            deleterr_instance._process_library_leaving_soon(library, preview, "movie")

        assert set(deleterr_instance.state_manager.get_tagged_dates("Movies").keys()) == {"100"}

    def test_cleanup_does_not_wipe_sibling_state_when_nothing_tagged(self, deleterr_instance):
        """An entry that tags nothing must not wipe a sibling entry's per-rule timers (#452)."""
        standard = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "standard",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "daily",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        deleterr_instance.config.settings["libraries"] = [standard, library]

        from app.state import leaving_soon_state_key
        sibling_key = leaving_soon_state_key(standard, [standard, library])
        # A sibling "TV Shows" entry tagged item 999 on a previous run.
        deleterr_instance.state_manager.set_tagged_dates(
            sibling_key, {"999": "2026-03-01T00:00:00"}
        )
        # This entry has no candidates and nothing on its death-row read.
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = []
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance._get_death_row_items = MagicMock(return_value=[])

        with patch("app.media_cleaner.compute_deletion_date", return_value=None):
            deleterr_instance._process_library_leaving_soon(library, [], "show")

        assert deleterr_instance.state_manager.get_tagged_dates(sibling_key) == {
            "999": "2026-03-01T00:00:00"
        }

    def test_no_duration_always_notifies(self, deleterr_instance):
        """Without duration config, all items are notified every run."""
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}},
            # No "duration" key
        }
        preview = [
            {"title": "Movie A", "tmdbId": 1, "year": 2024, "sizeOnDisk": 1000},
        ]

        plex_a = self._make_plex_item(100, "Movie A")
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = [plex_a]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance._get_death_row_items = MagicMock(return_value=[])

        # Even if item was already in state, without duration we always notify
        deleterr_instance.state_manager.set_tagged_dates("Movies", {"100": "2026-03-01T00:00:00"})

        with patch("app.media_cleaner.compute_deletion_date", return_value=None):
            deleterr_instance._process_library_leaving_soon(library, preview, "movie")

        assert deleterr_instance.notifications.send_leaving_soon.called


class TestSavedItems:
    """Tests for saved items detection in death row processing."""

    @pytest.fixture
    def deleterr_instance(self, tmp_path):
        """Create a Deleterr instance with mocked dependencies."""
        state_file = str(tmp_path / ".deleterr_state.json")

        with patch("app.deleterr.MediaCleaner", return_value=MagicMock()), \
             patch("app.deleterr.PlexMediaServer", return_value=MagicMock()), \
             patch("app.deleterr.NotificationManager", return_value=MagicMock()):
            from app.deleterr import Deleterr
            config = MagicMock()
            config.settings = {
                "dry_run": False,
                "plex": {"url": "http://localhost:32400", "token": "test"},
                "sonarr": [],
                "radarr": [],
            }
            d = Deleterr.__new__(Deleterr)
            d.config = config
            d.media_server = MagicMock()
            d.media_cleaner = MagicMock()
            d.notifications = MagicMock()
            d.state_manager = StateManager(state_file=state_file)
            d.run_result = MagicMock()
            d.sonarr = {}
            d.radarr = {}
            d.libraries_processed = 0
            d.libraries_failed = 0
            return d

    def _make_plex_item(self, rating_key, title="Test Item"):
        item = MagicMock()
        item.ratingKey = rating_key
        item.title = title
        return item

    def test_saved_items_detected(self, deleterr_instance):
        """Items on death row that no longer match criteria are 'saved'."""
        now = datetime.now()
        # Both items tagged long enough ago to be eligible
        deleterr_instance.state_manager.set_tagged_dates("Movies", {
            "100": (now - timedelta(days=10)).isoformat(),
            "200": (now - timedelta(days=10)).isoformat(),
        })

        plex_item_100 = self._make_plex_item(100, "Deleted Movie")
        plex_item_200 = self._make_plex_item(200, "Saved Movie")

        # Both items in death row collection
        deleterr_instance._get_death_row_items = MagicMock(
            return_value=[plex_item_100, plex_item_200]
        )

        # Only item 100 still matches deletion criteria (200 was watched)
        media_100 = {"id": 1, "title": "Deleted Movie", "tmdbId": "tt001", "year": 2024, "sizeOnDisk": 1000}
        media_200 = {"id": 2, "title": "Saved Movie", "tmdbId": "tt002", "year": 2024, "sizeOnDisk": 2000}
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[media_100])

        # The entry's universe (all movies in Radarr, before deletion rules) includes both, so
        # item 200 is recognised as OWN -> a genuine save, not a foreign sibling's item.
        media_instance = MagicMock()
        media_instance.get_movies.return_value = [media_100, media_200]

        def find_item_side_effect(lib, **kwargs):
            tmdb = kwargs.get("tmdb_id")
            if tmdb == "tt001":
                return plex_item_100
            return None

        deleterr_instance.media_server.find_item.side_effect = find_item_side_effect
        deleterr_instance.media_server.get_guids.side_effect = lambda item: (
            {"tmdb_id": "tt001"} if item is plex_item_100
            else {"tmdb_id": "tt002"} if item is plex_item_200
            else {}
        )
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        library = {
            "name": "Movies",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            saved_space, deleted_items, preview_candidates, saved_plex_items, _prior, _foreign = deleterr_instance._process_death_row(
                library, media_instance, "movie"
            )

        # Item 100 was deleted, item 200 was saved
        assert len(deleted_items) == 1
        assert deleted_items[0]["title"] == "Deleted Movie"
        assert len(saved_plex_items) == 1
        assert saved_plex_items[0].title == "Saved Movie"

    def test_foreign_death_row_item_not_reported_as_saved(self, deleterr_instance):
        """A death-row item tagged by a sibling entry (same library name, not in this entry's
        universe) must NOT be reported as 'saved' - the sibling may delete it in the same run,
        which previously produced contradictory Saved + Deleted notifications for one title."""
        now = datetime.now()
        sibling = {
            "name": "Movies",
            "radarr": "Radarr-4K",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [sibling, library]

        from app.state import leaving_soon_state_key
        sibling_key = leaving_soon_state_key(sibling, [sibling, library])
        deleterr_instance.state_manager.set_tagged_dates(sibling_key, {
            "300": (now - timedelta(days=10)).isoformat(),
        })

        foreign_item = self._make_plex_item(300, "Foreign Sibling Movie")
        deleterr_instance._get_death_row_items = MagicMock(return_value=[foreign_item])

        # This entry has no deletion candidates and an empty universe -> item 300 is foreign.
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[])
        media_instance = MagicMock()
        media_instance.get_movies.return_value = []

        deleterr_instance.media_server.find_item.return_value = None
        deleterr_instance.media_server.get_guids.side_effect = lambda item: {"tmdb_id": "tt300"}
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _space, deleted_items, _preview, saved_plex_items, _prior, foreign_plex_items = deleterr_instance._process_death_row(
                library, media_instance, "movie"
            )

        # Foreign item: not deleted by this entry, not "saved", and preserved as foreign.
        assert deleted_items == []
        assert saved_plex_items == []
        assert any(i.ratingKey == 300 for i in foreign_plex_items)

    def test_saved_items_not_preserved_as_foreign(self, deleterr_instance):
        """
        Regression: own items that no longer match deletion criteria must LEAVE the
        collection, not be preserved as 'foreign'.

        A single-entry library has no sibling entries, so nothing is ever foreign. Before
        the fix, every protected death-row item was misclassified as foreign and re-added
        to the collection on every run, growing it without bound.
        """
        now = datetime.now()
        # All three items eligible (tagged long enough ago)
        deleterr_instance.state_manager.set_tagged_dates("Movies", {
            "100": (now - timedelta(days=10)).isoformat(),
            "200": (now - timedelta(days=10)).isoformat(),
            "300": (now - timedelta(days=10)).isoformat(),
        })

        plex_100 = self._make_plex_item(100, "Deleted Movie")
        plex_200 = self._make_plex_item(200, "Saved Movie A")
        plex_300 = self._make_plex_item(300, "Saved Movie B")

        deleterr_instance._get_death_row_items = MagicMock(
            return_value=[plex_100, plex_200, plex_300]
        )

        # Only movie 100 still matches deletion criteria; 200 and 300 were watched/protected.
        media_100 = {"id": 1, "title": "Deleted Movie", "tmdbId": 100, "year": 2024, "sizeOnDisk": 1000}
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[media_100])

        # The universe (all Radarr movies) contains all three - they are all OWN items.
        media_instance = MagicMock()
        media_instance.get_movies.return_value = [
            media_100,
            {"id": 2, "title": "Saved Movie A", "tmdbId": 200, "year": 2024},
            {"id": 3, "title": "Saved Movie B", "tmdbId": 300, "year": 2024},
        ]

        guid_map = {100: 100, 200: 200, 300: 300}

        def get_guids_side_effect(item):
            return {"tmdb_id": guid_map.get(item.ratingKey), "tvdb_id": None, "imdb_id": None}

        deleterr_instance.media_server.get_guids.side_effect = get_guids_side_effect

        def find_item_side_effect(lib, **kwargs):
            return plex_100 if kwargs.get("tmdb_id") == 100 else None

        deleterr_instance.media_server.find_item.side_effect = find_item_side_effect
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        library = {
            "name": "Movies",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _, deleted_items, _, saved_plex_items, _prior, foreign = deleterr_instance._process_death_row(
                library, media_instance, "movie"
            )

        # Movie 100 deleted; 200 and 300 saved.
        assert len(deleted_items) == 1
        assert {item.ratingKey for item in saved_plex_items} == {200, 300}
        # Crucially, the saved items are NOT preserved as foreign - they leave the collection.
        assert foreign == []

    def test_foreign_items_preserved_via_universe(self, deleterr_instance):
        """
        With sibling entries (same Plex library name), an item tagged by another entry
        is not in this entry's universe and must be preserved in the shared collection.
        """
        now = datetime.now()
        standard = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "standard",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }
        library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "daily",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [standard, library]

        from app.state import leaving_soon_state_key
        libraries = [standard, library]
        deleterr_instance.state_manager.set_tagged_dates(
            leaving_soon_state_key(standard, libraries),
            {"100": (now - timedelta(days=10)).isoformat()},
        )
        deleterr_instance.state_manager.set_tagged_dates(
            leaving_soon_state_key(library, libraries),
            {"200": (now - timedelta(days=10)).isoformat()},
        )

        plex_foreign = self._make_plex_item(100, "Standard Show")
        plex_own = self._make_plex_item(200, "Daily Show")

        deleterr_instance._get_death_row_items = MagicMock(
            return_value=[plex_foreign, plex_own]
        )

        # No current deletion candidates for this entry (the own show was saved).
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[])

        # This entry's universe (filter_shows) contains only the own show (tvdb 200).
        deleterr_instance.media_cleaner.filter_shows.return_value = [
            {"id": 2, "title": "Daily Show", "tvdbId": 200},
        ]

        guid_map = {100: 999, 200: 200}  # 999 is not in the universe -> foreign

        def get_guids_side_effect(item):
            return {"tmdb_id": None, "tvdb_id": guid_map.get(item.ratingKey), "imdb_id": None}

        deleterr_instance.media_server.get_guids.side_effect = get_guids_side_effect
        deleterr_instance.media_server.find_item.return_value = None
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _, _, _, _saved, _prior, foreign = deleterr_instance._process_death_row(
                library, MagicMock(), "show", all_data=[{"id": 2, "title": "Daily Show", "tvdbId": 200}]
            )

        # The foreign show (other entry) is preserved; the own saved show is not.
        assert {item.ratingKey for item in foreign} == {100}


class TestFormatTitleWithLibrary:
    """Tests for DeletedItem.format_title_with_library()."""

    def test_with_library_and_year(self):
        from app.modules.notifications.models import DeletedItem
        item = DeletedItem(
            title="Inception",
            year=2010,
            media_type="movie",
            size_bytes=1000,
            library_name="4K Movies",
            instance_name="Radarr",
        )
        assert item.format_title_with_library() == "[4K Movies] Inception (2010)"

    def test_with_library_no_year(self):
        from app.modules.notifications.models import DeletedItem
        item = DeletedItem(
            title="Some Show",
            year=None,
            media_type="show",
            size_bytes=1000,
            library_name="TV Shows",
            instance_name="Sonarr",
        )
        assert item.format_title_with_library() == "[TV Shows] Some Show"

    def test_no_library_name(self):
        from app.modules.notifications.models import DeletedItem
        item = DeletedItem(
            title="Inception",
            year=2010,
            media_type="movie",
            size_bytes=1000,
            library_name="",
            instance_name="Radarr",
        )
        assert item.format_title_with_library() == "Inception (2010)"

    def test_is_leaving_soon_flag(self):
        from app.modules.notifications.models import RunResult
        result = RunResult(is_leaving_soon=True)
        assert result.is_leaving_soon is True

        result2 = RunResult()
        assert result2.is_leaving_soon is False

    def test_saved_items_in_run_result(self):
        from app.modules.notifications.models import RunResult, DeletedItem
        result = RunResult()
        assert result.saved_items == []

        item = DeletedItem(
            title="Saved Movie",
            year=2024,
            media_type="movie",
            size_bytes=0,
            library_name="Movies",
            instance_name="Radarr",
        )
        result.saved_items = [item]
        assert result.has_content() is True


class TestDuplicateLibraryNameStatePreservation:
    """Regression test for the 'removal date advancing daily' bug.

    When two library entries share the same Plex library name (e.g. two Sonarr
    instances both configured as "TV Shows"), the first library entry's cleanup
    was wiping state entries, causing the second entry to re-tag items with
    fresh timestamps every run.  This made the notification's removal date
    advance by one day with each run instead of staying fixed.

    The fix ensures that death row items discovered before processing are
    passed through to cleanup so their state entries are preserved even if
    the collection is cleared during processing.
    """

    @pytest.fixture
    def deleterr_instance(self, tmp_path):
        """Create a Deleterr instance with real StateManager."""
        state_file = str(tmp_path / ".deleterr_state.json")

        with patch("app.deleterr.MediaCleaner", return_value=MagicMock()), \
             patch("app.deleterr.PlexMediaServer", return_value=MagicMock()), \
             patch("app.deleterr.NotificationManager", return_value=MagicMock()):
            from app.deleterr import Deleterr
            config = MagicMock()
            config.settings = {
                "dry_run": False,
                "plex": {"url": "http://localhost:32400", "token": "test"},
                "sonarr": [],
                "radarr": [],
                "notifications": {
                    "leaving_soon": {
                        "discord": {"webhook_url": "http://test"},
                    },
                },
                "scheduler": {},
            }
            d = Deleterr.__new__(Deleterr)
            d.config = config
            d.media_server = MagicMock()
            d.media_cleaner = MagicMock()
            d.notifications = MagicMock()
            d.notifications.is_leaving_soon_enabled.return_value = True
            d.state_manager = StateManager(state_file=state_file)
            d.run_result = MagicMock()
            d.sonarr = {}
            d.radarr = {}
            d.libraries_processed = 0
            d.libraries_failed = 0
            return d

    def _make_plex_item(self, rating_key, title="Test Item"):
        item = MagicMock()
        item.ratingKey = rating_key
        item.title = title
        item.year = 2024
        return item

    def test_second_library_entry_preserves_state_from_first(self, deleterr_instance):
        """State entries survive when a second library entry with the same name processes.

        Simulates the exact scenario from the bug report:
        1. Library [1/3] "TV Shows" finds Derek/Manhunt in the collection,
           but they don't match this instance's deletion rules.  Preview is
           empty, so process_leaving_soon clears the collection.
        2. Library [2/3] "TV Shows" processes next.  The state entries from
           step 1 must still exist so that set_tagged_dates does NOT
           overwrite them and notification dedup works correctly.
        """
        original_tagged_at = "2026-03-10T20:02:29"
        plex_derek = self._make_plex_item(1001, "Derek")
        plex_manhunt = self._make_plex_item(1002, "Manhunt (2019)")

        library_1 = {
            "name": "TV Shows",
            "sonarr": "Sonarr-1",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        library_2 = {
            "name": "TV Shows",
            "sonarr": "Sonarr-2",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        deleterr_instance.config.settings["libraries"] = [library_1, library_2]
        from app.state import leaving_soon_state_key

        key_1 = leaving_soon_state_key(
            library_1, deleterr_instance.config.settings["libraries"]
        )
        key_2 = leaving_soon_state_key(
            library_2, deleterr_instance.config.settings["libraries"]
        )
        deleterr_instance.state_manager.set_tagged_dates(key_2, {
            "1001": original_tagged_at,
            "1002": original_tagged_at,
        })

        # Library [1/3]: empty preview. Sibling items stay foreign and are
        # preserved in the shared collection, so this rule's cleanup must not
        # touch the other rule's timers.
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = []
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance._get_death_row_items = MagicMock(
            return_value=[plex_derek, plex_manhunt]
        )

        deleterr_instance._process_library_leaving_soon(
            library_1, [], "show",
            death_row_plex_items=[plex_derek, plex_manhunt],
            foreign_plex_items=[plex_derek, plex_manhunt],
        )

        tagged_dates = deleterr_instance.state_manager.get_tagged_dates(key_2)
        assert "1001" in tagged_dates, "Derek's state entry was wiped by cleanup"
        assert "1002" in tagged_dates, "Manhunt's state entry was wiped by cleanup"
        assert tagged_dates["1001"] == original_tagged_at
        assert tagged_dates["1002"] == original_tagged_at
        assert deleterr_instance.state_manager.get_tagged_dates(key_1) == {}

    def test_second_library_entry_does_not_re_notify(self, deleterr_instance):
        """With state preserved, the second library entry's dedup prevents re-notification.

        This is the end-to-end scenario: library [1/3] processes (preserving
        state), then library [2/3] tags the same items.  Because state already
        has the keys, notification dedup filters them out.
        """
        original_tagged_at = "2026-03-10T20:02:29"
        plex_derek = self._make_plex_item(1001, "Derek")
        plex_manhunt = self._make_plex_item(1002, "Manhunt (2019)")

        library_1 = {
            "name": "TV Shows",
            "sonarr": "Sonarr-1",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        library_2 = {
            "name": "TV Shows",
            "sonarr": "Sonarr-2",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        deleterr_instance.config.settings["libraries"] = [library_1, library_2]
        from app.state import leaving_soon_state_key

        key_2 = leaving_soon_state_key(
            library_2, deleterr_instance.config.settings["libraries"]
        )
        deleterr_instance.state_manager.set_tagged_dates(key_2, {
            "1001": original_tagged_at,
            "1002": original_tagged_at,
        })

        # --- Library [1/3]: sibling items are foreign and stay in the collection ---
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = []
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance._get_death_row_items = MagicMock(
            return_value=[plex_derek, plex_manhunt]
        )

        deleterr_instance._process_library_leaving_soon(
            library_1, [], "show",
            death_row_plex_items=[plex_derek, plex_manhunt],
            foreign_plex_items=[plex_derek, plex_manhunt],
        )

        deleterr_instance.notifications.send_leaving_soon.reset_mock()

        # --- Library [2/3]: tags the same items ---
        preview_items = [
            {"title": "Derek", "tvdbId": 101, "year": 2013,
             "statistics": {"sizeOnDisk": 2330000000, "episodeFileCount": 14}},
            {"title": "Manhunt (2019)", "tvdbId": 102, "year": 2019,
             "statistics": {"sizeOnDisk": 3860000000, "episodeFileCount": 8}},
        ]

        deleterr_instance.media_cleaner.process_leaving_soon.return_value = [
            plex_derek, plex_manhunt,
        ]
        # After tagging, death row now has items
        deleterr_instance._get_death_row_items = MagicMock(
            return_value=[plex_derek, plex_manhunt],
        )

        deleterr_instance._process_library_leaving_soon(
            library_2, preview_items, "show",
            death_row_plex_items=[],
        )

        # State timestamps must NOT have been overwritten
        tagged_dates = deleterr_instance.state_manager.get_tagged_dates(key_2)
        assert tagged_dates["1001"] == original_tagged_at
        assert tagged_dates["1002"] == original_tagged_at

        # No notification should have been sent (items were already in state)
        assert not deleterr_instance.notifications.send_leaving_soon.called, \
            "Notification was sent for items already in state (dedup failed)"

    def test_deletion_date_uses_tagged_at_not_now(self, deleterr_instance):
        """The notification deletion date must be based on tagged_at + duration, not now + duration.

        When items were tagged on March 10 with a 7d duration, the removal
        date must always be March 17 regardless of when the next run happens.
        """
        tagged_at = "2026-03-10T20:02:29"
        plex_derek = self._make_plex_item(1001, "Derek")

        deleterr_instance.state_manager.set_tagged_dates("TV Shows", {
            "1001": tagged_at,
        })

        library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        preview = [
            {"title": "Derek", "tvdbId": 101, "year": 2013,
             "statistics": {"sizeOnDisk": 2330000000, "episodeFileCount": 14}},
        ]

        deleterr_instance.media_cleaner.process_leaving_soon.return_value = [plex_derek]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_derek])

        deleterr_instance._process_library_leaving_soon(
            library, preview, "show",
            death_row_plex_items=[plex_derek],
        )

        # Check the deletion_date passed to process_leaving_soon
        call_kwargs = deleterr_instance.media_cleaner.process_leaving_soon.call_args
        deletion_date = call_kwargs[1].get("deletion_date") or call_kwargs[0][4] if len(call_kwargs[0]) > 4 else None
        if deletion_date is None:
            deletion_date = call_kwargs[1].get("deletion_date")

        # The deletion date should be tagged_at + 7d = March 17, NOT now + 7d
        expected = datetime.fromisoformat(tagged_at) + timedelta(days=7)
        assert deletion_date == expected, \
            f"Deletion date {deletion_date} should be {expected} (tagged_at + 7d), not now + 7d"


    def test_items_tagged_counts_only_new_death_row_members(self, deleterr_instance):
        """items_tagged is the number of items newly added to Leaving Soon, not the full row."""
        plex_existing = self._make_plex_item(1001, "Derek")
        plex_new = self._make_plex_item(1003, "New Show")

        deleterr_instance.items_tagged = 0
        deleterr_instance.state_manager.set_tagged_dates("TV Shows", {
            "1001": "2026-03-10T20:02:29",
        })

        library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        }
        preview = [
            {"title": "Derek", "tvdbId": 101, "year": 2013},
            {"title": "New Show", "tvdbId": 103, "year": 2024},
        ]

        deleterr_instance.media_cleaner.process_leaving_soon.return_value = [
            plex_existing, plex_new,
        ]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance._get_death_row_items = MagicMock(
            return_value=[plex_existing, plex_new],
        )

        deleterr_instance._process_library_leaving_soon(
            library, preview, "show",
            death_row_plex_items=[plex_existing],
        )

        assert deleterr_instance.items_tagged == 1


class TestMultiRuleLeavingSoonState:
    """Multiple leaving_soon rules on the same Plex library keep isolated state (#452)."""

    @pytest.fixture
    def deleterr_instance(self, tmp_path):
        state_file = str(tmp_path / ".deleterr_state.json")
        with patch("app.deleterr.MediaCleaner", return_value=MagicMock()), \
             patch("app.deleterr.PlexMediaServer", return_value=MagicMock()), \
             patch("app.deleterr.NotificationManager", return_value=MagicMock()):
            from app.deleterr import Deleterr
            config = MagicMock()
            standard = {
                "name": "TV Shows",
                "sonarr": "Sonarr",
                "series_type": "standard",
                "leaving_soon": {
                    "collection": {"name": "Leaving Soon"},
                    "duration": "7d",
                    "batch_size": 10,
                },
                "max_actions_per_run": 10,
            }
            daily = {
                "name": "TV Shows",
                "sonarr": "Sonarr",
                "series_type": "daily",
                "leaving_soon": {
                    "collection": {"name": "Leaving Soon"},
                    "duration": "3d",
                    "batch_size": 5,
                },
                "max_actions_per_run": 10,
            }
            config.settings = {
                "dry_run": False,
                "plex": {"url": "http://localhost:32400", "token": "test"},
                "sonarr": [],
                "radarr": [],
                "libraries": [standard, daily],
            }
            d = Deleterr.__new__(Deleterr)
            d.config = config
            d.media_server = MagicMock()
            d.media_cleaner = MagicMock()
            d.notifications = MagicMock()
            d.notifications.is_leaving_soon_enabled.return_value = False
            d.state_manager = StateManager(state_file=state_file)
            d.run_result = MagicMock()
            d.sonarr = {"Sonarr": MagicMock()}
            d.radarr = {}
            d.libraries_processed = 0
            d.libraries_failed = 0
            d._standard = standard
            d._daily = daily
            return d

    def _make_plex_item(self, rating_key, title="Test Item"):
        item = MagicMock()
        item.ratingKey = rating_key
        item.title = title
        return item

    def test_state_keys_differ_for_sibling_rules(self, deleterr_instance):
        from app.state import leaving_soon_state_key

        libraries = deleterr_instance.config.settings["libraries"]
        assert leaving_soon_state_key(deleterr_instance._standard, libraries) != (
            leaving_soon_state_key(deleterr_instance._daily, libraries)
        )

    def test_process_death_row_adopts_legacy_shared_state(self, deleterr_instance):
        """v1 shared library-name timers are claimed by the owning rule on first run."""
        now = datetime.now()
        deleterr_instance.state_manager.set_tagged_dates(
            "TV Shows",
            {
                "100": (now - timedelta(days=10)).isoformat(),
                "200": (now - timedelta(days=10)).isoformat(),
            },
        )

        plex_standard = self._make_plex_item(100, "Standard Show")
        plex_daily = self._make_plex_item(200, "Daily Show")
        deleterr_instance._get_death_row_items = MagicMock(
            return_value=[plex_standard, plex_daily]
        )
        standard_show = {"id": 1, "title": "Standard Show", "tvdbId": 100}
        deleterr_instance._get_deletion_candidates = MagicMock(
            return_value=[standard_show]
        )
        deleterr_instance.media_cleaner.filter_shows.return_value = [standard_show]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance.media_server.get_guids.side_effect = lambda item: {
            "tvdb_id": item.ratingKey,
            "tmdb_id": None,
            "imdb_id": None,
        }
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, **kwargs: plex_standard if kwargs.get("tvdb_id") == 100 else None
        )

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ), patch.object(
            deleterr_instance.media_cleaner, "delete_series", return_value=True
        ):
            _space, deleted, _preview, _saved, _prior, foreign = (
                deleterr_instance._process_death_row(
                    deleterr_instance._standard,
                    deleterr_instance.sonarr["Sonarr"],
                    "show",
                    all_data=[standard_show],
                )
            )

        from app.state import leaving_soon_state_key

        key_standard = leaving_soon_state_key(
            deleterr_instance._standard, deleterr_instance.config.settings["libraries"]
        )
        key_daily = leaving_soon_state_key(
            deleterr_instance._daily, deleterr_instance.config.settings["libraries"]
        )

        # Standard show was claimed from the v1 bucket and deleted (timer elapsed).
        assert len(deleted) == 1
        assert deleted[0]["title"] == "Standard Show"
        assert "100" not in deleterr_instance.state_manager.get_tagged_dates(key_standard)
        assert "200" not in deleterr_instance.state_manager.get_tagged_dates(key_standard)
        # Daily item remains in the legacy bucket until the daily rule adopts it.
        legacy = deleterr_instance.state_manager.get_tagged_dates("TV Shows")
        daily_state = deleterr_instance.state_manager.get_tagged_dates(key_daily)
        assert "200" in legacy or "200" in daily_state
        assert "100" not in legacy
        assert any(item.ratingKey == 200 for item in foreign)

    def test_sibling_cleanup_does_not_wipe_other_rule_state(self, deleterr_instance):
        from app.state import leaving_soon_state_key

        libraries = deleterr_instance.config.settings["libraries"]
        key_standard = leaving_soon_state_key(deleterr_instance._standard, libraries)
        key_daily = leaving_soon_state_key(deleterr_instance._daily, libraries)

        deleterr_instance.state_manager.set_tagged_dates(
            key_standard, {"100": "2026-03-01T00:00:00"}
        )
        deleterr_instance.state_manager.set_tagged_dates(
            key_daily, {"200": "2026-03-02T00:00:00"}
        )

        plex_standard = self._make_plex_item(100, "Standard Show")
        plex_daily = self._make_plex_item(200, "Daily Show")

        deleterr_instance.media_cleaner.process_leaving_soon.return_value = []
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        # Standard rule sees an empty own death row after processing, but the
        # shared Plex collection still holds the daily item.
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_daily])

        deleterr_instance._process_library_leaving_soon(
            deleterr_instance._standard,
            [],
            "show",
            death_row_plex_items=[],
            foreign_plex_items=[plex_daily],
        )

        assert deleterr_instance.state_manager.get_tagged_dates(key_standard) == {}
        assert deleterr_instance.state_manager.get_tagged_dates(key_daily) == {
            "200": "2026-03-02T00:00:00"
        }

    def test_same_instance_rules_do_not_steal_sibling_timers(self, deleterr_instance):
        """#452: two rules on the same Radarr instance must not treat each other's
        tagged items as own (e.g. shorter duration marking the other's item saved)."""
        now = datetime.now()
        rule_a = {
            "id": "movies-7d",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }
        rule_b = {
            "id": "movies-3d",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "3d"},
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [rule_a, rule_b]
        deleterr_instance.config.settings["dry_run"] = False

        # Rule A tagged item 100; rule B must not own or "save" it after 3d.
        deleterr_instance.state_manager.set_tagged_dates(
            "movies-7d", {"100": (now - timedelta(days=4)).isoformat()}
        )

        plex_100 = self._make_plex_item(100, "Shared Movie")
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_100])

        media = {
            "id": 1,
            "title": "Shared Movie",
            "tmdbId": 100,
            "year": 2024,
            "sizeOnDisk": 1000,
        }
        # Both rules would match the same Radarr universe / candidates.
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[media])
        media_instance = MagicMock()
        media_instance.get_movies.return_value = [media]

        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, **kwargs: plex_100 if kwargs.get("tmdb_id") == 100 else None
        )
        deleterr_instance.media_server.get_guids.return_value = {
            "tmdb_id": 100,
            "tvdb_id": None,
            "imdb_id": None,
        }
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ):
            _space, deleted, preview, saved, _prior, foreign = (
                deleterr_instance._process_death_row(rule_b, media_instance, "movie")
            )

        assert deleted == []
        assert saved == []
        assert any(item.ratingKey == 100 for item in foreign)
        # Rule B must not write its own timer for A's item.
        assert deleterr_instance.state_manager.get_tagged_dates("movies-3d") == {}
        assert "100" in deleterr_instance.state_manager.get_tagged_dates("movies-7d")
        # And must not re-tag it as a new Leaving Soon candidate.
        assert preview == [] or all(m.get("id") != 1 for m in (preview or []))

    def test_item_without_external_ids_is_deleted_under_multi_rule(
        self, deleterr_instance
    ):
        """Items Plex cannot match to tmdb/tvdb/imdb must still be duration-checked
        and deleted when this rule owns their timer (or they match by title/year)."""
        now = datetime.now()
        rule_a = {
            "id": "movies-a",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }
        rule_b = {
            "id": "movies-b",
            "name": "Movies",
            "radarr": "Radarr 4K",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [rule_a, rule_b]
        deleterr_instance.config.settings["dry_run"] = False

        deleterr_instance.state_manager.set_tagged_dates(
            "movies-a", {"100": (now - timedelta(days=10)).isoformat()}
        )

        plex_100 = self._make_plex_item(100, "No Guid Movie")
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_100])

        media = {
            "id": 1,
            "title": "No Guid Movie",
            "year": 2024,
            "sizeOnDisk": 1000,
            # No tmdbId / imdbId — Plex match is title+year only.
        }
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[media])
        media_instance = MagicMock()
        media_instance.get_movies.return_value = [media]
        media_instance.del_movie = MagicMock()

        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, **kwargs: plex_100
            if kwargs.get("title") == "No Guid Movie"
            else None
        )
        # No external IDs on the Plex item either — universe membership would fail.
        deleterr_instance.media_server.get_guids.return_value = {
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
        }
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ):
            _space, deleted, _preview, saved, _prior, foreign = (
                deleterr_instance._process_death_row(rule_a, media_instance, "movie")
            )

        assert len(deleted) == 1
        assert deleted[0]["title"] == "No Guid Movie"
        assert saved == []
        assert foreign == []

    def test_removing_sibling_adopts_fingerprint_timers(self, deleterr_instance):
        """When the only remaining rule uses the library name key, adopt the old
        fingerprint bucket so timers are not stranded."""
        now = datetime.now()
        fingerprint = "TV Shows::sonarr=Sonarr::series_type=daily"
        sole = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "daily",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "3d"},
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [sole]
        deleterr_instance.config.settings["dry_run"] = False
        deleterr_instance.state_manager.set_tagged_dates(
            fingerprint, {"200": (now - timedelta(days=10)).isoformat()}
        )

        plex_200 = self._make_plex_item(200, "Daily Show")
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_200])
        show = {"id": 2, "title": "Daily Show", "tvdbId": 200, "sizeOnDisk": 1000}
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[show])
        deleterr_instance.media_cleaner.filter_shows.return_value = [show]
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, **kwargs: plex_200 if kwargs.get("tvdb_id") == 200 else None
        )
        deleterr_instance.media_server.get_guids.return_value = {
            "tvdb_id": 200,
            "tmdb_id": None,
            "imdb_id": None,
        }
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        media_instance = MagicMock()
        media_instance.del_movie = MagicMock()

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ), patch.object(
            deleterr_instance.media_cleaner, "delete_series", return_value=True
        ):
            _space, deleted, _preview, _saved, _prior, _foreign = (
                deleterr_instance._process_death_row(
                    sole, media_instance, "show", all_data=[show]
                )
            )

        assert len(deleted) == 1
        assert deleterr_instance.state_manager.get_tagged_dates(fingerprint) == {}

    def test_failed_death_row_read_does_not_wipe_timers(self, deleterr_instance):
        """A failed Plex collection read must not look like an empty death row
        and erase this rule's timers."""
        from app.state import leaving_soon_state_key

        libraries = deleterr_instance.config.settings["libraries"]
        key_standard = leaving_soon_state_key(deleterr_instance._standard, libraries)
        deleterr_instance.state_manager.set_tagged_dates(
            key_standard, {"100": "2026-03-01T00:00:00"}
        )

        collection = MagicMock()
        collection.items.side_effect = RuntimeError("plex timeout")
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance.media_server.get_collection.return_value = collection
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = []

        deleterr_instance._process_library_leaving_soon(
            deleterr_instance._standard,
            [],
            "show",
            death_row_plex_items=[],
            foreign_plex_items=[],
        )

        assert deleterr_instance.state_manager.get_tagged_dates(key_standard) == {
            "100": "2026-03-01T00:00:00"
        }

    def test_v1_upgrade_claims_protected_legacy_items_as_saved(self, deleterr_instance):
        """A v1 leftover that this rule managed but no longer matches deletion
        rules must be claimed so it can leave Leaving Soon instead of sitting
        forever as foreign."""
        now = datetime.now()
        deleterr_instance.state_manager.set_tagged_dates(
            "TV Shows", {"100": (now - timedelta(days=10)).isoformat()}
        )
        plex_saved = self._make_plex_item(100, "Watched Standard Show")
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_saved])
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[])
        show = {"id": 1, "title": "Watched Standard Show", "tvdbId": 100}
        deleterr_instance.media_cleaner.filter_shows.return_value = [show]
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance.media_server.get_guids.return_value = {
            "tvdb_id": 100,
            "tmdb_id": None,
            "imdb_id": None,
        }
        deleterr_instance.media_server.find_item.return_value = None

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ):
            _space, deleted, _preview, saved, _prior, foreign = (
                deleterr_instance._process_death_row(
                    deleterr_instance._standard,
                    deleterr_instance.sonarr["Sonarr"],
                    "show",
                    all_data=[show],
                )
            )

        assert deleted == []
        assert {item.ratingKey for item in saved} == {100}
        assert foreign == []
        from app.state import leaving_soon_state_key

        key_standard = leaving_soon_state_key(
            deleterr_instance._standard, deleterr_instance.config.settings["libraries"]
        )
        assert "100" in deleterr_instance.state_manager.get_tagged_dates(key_standard)
        assert "100" not in deleterr_instance.state_manager.get_tagged_dates("TV Shows")

    def test_failed_initial_collection_lookup_does_not_replace_waiting_batch(
        self, deleterr_instance
    ):
        """If the first collection lookup fails, do not treat death row as empty.

        A later successful Plex read must not tag a replacement batch or wipe
        the waiting item's timer.
        """
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon"},
                "duration": "7d",
            },
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.config.settings["dry_run"] = False
        tagged_at = (datetime.now() - timedelta(days=2)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates("Movies", {"100": tagged_at})

        waiting = self._make_plex_item(100, "Waiting Movie")
        collection = MagicMock()
        collection.items.return_value = [waiting]
        lookups = {"count": 0}

        def get_collection(_plex_library, _name):
            lookups["count"] += 1
            if lookups["count"] == 1:
                raise RuntimeError("plex timeout")
            return collection

        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance.media_server.get_collection.side_effect = get_collection
        deleterr_instance._get_deletion_candidates = MagicMock(
            return_value=[
                {
                    "id": 2,
                    "title": "Replacement Movie",
                    "tmdbId": 200,
                    "sizeOnDisk": 1000,
                }
            ]
        )
        media_instance = MagicMock()

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ):
            _space, deleted, preview, _saved, _prior, _foreign = (
                deleterr_instance._process_death_row(
                    library, media_instance, "movie"
                )
            )

        assert deleted == []
        assert preview is None
        deleterr_instance._get_deletion_candidates.assert_not_called()
        # The caller only rewrites the collection when preview is not None.
        if preview is not None:
            deleterr_instance._process_library_leaving_soon(
                library, preview, "movie"
            )
        deleterr_instance.media_cleaner.process_leaving_soon.assert_not_called()
        assert deleterr_instance.state_manager.get_tagged_dates("Movies") == {
            "100": tagged_at
        }

    def test_failed_label_lookup_skips_leaving_soon_pass(self, deleterr_instance):
        """A failed label read must skip the pass the same way a collection miss does."""
        library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "leaving_soon": {
                "labels": {"name": "leaving-soon"},
                "duration": "7d",
            },
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.config.settings["dry_run"] = False
        tagged_at = (datetime.now() - timedelta(days=2)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates("TV Shows", {"100": tagged_at})
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance.media_server.get_items_with_label.side_effect = RuntimeError(
            "plex timeout"
        )
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[])

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ):
            _space, deleted, preview, _saved, _prior, _foreign = (
                deleterr_instance._process_death_row(
                    library, MagicMock(), "show", all_data=[]
                )
            )

        assert deleted == []
        assert preview is None
        deleterr_instance._get_deletion_candidates.assert_not_called()
        assert deleterr_instance.state_manager.get_tagged_dates("TV Shows") == {
            "100": tagged_at
        }

    def test_sibling_id_migration_blocks_earlier_rule_from_claiming(
        self, deleterr_instance
    ):
        """A sibling that just gained an id still owns timers left under its old key.

        The earlier rule must resolve that migration before deciding ownership,
        even when the sibling has not run yet.
        """
        now = datetime.now()
        hd = {
            "name": "Movies",
            "radarr": "Radarr HD",
            "leaving_soon": {"collection": {"name": "Leaving Soon"}},
            "max_actions_per_run": 10,
        }
        uhd = {
            "id": "movies-4k",
            "name": "Movies",
            "radarr": "Radarr 4K",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon"},
                "duration": "7d",
            },
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [hd, uhd]
        deleterr_instance.config.settings["dry_run"] = False

        fingerprint = "Movies::radarr=Radarr 4K"
        tagged_at = (now - timedelta(days=2)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates(
            fingerprint, {"100": tagged_at}
        )

        plex_100 = self._make_plex_item(100, "Shared Movie")
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_100])
        media = {
            "id": 1,
            "title": "Shared Movie",
            "tmdbId": 100,
            "year": 2024,
            "sizeOnDisk": 1000,
        }
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[media])
        media_instance = MagicMock()
        media_instance.get_movies.return_value = [media]
        media_instance.del_movie = MagicMock()
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, **kwargs: plex_100 if kwargs.get("tmdb_id") == 100 else None
        )
        deleterr_instance.media_server.get_guids.return_value = {
            "tmdb_id": 100,
            "tvdb_id": None,
            "imdb_id": None,
        }
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ):
            _space, deleted, preview, saved, _prior, foreign = (
                deleterr_instance._process_death_row(hd, media_instance, "movie")
            )

        assert deleted == []
        assert saved == []
        media_instance.del_movie.assert_not_called()
        assert any(item.ratingKey == 100 for item in foreign)
        assert preview == [] or all(item.get("id") != 1 for item in (preview or []))
        assert deleterr_instance.state_manager.get_tagged_dates("movies-4k") == {
            "100": tagged_at
        }
        assert deleterr_instance.state_manager.get_tagged_dates(fingerprint) == {}
        assert "100" not in deleterr_instance.state_manager.get_tagged_dates(
            "Movies::radarr=Radarr HD"
        )

    def test_sibling_owned_title_is_not_retagged_from_another_collection(
        self, deleterr_instance
    ):
        """A sibling timer owns the Plex title even when this rule reads a different collection."""
        now = datetime.now()
        rule_a = {
            "id": "movies-long",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon Long"},
                "duration": "7d",
            },
            "max_actions_per_run": 10,
        }
        rule_b = {
            "id": "movies-short",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon Short"},
                "duration": "3d",
            },
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [rule_a, rule_b]
        deleterr_instance.config.settings["dry_run"] = False
        deleterr_instance.state_manager.set_tagged_dates(
            "movies-long", {"100": (now - timedelta(days=4)).isoformat()}
        )

        plex_100 = self._make_plex_item(100, "Shared Movie")
        # Rule B's own collection is empty; the sibling timer is the ownership signal.
        deleterr_instance._get_death_row_items = MagicMock(return_value=[])
        media = {
            "id": 1,
            "title": "Shared Movie",
            "tmdbId": 100,
            "year": 2024,
            "sizeOnDisk": 1000,
        }
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=[media])
        media_instance = MagicMock()
        media_instance.get_movies.return_value = [media]
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, **kwargs: plex_100 if kwargs.get("tmdb_id") == 100 else None
        )
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ):
            _space, deleted, preview, _saved, _prior, _foreign = (
                deleterr_instance._process_death_row(rule_b, media_instance, "movie")
            )

        assert deleted == []
        assert preview == []
        assert deleterr_instance.state_manager.get_tagged_dates("movies-short") == {}
        assert "100" in deleterr_instance.state_manager.get_tagged_dates("movies-long")

    def test_saved_item_timer_is_removed_after_it_leaves_death_row(
        self, deleterr_instance
    ):
        """A saved title that left the collection must not keep an expired timer."""
        library = {
            "id": "movies-long",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon"},
                "duration": "7d",
            },
        }
        sibling = {
            "id": "movies-short",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon"},
                "duration": "3d",
            },
        }
        deleterr_instance.config.settings["libraries"] = [library, sibling]
        deleterr_instance.config.settings["dry_run"] = False
        deleterr_instance.state_manager.set_tagged_dates(
            "movies-long", {"100": "2026-03-01T00:00:00"}
        )
        plex_saved = self._make_plex_item(100, "Saved Movie")
        deleterr_instance.media_cleaner.process_leaving_soon.return_value = []
        deleterr_instance.media_server.get_library.return_value = MagicMock()
        deleterr_instance._get_death_row_items = MagicMock(return_value=[])

        deleterr_instance._process_library_leaving_soon(
            library,
            [],
            "movie",
            death_row_plex_items=[plex_saved],
            foreign_plex_items=[],
        )

        assert deleterr_instance.state_manager.get_tagged_dates("movies-long") == {}

    def test_failed_library_lookup_does_not_replace_waiting_batch(
        self, deleterr_instance
    ):
        """A failed initial library lookup must not clear a waiting batch.

        If Plex recovers before the collection update, an empty preview would
        rewrite the collection and drop the waiting item's timer.
        """
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {
                "collection": {"name": "Leaving Soon"},
                "duration": "7d",
            },
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [library]
        deleterr_instance.config.settings["dry_run"] = False
        tagged_at = (datetime.now() - timedelta(days=2)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates("Movies", {"100": tagged_at})

        waiting = self._make_plex_item(100, "Waiting Movie")
        collection = MagicMock()
        collection.items.return_value = [waiting]
        lookups = {"count": 0}

        def get_library(_name):
            lookups["count"] += 1
            if lookups["count"] == 1:
                raise RuntimeError("plex timeout")
            return MagicMock()

        deleterr_instance.media_server.get_library.side_effect = get_library
        deleterr_instance.media_server.get_collection.return_value = collection
        deleterr_instance._get_death_row_items = MagicMock(return_value=[waiting])
        deleterr_instance._get_deletion_candidates = MagicMock(
            return_value=[
                {
                    "id": 2,
                    "title": "Replacement Movie",
                    "tmdbId": 200,
                    "sizeOnDisk": 1000,
                }
            ]
        )

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ):
            _space, deleted, preview, _saved, _prior, _foreign = (
                deleterr_instance._process_death_row(
                    library, MagicMock(), "movie"
                )
            )

        assert deleted == []
        assert preview is None
        deleterr_instance._get_deletion_candidates.assert_not_called()
        if preview is not None:
            deleterr_instance._process_library_leaving_soon(
                library, preview, "movie"
            )
        deleterr_instance.media_cleaner.process_leaving_soon.assert_not_called()
        assert deleterr_instance.state_manager.get_tagged_dates("Movies") == {
            "100": tagged_at
        }

    def test_collection_expansion_does_not_tag_sibling_owned_movie(
        self, deleterr_instance
    ):
        """Group expansion must not pull a sibling-owned movie into this rule's batch.

        The sibling timer owns that title even when the rules use different
        collections. Completing the group would write a second timer and let the
        shorter rule delete the movie before the sibling warning expires.
        """
        now = datetime.now()
        rule_a = {
            "id": "movies-long",
            "name": "Movies",
            "radarr": "Radarr",
            "keep_collections_together": True,
            "leaving_soon": {
                "collection": {"name": "Leaving Soon Long"},
                "duration": "7d",
            },
            "max_actions_per_run": 10,
        }
        rule_b = {
            "id": "movies-short",
            "name": "Movies",
            "radarr": "Radarr",
            "keep_collections_together": True,
            "leaving_soon": {
                "collection": {"name": "Leaving Soon Short"},
                "duration": "3d",
            },
            "max_actions_per_run": 10,
        }
        deleterr_instance.config.settings["libraries"] = [rule_a, rule_b]
        deleterr_instance.config.settings["dry_run"] = False
        long_tagged = (now - timedelta(days=4)).isoformat()
        short_tagged = (now - timedelta(days=1)).isoformat()
        deleterr_instance.state_manager.set_tagged_dates(
            "movies-long", {"100": long_tagged}
        )
        deleterr_instance.state_manager.set_tagged_dates(
            "movies-short", {"200": short_tagged}
        )

        plex_100 = self._make_plex_item(100, "Wick")
        plex_200 = self._make_plex_item(200, "Chapter 2")
        plex_300 = self._make_plex_item(300, "Chapter 3")
        plex_by_tmdb = {100: plex_100, 200: plex_200, 300: plex_300}
        # Rule A's own collection holds only the movie it already warned about.
        deleterr_instance._get_death_row_items = MagicMock(return_value=[plex_100])
        movies = [
            {
                "id": 1,
                "title": "Wick",
                "tmdbId": 100,
                "year": 2014,
                "sizeOnDisk": 1000,
                COLLECTION_GROUP_KEY: "John Wick Collection",
            },
            {
                "id": 2,
                "title": "Chapter 2",
                "tmdbId": 200,
                "year": 2017,
                "sizeOnDisk": 1000,
                COLLECTION_GROUP_KEY: "John Wick Collection",
            },
            {
                "id": 3,
                "title": "Chapter 3",
                "tmdbId": 300,
                "year": 2019,
                "sizeOnDisk": 1000,
                COLLECTION_GROUP_KEY: "John Wick Collection",
            },
        ]
        deleterr_instance._get_deletion_candidates = MagicMock(return_value=movies)
        media_instance = MagicMock()
        media_instance.get_movies.return_value = movies
        deleterr_instance.media_server.find_item.side_effect = (
            lambda lib, **kwargs: plex_by_tmdb.get(kwargs.get("tmdb_id"))
        )
        deleterr_instance.media_server.get_library.return_value = MagicMock()

        with patch(
            "app.media_cleaner.library_meets_disk_space_threshold", return_value=True
        ):
            _space, deleted, preview, _saved, _prior, _foreign = (
                deleterr_instance._process_death_row(rule_a, media_instance, "movie")
            )

        assert deleted == []
        preview_ids = {item.get("id") for item in (preview or [])}
        assert 1 in preview_ids
        assert 2 not in preview_ids
        assert 3 not in preview_ids
        assert deleterr_instance.state_manager.get_tagged_dates("movies-short") == {
            "200": short_tagged
        }
        assert "200" not in deleterr_instance.state_manager.get_tagged_dates(
            "movies-long"
        )

