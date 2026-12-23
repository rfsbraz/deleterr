import sys
import unittest
from unittest.mock import MagicMock, patch

import pytest
from requests.exceptions import HTTPError, Timeout, ConnectionError as RequestsConnectionError

from app.deleterr import Deleterr, acquire_instance_lock, release_instance_lock, main


@pytest.fixture
def deleterr():
    with patch("app.deleterr.MediaCleaner", return_value=MagicMock()), \
         patch("app.deleterr.PlexMediaServer", return_value=MagicMock()), \
         patch("app.deleterr.StateManager", return_value=MagicMock()):
        yield Deleterr(MagicMock())


@patch("app.deleterr.DSonarr")
@patch("app.modules.radarr.DRadarr")
def test_process_radarr(radarr_mock, sonarr_mock, deleterr):
    # Arrange
    deleterr.radarr = {
        "Radarr1": MagicMock(
            get_movie=MagicMock(return_value=[{"title": "Test Movie"}])
        ),
    }
    deleterr.config.settings = {
        "libraries": [{"radarr": "Radarr1"}],
    }
    # Return 3-tuple (saved_space, deleted_items, preview_candidates)
    deleterr.media_cleaner.process_library_movies = MagicMock(return_value=(1000, [{"title": "Test Movie"}], []))

    # Act
    deleterr.process_radarr()

    # Assert
    deleterr.media_cleaner.process_library_movies.assert_called_once_with(
        {"radarr": "Radarr1"},
        deleterr.radarr["Radarr1"],
    )


@patch("app.deleterr.DSonarr")
@patch("app.modules.radarr.DRadarr")
def test_process_radarr_trakt_failure_skips_library(radarr_mock, sonarr_mock, deleterr):
    """A Trakt outage must skip the library (no deletions) instead of crashing."""
    from app.modules.trakt import TraktError

    # Arrange
    deleterr.radarr = {"Radarr1": MagicMock()}
    deleterr.config.settings = {
        "libraries": [{"radarr": "Radarr1"}],
    }
    deleterr.media_cleaner.process_library_movies = MagicMock(
        side_effect=TraktError("Failed to fetch Trakt list 'watchlist' for movies")
    )
    deleterr.run_result = MagicMock()
    failed_before = deleterr.libraries_failed
    processed_before = deleterr.libraries_processed

    # Act - must not raise
    deleterr.process_radarr()

    # Assert - library counted as failed, nothing deleted
    assert deleterr.libraries_failed == failed_before + 1
    assert deleterr.libraries_processed == processed_before
    deleterr.run_result.add_deleted.assert_not_called()


@patch("app.deleterr.DSonarr")
@patch("app.modules.radarr.DRadarr")
def test_process_radarr_mdblist_failure_skips_library(radarr_mock, sonarr_mock, deleterr):
    """An mdblist outage must skip the library (no deletions) instead of failing open."""
    from app.modules.mdblist import MdblistError

    # Arrange
    deleterr.radarr = {"Radarr1": MagicMock()}
    deleterr.config.settings = {
        "libraries": [{"radarr": "Radarr1"}],
    }
    deleterr.media_cleaner.process_library_movies = MagicMock(
        side_effect=MdblistError("Failed to fetch Mdblist list 'protected'")
    )
    deleterr.run_result = MagicMock()
    failed_before = deleterr.libraries_failed
    processed_before = deleterr.libraries_processed

    # Act - must not raise
    deleterr.process_radarr()

    # Assert - library counted as failed, nothing deleted
    assert deleterr.libraries_failed == failed_before + 1
    assert deleterr.libraries_processed == processed_before
    deleterr.run_result.add_deleted.assert_not_called()


@patch("app.deleterr.DSonarr")
@patch("app.modules.radarr.DRadarr")
def test_process_radarr_imdb_failure_skips_library(radarr_mock, sonarr_mock, deleterr):
    """An IMDb outage must skip the library (no deletions) instead of failing open."""
    from app.modules.imdb import ImdbError

    deleterr.radarr = {"Radarr1": MagicMock()}
    deleterr.config.settings = {
        "libraries": [{"radarr": "Radarr1"}],
    }
    deleterr.media_cleaner.process_library_movies = MagicMock(
        side_effect=ImdbError("Failed to fetch IMDb list 'ls006405458'")
    )
    deleterr.run_result = MagicMock()
    failed_before = deleterr.libraries_failed
    processed_before = deleterr.libraries_processed

    deleterr.process_radarr()

    assert deleterr.libraries_failed == failed_before + 1
    assert deleterr.libraries_processed == processed_before
    deleterr.run_result.add_deleted.assert_not_called()


@patch("app.deleterr.DSonarr")
@patch("app.modules.radarr.DRadarr")
def test_process_radarr_empty_watch_data_skips_library(radarr_mock, sonarr_mock, deleterr):
    """Unusable watch data must skip the library (no deletions) instead of crashing."""
    from app.media_cleaner import WatchDataError

    # Arrange
    deleterr.radarr = {"Radarr1": MagicMock()}
    deleterr.config.settings = {
        "libraries": [{"radarr": "Radarr1"}],
    }
    deleterr.media_cleaner.process_library_movies = MagicMock(
        side_effect=WatchDataError("No watch history returned for library 'Movies'")
    )
    deleterr.run_result = MagicMock()
    failed_before = deleterr.libraries_failed
    processed_before = deleterr.libraries_processed

    # Act - must not raise
    deleterr.process_radarr()

    # Assert - library counted as failed, nothing deleted
    assert deleterr.libraries_failed == failed_before + 1
    assert deleterr.libraries_processed == processed_before
    deleterr.run_result.add_deleted.assert_not_called()


@patch("app.deleterr.DSonarr")
@patch("app.modules.radarr.DRadarr")
def test_process_sonarr(radarr_mock, sonarr_mock, deleterr):
    # Arrange
    deleterr.sonarr = {
        "Sonarr1": MagicMock(
            get_series=MagicMock(return_value=[{"title": "Test Show"}])
        ),
    }
    deleterr.config.settings = {
        "libraries": [{"sonarr": "Sonarr1"}],
    }
    # Return 3-tuple (saved_space, deleted_items, preview_candidates)
    deleterr.media_cleaner.process_library = MagicMock(return_value=(1000, [{"title": "Test Show"}], []))

    # Act
    deleterr.process_sonarr()

    # Assert
    deleterr.media_cleaner.process_library.assert_called_once_with(
        {"sonarr": "Sonarr1"},
        deleterr.sonarr["Sonarr1"],
        [{"title": "Test Show"}],
    )


@pytest.mark.parametrize("media", ["radarr", "sonarr"])
def test_tautulli_api_error_skips_library_and_logs(media, deleterr):
    """An invalid Tautulli response must be logged and skip the library (fail safe)."""
    from app.modules.tautulli import TautulliApiError

    error = TautulliApiError("Tautulli returned an invalid history response")
    if media == "radarr":
        deleterr.radarr = {"Radarr1": MagicMock()}
        deleterr.sonarr = {}
        deleterr.config.settings = {"libraries": [{"name": "Movies", "radarr": "Radarr1"}]}
        deleterr.media_cleaner.process_library_movies = MagicMock(side_effect=error)
    else:
        deleterr.sonarr = {"Sonarr1": MagicMock(get_series=MagicMock(return_value=[]))}
        deleterr.radarr = {}
        deleterr.config.settings = {"libraries": [{"name": "TV", "sonarr": "Sonarr1"}]}
        deleterr.media_cleaner.process_library = MagicMock(side_effect=error)
    deleterr.run_result = MagicMock()
    failed_before = deleterr.libraries_failed
    processed_before = deleterr.libraries_processed

    with patch("app.deleterr.logger.error") as mock_error:
        getattr(deleterr, f"process_{media}")()

    assert deleterr.libraries_failed == failed_before + 1
    assert deleterr.libraries_processed == processed_before
    deleterr.run_result.add_deleted.assert_not_called()
    logged = " ".join(str(c.args[0]) for c in mock_error.call_args_list)
    assert "Skipping library" in logged
    assert "invalid history response" in logged


class TestLookupSonarrShow:
    """Tests for Deleterr._lookup_sonarr_show."""

    def test_tvdb_lookup_returns_first_series_from_list(self, deleterr):
        """TVDB lookup returns a list; the first series dict is returned."""
        deleterr.media_server.get_guids = MagicMock(
            return_value={"tvdb_id": 12345, "imdb_id": "tt0000001"}
        )
        series = {"id": 1, "title": "Test Show", "tvdbId": 12345}
        sonarr_instance = MagicMock(
            get_series_by_tvdb=MagicMock(return_value=[series])
        )

        result = deleterr._lookup_sonarr_show(MagicMock(title="Test Show"), sonarr_instance)

        assert result == series
        sonarr_instance.get_series_by_tvdb.assert_called_once_with(12345)
        sonarr_instance.get_series.assert_not_called()

    def test_tvdb_lookup_handles_single_dict_response(self, deleterr):
        """A single dict response from the TVDB lookup is returned as-is."""
        deleterr.media_server.get_guids = MagicMock(return_value={"tvdb_id": 12345})
        series = {"id": 1, "title": "Test Show", "tvdbId": 12345}
        sonarr_instance = MagicMock(
            get_series_by_tvdb=MagicMock(return_value=series)
        )

        result = deleterr._lookup_sonarr_show(MagicMock(title="Test Show"), sonarr_instance)

        assert result == series

    def test_tvdb_lookup_empty_falls_back_to_imdb(self, deleterr):
        """An empty TVDB result falls through to the IMDB scan."""
        deleterr.media_server.get_guids = MagicMock(
            return_value={"tvdb_id": 12345, "imdb_id": "tt0000001"}
        )
        series = {"id": 2, "title": "Test Show", "imdbId": "tt0000001"}
        sonarr_instance = MagicMock(
            get_series_by_tvdb=MagicMock(return_value=[]),
            get_series=MagicMock(return_value=[{"id": 9, "imdbId": "tt9999999"}, series]),
        )

        result = deleterr._lookup_sonarr_show(MagicMock(title="Test Show"), sonarr_instance)

        assert result == series
        sonarr_instance.get_series_by_tvdb.assert_called_once_with(12345)
        sonarr_instance.get_series.assert_called_once_with()

    def test_returns_none_when_not_found(self, deleterr):
        """None is returned when neither TVDB nor IMDB lookups match."""
        deleterr.media_server.get_guids = MagicMock(
            return_value={"tvdb_id": 12345, "imdb_id": "tt0000001"}
        )
        sonarr_instance = MagicMock(
            get_series_by_tvdb=MagicMock(return_value=[]),
            get_series=MagicMock(return_value=[]),
        )

        result = deleterr._lookup_sonarr_show(MagicMock(title="Test Show"), sonarr_instance)

        assert result is None


class TestInstanceLock:
    """Tests for single-instance lock functionality."""

    def test_acquire_lock_returns_true_on_windows(self):
        """On Windows, lock is skipped and always returns True."""
        with patch.object(sys, "platform", "win32"):
            # Reset the global lock handle
            import app.deleterr
            app.deleterr._lock_file_handle = None
            assert acquire_instance_lock() is True

    @pytest.mark.skipif(sys.platform == "win32", reason="fcntl not available on Windows")
    def test_acquire_lock_succeeds_when_no_other_instance(self, tmp_path):
        """Lock acquisition succeeds when no other instance holds it."""
        import app.deleterr

        # Use a temp file for testing
        lock_file = tmp_path / ".deleterr.lock"
        original_lock_file = app.deleterr.LOCK_FILE
        app.deleterr.LOCK_FILE = str(lock_file)
        app.deleterr._lock_file_handle = None

        try:
            assert acquire_instance_lock() is True
            assert lock_file.exists()
        finally:
            release_instance_lock()
            app.deleterr.LOCK_FILE = original_lock_file

    @pytest.mark.skipif(sys.platform == "win32", reason="fcntl not available on Windows")
    def test_acquire_lock_fails_when_already_locked(self, tmp_path):
        """Lock acquisition fails when another instance holds the lock."""
        import fcntl
        import app.deleterr

        lock_file = tmp_path / ".deleterr.lock"
        original_lock_file = app.deleterr.LOCK_FILE
        app.deleterr.LOCK_FILE = str(lock_file)
        app.deleterr._lock_file_handle = None

        try:
            # Simulate another instance holding the lock
            with open(lock_file, "w") as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                f.write("12345")
                f.flush()

                # Now try to acquire from "our" instance
                assert acquire_instance_lock() is False
        finally:
            app.deleterr.LOCK_FILE = original_lock_file
            app.deleterr._lock_file_handle = None


@patch("app.deleterr.DSonarr")
@patch("app.modules.radarr.DRadarr")
def test_process_sonarr_unresolvable_plex_history_skips_library(radarr_mock, sonarr_mock, deleterr):
    """Unmappable Plex episode plays must skip the library, not delete (#317)."""
    from app.modules.plex_watch_provider import PlexWatchHistoryError

    deleterr.sonarr = {"Sonarr1": MagicMock(get_series=MagicMock(return_value=[]))}
    deleterr.config.settings = {"libraries": [{"name": "TV", "sonarr": "Sonarr1"}]}
    deleterr.media_cleaner.process_library = MagicMock(side_effect=PlexWatchHistoryError("x"))
    deleterr.run_result = MagicMock()
    failed_before = deleterr.libraries_failed

    deleterr.process_sonarr()

    assert deleterr.libraries_failed == failed_before + 1
    deleterr.run_result.add_deleted.assert_not_called()


@pytest.mark.parametrize("media", ["radarr", "sonarr"])
@pytest.mark.parametrize("error_type", [Timeout, RequestsConnectionError, HTTPError, RuntimeError])
def test_service_error_does_not_starve_later_libraries(media, error_type, deleterr):
    instance = MagicMock(get_series=MagicMock(return_value=[]))
    setattr(deleterr, media, {"instance": instance})
    first = {"name": "Unavailable", media: "instance"}
    second = {"name": "Working", media: "instance"}
    deleterr.config.settings = {"libraries": [first, second]}
    cleaner = (
        deleterr.media_cleaner.process_library_movies
        if media == "radarr" else deleterr.media_cleaner.process_library
    )
    cleaner.side_effect = [error_type("Service unavailable"), (0, [], [])]
    before_failed = deleterr.libraries_failed
    before_processed = deleterr.libraries_processed

    getattr(deleterr, f"process_{media}")()

    assert cleaner.call_count == 2
    assert cleaner.call_args_list[-1].args[0] == second
    assert deleterr.libraries_failed == before_failed + 1
    assert deleterr.libraries_processed == before_processed + 1
    assert deleterr.library_failures[-1][0] == "Unavailable"


def test_sonarr_fetch_failure_marks_affected_libraries_and_continues(deleterr):
    bad = MagicMock(get_series=MagicMock(side_effect=TimeoutError("Unavailable")))
    good = MagicMock(get_series=MagicMock(return_value=[{"id": 42}]))
    deleterr.sonarr = {"bad": bad, "good": good}
    deleterr.config.settings = {"libraries": [
        {"name": "Bad 1", "sonarr": "bad"},
        {"name": "Bad 2", "sonarr": "bad"},
        {"name": "Good", "sonarr": "good"},
    ]}
    deleterr.media_cleaner.process_library.return_value = (0, [], [])
    before_failed = deleterr.libraries_failed
    before_processed = deleterr.libraries_processed

    deleterr.process_sonarr()

    assert deleterr.libraries_failed == before_failed + 2
    assert deleterr.libraries_processed == before_processed + 1
    bad.get_series.assert_called_once_with()
    good.get_series.assert_called_once_with()
    deleterr.media_cleaner.process_library.assert_called_once_with(
        deleterr.config.settings["libraries"][2], good, [{"id": 42}]
    )


def test_run_still_summarizes_and_notifies_after_library_service_failures():
    config = MagicMock()
    config.settings = {
        "dry_run": True,
        "plex": {"url": "http://plex.invalid", "token": "test-token"},
        "radarr": [{"name": "movies", "url": "http://radarr.invalid", "api_key": "test-key"}],
        "sonarr": [{"name": "shows", "url": "http://sonarr.invalid", "api_key": "test-key"}],
        "libraries": [
            {"name": "Failed movies", "radarr": "movies"},
            {"name": "Working shows", "sonarr": "shows"},
        ],
    }
    cleaner = MagicMock()
    cleaner.process_library_movies.side_effect = TimeoutError("Service unavailable")
    cleaner.process_library.return_value = (0, [], [])
    with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
         patch("app.deleterr.PlexMediaServer"), \
         patch("app.deleterr.StateManager"), \
         patch("app.deleterr.DRadarr"), \
         patch("app.deleterr.DSonarr") as sonarr, \
         patch("app.deleterr.NotificationManager") as manager, \
         patch.object(Deleterr, "_log_run_summary") as summary:
        sonarr.return_value.get_series.return_value = []
        manager.return_value.is_enabled.return_value = True
        result = Deleterr(config)

    assert result.libraries_failed == 1
    assert result.libraries_processed == 1
    assert result.run_result.end_time is not None
    summary.assert_called_once_with()
    manager.return_value.send_run_summary.assert_called_once_with(result.run_result)
    assert result.run_result.failed_libraries[0].name == "Failed movies"


@pytest.mark.parametrize("config_error", [False, True])
def test_only_all_configuration_failures_are_fatal(config_error, deleterr):
    from app.media_cleaner import ConfigurationError

    deleterr.config.settings = {}
    error = ConfigurationError("Invalid sort field") if config_error else Timeout("Service unavailable")
    deleterr._handle_library_failure("Movies", error)
    assert deleterr.has_fatal_errors() is config_error
    if config_error:
        deleterr._handle_library_failure("Shows", Timeout("Service unavailable"))
        assert deleterr.has_fatal_errors() is False


def test_all_failed_run_bypasses_empty_summary_notification_filters(deleterr):
    from app.modules.notifications import NotificationManager, RunResult

    deleterr.config.settings = {"notifications": {
        "enabled": False, "notify_on_dry_run": False,
        "min_deletions_to_notify": 999, "include_preview": False,
    }}
    deleterr.run_result = RunResult(is_dry_run=True)
    deleterr._handle_library_failure("Movies", Timeout("Service unavailable"))
    manager = NotificationManager(deleterr.config)
    provider = MagicMock()
    provider.send.return_value = True
    manager.providers = [provider]
    deleterr.notifications = manager

    deleterr._send_notification()

    provider.send.assert_called_once()
    sent = provider.send.call_args.args[0]
    assert [failure.name for failure in sent.failed_libraries] == ["Movies"]
    assert sent.deleted_items == []
    assert deleterr.notification_sent is True


def test_all_transient_failures_do_not_block_scheduler_startup(deleterr):
    from app.scheduler import DeleterrScheduler

    deleterr.config.settings = {"dry_run": True, "scheduler": {
        "schedule": "weekly", "run_on_startup": True,
    }}
    deleterr._handle_library_failure("Movies", Timeout("Service unavailable"))
    with patch("app.scheduler.BlockingScheduler"), \
         patch("app.scheduler.hang_on_error") as hang, \
         patch("app.deleterr.Deleterr", return_value=deleterr):
        scheduler = DeleterrScheduler(deleterr.config)
        scheduler._record_last_run = MagicMock()
        scheduler.start()

    hang.assert_not_called()
    scheduler.scheduler.start.assert_called_once_with()
    assert scheduler._record_last_run.call_args.args[0] == "failed"


def test_fatal_run_does_not_duplicate_an_already_sent_failure_summary(deleterr):
    from app.media_cleaner import ConfigurationError
    from app.scheduler import DeleterrScheduler

    deleterr.config.settings = {"scheduler": {"schedule": "weekly"}}
    deleterr._handle_library_failure("Movies", ConfigurationError("Invalid sort field"))
    deleterr.notification_sent = True
    with patch("app.scheduler.BlockingScheduler"), \
         patch("app.deleterr.Deleterr", return_value=deleterr):
        scheduler = DeleterrScheduler(deleterr.config)
        scheduler._record_last_run = MagicMock()
        scheduler._notify_failure = MagicMock()
        assert scheduler._run_deleterr() is False
    scheduler._notify_failure.assert_not_called()


@pytest.mark.parametrize("media", ["radarr", "sonarr"])
def test_late_service_failure_preserves_deletions_without_counting_success(media, deleterr):
    instance = MagicMock(get_series=MagicMock(return_value=[]))
    setattr(deleterr, media, {"instance": instance})
    deleterr.config.settings = {"libraries": [{
        "name": "Late failure", media: "instance", "leaving_soon": {"duration": "1d"},
    }]}
    deleted = {"title": "Already deleted", "year": 2000, "sizeOnDisk": 100}
    deleterr._process_death_row = MagicMock(return_value=(100, [deleted], [], [], [], []))
    deleterr._process_library_leaving_soon = MagicMock(side_effect=Timeout("Tagging unavailable"))
    before = deleterr.libraries_processed
    failed_before = deleterr.libraries_failed

    getattr(deleterr, f"process_{media}")()

    assert deleterr.libraries_processed == before
    assert deleterr.libraries_failed == failed_before + 1
    assert deleterr.run_result.deleted_items[-1].title == "Already deleted"


@pytest.mark.parametrize("media", ["radarr", "sonarr"])
def test_failure_between_deletions_keeps_confirmed_results_and_is_retryable(media, deleterr):
    from app.media_cleaner import PartialDeletionError

    setattr(deleterr, media, {"instance": MagicMock(get_series=MagicMock(return_value=[]))})
    deleterr.config.settings = {"libraries": [{"name": "Partial failure", media: "instance"}]}
    deleted = {"title": "Confirmed", "sizeOnDisk": 100, "statistics": {"sizeOnDisk": 100}}
    method = "process_library_movies" if media == "radarr" else "process_library"
    getattr(deleterr.media_cleaner, method).side_effect = PartialDeletionError(Timeout("Unavailable"), 100, [deleted])
    before = deleterr.libraries_processed
    with patch("app.deleterr.logger.log_freed_space") as freed:
        getattr(deleterr, f"process_{media}")()
    assert deleterr.libraries_processed == before
    assert deleterr.run_result.deleted_items[-1].title == "Confirmed"
    assert deleterr.library_failures[-1] == ("Partial failure", "Unavailable")
    assert not deleterr.has_fatal_errors()
    assert freed.call_args.args[0] == 100


def test_all_configuration_failures_keep_the_failed_webhook_event(deleterr):
    from app.media_cleaner import ConfigurationError
    from app.modules.notifications import NotificationManager, RunResult

    deleterr.config.settings = {"notifications": {
        "enabled": True, "notify_on_dry_run": False, "min_deletions_to_notify": 999,
        "webhook": {"url": "https://webhook.invalid/test"},
    }}
    deleterr.run_result = RunResult(is_dry_run=True)
    deleterr.notifications = NotificationManager(deleterr.config)
    deleterr._handle_library_failure("Movies", ConfigurationError("Invalid sort field"))
    with patch("app.modules.notifications.providers.webhook.requests.request") as request:
        deleterr._send_notification()
    request.assert_called_once()
    payload = request.call_args.kwargs["json"]
    assert payload["type"] == "deleterr_run_failed"
    assert "Movies: Invalid sort field" in payload["error"]
    assert deleterr.notification_sent is True


def test_leaving_soon_failure_does_not_duplicate_recorded_moves(deleterr):
    deleterr.radarr = {"Radarr": MagicMock()}
    deleterr.config.settings = {"libraries": [{
        "name": "Movies",
        "radarr": "Radarr",
        "action_mode": "move",
        "move": {"root_folder": "/data/archive/movies"},
        "leaving_soon": {"duration": "1d"},
    }]}
    moved = {"title": "Movie A", "year": 2020, "sizeOnDisk": 1000}
    deleterr._process_death_row = MagicMock(return_value=(1000, [moved], [], [], [], []))
    deleterr.media_cleaner.last_moved = [moved]
    deleterr.media_cleaner.last_archive_deleted = []
    deleterr._process_library_leaving_soon = MagicMock(side_effect=Timeout("Tagging unavailable"))

    deleterr.process_radarr()

    assert [item.title for item in deleterr.run_result.moved_items] == ["Movie A"]
    assert deleterr.run_result.moved_items[0].size_bytes == 1000


def test_archive_refresh_failure_keeps_completed_archive_deletions(deleterr):
    deleterr.radarr = {"Radarr": MagicMock()}
    library = {
        "name": "Movies",
        "radarr": "Radarr",
        "action_mode": "move",
        "move": {"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        "leaving_soon": {"duration": "1d"},
    }
    deleterr.config.settings = {"libraries": [library]}
    archived = {"title": "Movie B", "year": 2019, "sizeOnDisk": 2000}
    deleterr._process_death_row = MagicMock(side_effect=[
        (0, [], [], [], [], []),
        (2000, [archived], [], [], [], []),
    ])
    deleterr.media_cleaner.last_moved = []
    deleterr.media_cleaner.last_archive_deleted = []
    deleterr._process_library_leaving_soon = MagicMock(side_effect=Timeout("Tagging unavailable"))

    deleterr.process_radarr()

    assert [item.title for item in deleterr.run_result.deleted_items] == ["Movie B"]
    assert deleterr.run_result.deleted_items[0].size_bytes == 2000


def test_recovery_keeps_the_same_title_from_another_instance(deleterr):
    from app.modules.notifications.models import DeletedItem, RunResult

    deleterr.run_result = RunResult()
    deleterr.run_result.add_moved(DeletedItem(
        title="Movie A", year=2020, media_type="movie", size_bytes=1000,
        library_name="Movies", instance_name="Radarr",
    ))
    deleterr.media_cleaner.last_moved = [
        {"title": "Movie A", "year": 2020, "sizeOnDisk": 1000},
    ]
    deleterr.media_cleaner.last_archive_deleted = []
    library = {
        "name": "Movies",
        "radarr": "Other",
        "action_mode": "move",
        "move": {"root_folder": "/data/archive/movies"},
    }

    deleterr._record_partial_library_result(
        library, Timeout("Tagging unavailable"), "Movies", "Other", "movie"
    )

    assert [(item.instance_name, item.title) for item in deleterr.run_result.moved_items] == [
        ("Radarr", "Movie A"),
        ("Other", "Movie A"),
    ]
