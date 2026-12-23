"""action_mode 'move' sends media to an archive root folder through Radarr and Sonarr (#350)."""

from datetime import datetime, timedelta
from io import StringIO
from unittest.mock import MagicMock, call, patch

import pytest

from app.config import Config, load_yaml
from app.validate import check_rules, check_schema
from app.media_cleaner import (
    MediaCleaner,
    PartialDeletionError,
    archive_delete_library,
    item_in_root_folder,
    item_move_unfinished,
    library_root_folder,
    moves_to_archive,
)
from app.modules.notifications.manager import NotificationManager
from app.modules.notifications.providers.discord import DiscordProvider
from app.modules.notifications.providers.slack import SlackProvider
from app.modules.notifications.providers.telegram import TelegramProvider
from app.modules.notifications.providers.webhook import WebhookProvider
from app.modules.notifications.models import DeletedItem, RunResult
from app.modules.radarr import DRadarr
from app.modules.sonarr import DSonarr
from app.on_demand import OnDemandCleaner
from app.report import DryRunReport
from app.utils import path_is_under

MOVIE = {
    "id": 101,
    "title": "Movie A",
    "year": 2020,
    "tmdbId": 550,
    "path": "/data/movies/Movie A",
    "sizeOnDisk": 1000,
    "movieFileId": 501,
}

ARCHIVED_MOVIE = {
    **MOVIE,
    "path": "/data/archive/movies/Movie A",
    "movieFile": {"path": "/data/archive/movies/Movie A/Movie A.mkv"},
}

SHOW = {
    "id": 201,
    "title": "Show A",
    "year": 2020,
    "tvdbId": 81189,
    "path": "/data/tv/Show A",
    "statistics": {"sizeOnDisk": 5000, "episodeFileCount": 2},
}

ARCHIVED_SHOW = {**SHOW, "path": "/data/archive/tv/Show A"}


def _movie_library(**extra):
    return {
        "name": "Movies",
        "radarr": "Radarr",
        "action_mode": "move",
        "move": {"root_folder": "/data/archive/movies"},
        **extra,
    }


def _completed_radarr_move(radarr, movie_id=101):
    radarr.get_commands.return_value = [{
        "id": 1,
        "name": "BulkMoveMovie",
        "status": "completed",
        "body": {"movies": [{"movieId": movie_id}]},
    }]
    return radarr


def _show_library(**extra):
    return {
        "name": "TV Shows",
        "sonarr": "Sonarr",
        "action_mode": "move",
        "move": {"root_folder": "/data/archive/tv"},
        **extra,
    }


@pytest.fixture(autouse=True)
def mock_plex_server():
    with patch("app.media_cleaner.PlexServer", return_value=MagicMock()), \
         patch("app.modules.plex_watch_provider.PlexServer", return_value=MagicMock()):
        yield


@pytest.fixture
def config():
    return MagicMock(
        settings={
            "dry_run": False,
            "plex": {"url": "http://localhost:32400", "token": "TOKEN"},
            "tautulli": {"url": "http://localhost:8181", "api_key": "KEY"},
            "radarr": [],
            "sonarr": [],
            "libraries": [],
        }
    )


@pytest.fixture
def cleaner(config):
    media_cleaner = MediaCleaner(config)
    media_cleaner.seerr = MagicMock()
    media_cleaner.get_plex_library = MagicMock(return_value=MagicMock())
    return media_cleaner


def test_path_match_is_segment_accurate():
    assert path_is_under("/data/archive/movies/Movie A", "/data/archive/movies")
    assert not path_is_under("/data/archive/movies2/Movie A", "/data/archive/movies")
    assert item_in_root_folder(ARCHIVED_MOVIE, "/data/archive/movies")
    assert not item_in_root_folder(MOVIE, "/data/archive/movies")
    assert path_is_under(r"D:\Archive\Movie A", r"D:\Archive")
    assert path_is_under(r"d:\archive\Movie A", r"D:\Archive")
    assert not path_is_under(r"D:\Archive2\Movie A", r"D:\Archive")
    assert path_is_under(r"\\nas\media\Archive\Movie A", r"\\nas\media\Archive")


def test_radarr_move_uses_the_movie_editor():
    radarr = DRadarr.__new__(DRadarr)
    radarr.instance = MagicMock()

    radarr.move_movie(101, "/data/archive/movies")

    radarr.instance.http_utils.request.assert_called_once_with(
        "movie/editor",
        method="PUT",
        json_data={
            "movieIds": [101],
            "rootFolderPath": "/data/archive/movies",
            "moveFiles": True,
        },
    )


def test_sonarr_move_uses_the_series_editor():
    sonarr = DSonarr.__new__(DSonarr)
    sonarr.instance = MagicMock()

    sonarr.move_series(201, "/data/archive/tv")

    sonarr.instance.series.bulk_update.assert_called_once_with({
        "seriesIds": [201],
        "rootFolderPath": "/data/archive/tv",
        "moveFiles": True,
    })


class TestMove:
    def test_movie_is_moved_and_space_counts_after_the_move_finishes(self, cleaner):
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE

        freed = cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)

        assert freed == 1000
        radarr.move_movie.assert_called_once_with(101, "/data/archive/movies")
        radarr.del_movie.assert_not_called()
        cleaner.seerr.mark_as_deleted.assert_not_called()
        assert (radarr, 101) in cleaner.files_moved

    def test_show_is_moved_through_sonarr(self, cleaner):
        sonarr = MagicMock()
        sonarr.get_series_by_id.return_value = ARCHIVED_SHOW

        freed = cleaner.process_show(_show_library(), sonarr, dict(SHOW), 1, 10)

        assert freed == 5000
        sonarr.move_series.assert_called_once_with(201, "/data/archive/tv")
        sonarr.del_series.assert_not_called()

    def test_unfinished_move_is_not_counted(self, cleaner):
        radarr = MagicMock()
        radarr.get_movie_by_id.return_value = MOVIE

        with patch("app.media_cleaner.MOVE_TIMEOUT_SECONDS", 0), patch("app.media_cleaner.time.sleep"):
            freed = cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)

        assert freed is None
        assert (radarr, 101) not in cleaner.files_moved

    def test_radarr_path_update_is_not_enough_while_the_move_runs(self, cleaner):
        radarr = MagicMock()
        radarr.get_movie_by_id.return_value = {
            **MOVIE,
            "path": "/data/archive/movies/Movie A",
            "movieFile": {"path": "/data/movies/Movie A/Movie A.mkv"},
        }
        radarr.get_commands.return_value = [{
            "name": "BulkMoveMovie",
            "status": "started",
            "body": {"movies": [{"movieId": 101}]},
        }]

        with patch("app.media_cleaner.MOVE_TIMEOUT_SECONDS", 0), patch("app.media_cleaner.time.sleep"):
            freed = cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)

        assert freed is None
        assert (radarr, 101) not in cleaner.files_moved

    def test_radarr_move_counts_after_the_command_and_file_finish(self, cleaner):
        radarr = MagicMock()
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        radarr.get_commands.return_value = [{
            "name": "BulkMoveMovie",
            "status": "completed",
            "body": {"movies": [{"movieId": 101}]},
        }]

        freed = cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)

        assert freed == 1000
        assert (radarr, 101) in cleaner.files_moved

    def test_dry_run_does_not_move(self, cleaner, config):
        config.settings["dry_run"] = True
        radarr = MagicMock()

        freed = cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)

        assert freed == 1000
        radarr.move_movie.assert_not_called()

    def test_item_already_in_the_archive_is_not_moved_again(self, cleaner):
        library = _movie_library()
        plex_library = MagicMock()
        plex_library.all.return_value = []
        plex_item = MagicMock()
        plex_item.guid = "plex://movie/1"
        plex_item.guids = []
        plex_item.title = "Movie A"
        plex_item.year = 2020

        with patch.object(cleaner, "_find_plex_item", return_value=plex_item), \
             patch("app.media_cleaner.find_watched_data", return_value=None), \
             patch("app.media_cleaner.sort_media", return_value=[ARCHIVED_MOVIE]):
            candidates = list(cleaner.process_library_rules(
                library, plex_library, [ARCHIVED_MOVIE], {}, {},
                radarr_instance=MagicMock(get_commands=MagicMock(return_value=[])),
            ))

        assert candidates == []

    def test_second_library_only_sees_items_in_its_root_folder(self, cleaner):
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "action_mode": "delete",
            "root_folder": "/data/archive/movies",
        }
        plex_library = MagicMock()
        plex_library.all.return_value = []
        plex_item = MagicMock()

        with patch.object(cleaner, "_find_plex_item", return_value=plex_item), \
             patch("app.media_cleaner.find_watched_data", return_value=None), \
             patch("app.media_cleaner.sort_media", return_value=[MOVIE, ARCHIVED_MOVIE]):
            candidates = list(cleaner.process_library_rules(
                library, plex_library, [MOVIE, ARCHIVED_MOVIE], {}, {},
                radarr_instance=MagicMock(get_commands=MagicMock(return_value=[])),
            ))

        assert [item["path"] for item in candidates] == [ARCHIVED_MOVIE["path"]]

    def test_plex_is_scanned_after_a_successful_move(self, cleaner):
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [dict(MOVIE)]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library
        cleaner.get_trakt_items = MagicMock(return_value={})
        cleaner.get_mdblist_items = MagicMock(return_value={})
        cleaner.get_imdb_items = MagicMock(return_value={})
        cleaner.get_movie_activity = MagicMock(return_value={})
        cleaner.guard_empty_watch_activity = MagicMock()
        cleaner.process_library_rules = MagicMock(return_value=[dict(MOVIE)])

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            space, moved, _preview = cleaner.process_library_movies(_movie_library(), radarr)

        assert space == 1000
        assert [item["title"] for item in moved] == ["Movie A"]
        plex_library.update.assert_called_once()

    def test_archive_second_stage_deletes_items_already_in_the_root_folder(self, cleaner):
        library = _movie_library(move={
            "root_folder": "/data/archive/movies",
            "last_watched_threshold": 365,
        })
        archive = archive_delete_library(library)

        assert archive["action_mode"] == "delete"
        assert archive["root_folder"] == "/data/archive/movies"
        assert archive["last_watched_threshold"] == 365
        assert "move" not in archive

    def test_archive_stage_keeps_leaving_soon(self):
        library = _movie_library(
            leaving_soon={"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        )
        archive = archive_delete_library(library)

        assert archive["leaving_soon"]["duration"] == "7d"
        assert archive["id"] == "Movies::radarr=Radarr-archive"
        assert archive["action_mode"] == "delete"

    def test_archive_deletes_wait_through_leaving_soon(self, cleaner, config):
        from app.deleterr import Deleterr

        deleterr = object.__new__(Deleterr)
        deleterr.config = config
        deleterr.media_cleaner = cleaner
        deleterr._process_death_row = MagicMock(return_value=(0, [], [], [], [], []))
        deleterr._process_library_leaving_soon = MagicMock()
        cleaner.process_library_movies = MagicMock()
        library = _movie_library(
            leaving_soon={"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        )

        moved, deleted, _space, archive_refresh, _archive_preview = deleterr._after_death_row_archive(
            library, MagicMock(), "movie", 1000, [dict(MOVIE)]
        )

        assert [item["title"] for item in moved] == ["Movie A"]
        assert deleted == []
        cleaner.process_library_movies.assert_not_called()
        archive = deleterr._process_death_row.call_args.args[0]
        assert archive["action_mode"] == "delete"
        assert archive["leaving_soon"]["duration"] == "7d"
        deleterr._process_library_leaving_soon.assert_not_called()
        deleterr._refresh_archive_leaving_soon(archive_refresh)
        deleterr._process_library_leaving_soon.assert_called_once()

    def test_archive_stage_uses_the_remaining_action_budget(self, cleaner):
        library = _movie_library(
            max_actions_per_run=1,
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        )
        seen = {}

        def process_archive(archive):
            seen["archive"] = archive
            return 0, [], []

        cleaner._with_archive_delete(library, 1000, [dict(MOVIE)], [], process_archive)

        assert seen["archive"]["_no_actions"] is True

        library["max_actions_per_run"] = 3
        cleaner._with_archive_delete(library, 1000, [dict(MOVIE)], [], process_archive)
        assert seen["archive"]["max_actions_per_run"] == 2
        assert seen["archive"]["_prior_actions"] == 1
        assert "_no_actions" not in seen["archive"]

    def test_archive_collection_is_not_oversized_after_a_prior_move(self, cleaner):
        movie_b = {**ARCHIVED_MOVIE, "id": 102, "title": "Movie B", "path": "/data/archive/movies/Movie B"}
        movie_c = {**ARCHIVED_MOVIE, "id": 103, "title": "Movie C", "path": "/data/archive/movies/Movie C"}
        archive = {
            **_movie_library(max_actions_per_run=2, keep_collections_together=True),
            "action_mode": "delete",
            "root_folder": "/data/archive/movies",
            "_archive_stage": True,
            "_prior_actions": 1,
        }
        archive.pop("move")
        cleaner.process_library_rules = MagicMock(return_value=[
            {**movie_b, "_collection_group": "saga"},
            {**movie_c, "_collection_group": "saga"},
            {**ARCHIVED_MOVIE, "_collection_group": "saga"},
        ])
        cleaner.process_movie = MagicMock(return_value=1000)

        _space, deleted, _preview = cleaner.process_movies(
            archive, MagicMock(), MagicMock(), {}, {}, 2,
        )

        assert deleted == []
        cleaner.process_movie.assert_not_called()

    def test_archive_failure_keeps_completed_moves(self, cleaner):
        library = _movie_library(
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        )

        def process_archive(_archive):
            raise RuntimeError("archive unavailable")

        with pytest.raises(RuntimeError, match="archive unavailable"):
            cleaner._with_archive_delete(library, 1000, [dict(MOVIE)], [], process_archive)

        assert [item["title"] for item in cleaner.last_moved] == ["Movie A"]

    def test_partial_move_failure_scans_plex_and_keeps_the_move(self, cleaner):
        movie_b = {**MOVIE, "id": 102, "title": "Movie B", "path": "/data/movies/Movie B"}
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library
        cleaner.process_library_rules = MagicMock(return_value=[dict(MOVIE), movie_b])
        cleaner.process_movie = MagicMock(side_effect=[1000, RuntimeError("radarr down")])

        with pytest.raises(PartialDeletionError) as caught:
            cleaner.process_movies(
                _movie_library(), MagicMock(), MagicMock(), {}, {}, 10,
            )

        assert caught.value.moved is True
        assert [item["title"] for item in caught.value.deleted_items] == ["Movie A"]
        plex_library.update.assert_called_once()

    def test_partial_show_move_failure_scans_plex(self, cleaner):
        show_b = {**SHOW, "id": 202, "title": "Show B", "path": "/data/tv/Show B"}
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library
        cleaner.process_library_rules = MagicMock(return_value=[dict(SHOW), show_b])
        cleaner.process_show = MagicMock(side_effect=[5000, RuntimeError("sonarr down")])

        with pytest.raises(PartialDeletionError) as caught:
            cleaner.process_shows(
                _show_library(), MagicMock(), MagicMock(), [dict(SHOW), show_b], {}, {}, 10,
            )

        assert caught.value.moved is True
        assert [item["title"] for item in caught.value.deleted_items] == ["Show A"]
        plex_library.update.assert_called_once()


class TestLeavingSoonAndFreeUp:
    def test_death_row_moves_instead_of_deleting(self, cleaner, config):
        from app.deleterr import Deleterr

        deleterr = object.__new__(Deleterr)
        deleterr.config = config
        deleterr.media_server = MagicMock()
        deleterr.media_cleaner = cleaner
        deleterr.state_manager = MagicMock()
        plex_item = MagicMock(ratingKey=1001)
        deleterr.media_server.find_item.return_value = plex_item
        deleterr._get_death_row_items = MagicMock(return_value=[plex_item])
        deleterr._get_deletion_candidates = MagicMock(return_value=[dict(MOVIE)])
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        library = {**_movie_library(), "leaving_soon": {"collection": {"name": "Leaving Soon"}}}

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _space, moved, *_rest = deleterr._process_death_row(library, radarr, "movie")

        assert [item["title"] for item in moved] == ["Movie A"]
        radarr.move_movie.assert_called_once_with(101, "/data/archive/movies")
        radarr.del_movie.assert_not_called()

    def test_death_row_reports_a_move_that_finished_after_timeout(self, cleaner, config, tmp_path):
        from app.deleterr import Deleterr
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        deleterr = object.__new__(Deleterr)
        deleterr.config = config
        deleterr.media_server = MagicMock()
        deleterr.media_cleaner = cleaner
        deleterr.state_manager = MagicMock()
        deleterr.media_server.get_library.return_value = MagicMock()
        deleterr._get_death_row_items = MagicMock(return_value=[])
        deleterr._get_deletion_candidates = MagicMock(return_value=[])
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [ARCHIVED_MOVIE]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        library = {**_movie_library(), "leaving_soon": {"collection": {"name": "Leaving Soon"}}}

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _space, moved, *_rest = deleterr._process_death_row(library, radarr, "movie")

        assert [item["title"] for item in moved] == ["Movie A"]
        radarr.move_movie.assert_not_called()

    def test_recovered_move_is_not_reported_as_saved(self, cleaner, config, tmp_path):
        from app.deleterr import Deleterr
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie", "library": "Movies"},
        )
        deleterr = object.__new__(Deleterr)
        deleterr.config = config
        deleterr.media_server = MagicMock()
        deleterr.media_cleaner = cleaner
        deleterr.state_manager = MagicMock()
        deleterr.state_manager.get_tagged_dates.return_value = {"1001": "2020-01-01T00:00:00"}
        deleterr.state_manager.resolve_tagged_dates.return_value = {"1001": "2020-01-01T00:00:00"}
        plex_item = MagicMock(ratingKey=1001, title="Movie A", year=2020)
        deleterr.media_server.get_library.return_value = MagicMock()
        deleterr.media_server.get_guids.return_value = {"tmdb_id": 550}
        deleterr._get_death_row_items = MagicMock(return_value=[plex_item])
        deleterr._get_deletion_candidates = MagicMock(return_value=[])
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [ARCHIVED_MOVIE]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        radarr.get_movie.return_value = [ARCHIVED_MOVIE]
        library = {**_movie_library(), "leaving_soon": {"collection": {"name": "Leaving Soon"}}}

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _space, moved, _preview, saved, *_rest = deleterr._process_death_row(
                library, radarr, "movie"
            )

        assert [item["title"] for item in moved] == ["Movie A"]
        assert saved == []

    def test_dry_run_report_includes_the_archive_stage_preview(self, config):
        from app.deleterr import Deleterr

        config.settings["dry_run"] = True
        config.settings["libraries"] = [_movie_library(
            leaving_soon={"collection": {"name": "Leaving Soon"}},
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        )]
        deleterr = object.__new__(Deleterr)
        deleterr.config = config
        deleterr.report = MagicMock()
        deleterr.radarr = {"Radarr": MagicMock()}
        deleterr.media_cleaner = MagicMock()
        deleterr.run_result = MagicMock()
        deleterr.libraries_processed = 0
        deleterr.libraries_failed = 0
        deleterr.library_failures = []
        deleterr._process_death_row = MagicMock(return_value=(0, [], [], [], [], []))
        deleterr._after_death_row_archive = MagicMock(
            return_value=([], [], 0, None, [dict(ARCHIVED_MOVIE)])
        )
        deleterr._process_library_leaving_soon = MagicMock()
        deleterr._record_library_actions = MagicMock()
        deleterr._refresh_archive_leaving_soon = MagicMock()

        deleterr.process_radarr()

        preview = deleterr.report.add_library.call_args.args[4]
        assert [item["title"] for item in preview] == ["Movie A"]

    def test_free_up_reports_a_finished_move_when_disks_are_already_free(self, cleaner, config, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        config.settings["libraries"] = [_movie_library()]
        config.settings["radarr"] = [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}]
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [ARCHIVED_MOVIE]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        radarr.get_disk_space.return_value = [{"path": "/data", "freeSpace": 10_000}]
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library

        with patch("app.on_demand.PlexMediaServer", return_value=MagicMock()), \
             patch("app.on_demand.MediaCleaner", return_value=cleaner), \
             patch("app.on_demand.DRadarr", return_value=radarr), \
             patch("app.on_demand.NotificationManager", return_value=MagicMock()):
            on_demand = OnDemandCleaner(config)
            on_demand.run(1000)

        assert [item.title for item in on_demand.run_result.moved_items] == ["Movie A"]
        plex_library.update.assert_called()
        radarr.move_movie.assert_not_called()

    def test_free_up_counts_space_only_after_the_move_finishes(self, cleaner, config):
        with patch("app.on_demand.PlexMediaServer", return_value=MagicMock()), \
             patch("app.on_demand.MediaCleaner", return_value=cleaner), \
             patch("app.on_demand.NotificationManager", return_value=MagicMock()):
            on_demand = OnDemandCleaner(config)
        radarr = MagicMock()
        radarr.get_movie_by_id.return_value = MOVIE
        entry = {"library": _movie_library(), "instance": radarr, "media_type": "movie", "queue": []}

        with patch("app.media_cleaner.MOVE_TIMEOUT_SECONDS", 0), patch("app.media_cleaner.time.sleep"):
            freed = on_demand._delete(entry, dict(MOVIE))

        assert freed is None
        assert on_demand.run_result.moved_items == []

        _completed_radarr_move(radarr)
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        freed = on_demand._delete(entry, dict(MOVIE))

        assert freed == 1000
        assert [item.title for item in on_demand.run_result.moved_items] == ["Movie A"]
        assert on_demand.run_result.deleted_items == []

    def test_free_up_does_not_count_a_same_disk_move(self, cleaner, config):
        with patch("app.on_demand.PlexMediaServer", return_value=MagicMock()), \
             patch("app.on_demand.MediaCleaner", return_value=cleaner), \
             patch("app.on_demand.NotificationManager", return_value=MagicMock()):
            on_demand = OnDemandCleaner(config)
        on_demand.disks_by_instance = {("radarr", "Radarr"): {"/data"}}
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        entry = {"library": _movie_library(), "instance": radarr, "media_type": "movie", "queue": []}

        freed = on_demand._delete(entry, dict(MOVIE))

        assert freed == 0
        assert [item.title for item in on_demand.run_result.moved_items] == ["Movie A"]

    def test_free_up_counts_a_move_to_another_disk(self, cleaner, config):
        with patch("app.on_demand.PlexMediaServer", return_value=MagicMock()), \
             patch("app.on_demand.MediaCleaner", return_value=cleaner), \
             patch("app.on_demand.NotificationManager", return_value=MagicMock()):
            on_demand = OnDemandCleaner(config)
        on_demand.disks_by_instance = {("radarr", "Radarr"): {"/data/movies", "/data/archive/movies"}}
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        entry = {"library": _movie_library(), "instance": radarr, "media_type": "movie", "queue": []}

        freed = on_demand._delete(entry, dict(MOVIE))

        assert freed == 1000

    def test_free_up_ignores_another_instance_disk_list(self, cleaner, config):
        with patch("app.on_demand.PlexMediaServer", return_value=MagicMock()), \
             patch("app.on_demand.MediaCleaner", return_value=cleaner), \
             patch("app.on_demand.NotificationManager", return_value=MagicMock()):
            on_demand = OnDemandCleaner(config)
        on_demand.disks_by_instance = {
            ("radarr", "Radarr"): {"/data"},
            ("radarr", "Other"): {"/data/archive/movies"},
        }
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        entry = {"library": _movie_library(), "instance": radarr, "media_type": "movie", "queue": []}

        freed = on_demand._delete(entry, dict(MOVIE))

        assert freed == 0

    def test_later_run_reports_a_move_that_finished_after_timeout(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [ARCHIVED_MOVIE]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library
        cleaner.process_library_rules = MagicMock(return_value=[])

        space, moved, _preview = cleaner.process_movies(
            _movie_library(), radarr, plex_library, {}, {}, 10,
        )

        assert space == 1000
        assert [item["title"] for item in moved] == ["Movie A"]
        plex_library.update.assert_called_once()
        assert cleaner.state_manager.get_archive_moves() == {}
        radarr.move_movie.assert_not_called()

    def test_failed_plex_scan_keeps_the_outstanding_move(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [ARCHIVED_MOVIE]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        plex_library = MagicMock()
        plex_library.update.side_effect = RuntimeError("Plex unavailable")
        cleaner.get_plex_library.return_value = plex_library
        cleaner.process_library_rules = MagicMock(return_value=[])

        space, moved, _preview = cleaner.process_movies(
            _movie_library(), radarr, plex_library, {}, {}, 10,
        )

        assert [item["title"] for item in moved] == ["Movie A"]
        assert "Radarr:movie:101" in cleaner.state_manager.get_archive_moves()

    def test_finished_move_matches_a_normalized_archive_root(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies/", "media_type": "movie"},
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        space, moved = cleaner._reconcile_pending_moves(
            _movie_library(), radarr, [ARCHIVED_MOVIE], "movie"
        )

        assert [item["title"] for item in moved] == ["Movie A"]
        assert space == 1000

    def test_scan_clears_only_this_instance_outstanding_move(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        cleaner.state_manager.remember_archive_move(
            "Other:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [ARCHIVED_MOVIE]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library
        cleaner.process_library_rules = MagicMock(return_value=[])

        cleaner.process_movies(
            _movie_library(), radarr, plex_library, {}, {}, 10,
        )

        assert set(cleaner.state_manager.get_archive_moves()) == {"Other:movie:101"}

    def test_successful_scan_does_not_clear_another_library_move(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:102",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        radarr = MagicMock()
        cleaner.files_moved.add((radarr, 101))
        cleaner.files_moved.add((radarr, 102))

        cleaner._forget_recorded_archive_moves(
            _movie_library(), "movie", radarr, [{**ARCHIVED_MOVIE, "id": 102, "title": "Movie B"}]
        )

        assert set(cleaner.state_manager.get_archive_moves()) == {"Radarr:movie:101"}

    def test_disk_gate_still_reports_a_finished_outstanding_move(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [ARCHIVED_MOVIE]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=False):
            space, moved, _preview = cleaner.process_library_movies(_movie_library(), radarr)

        assert space == 1000
        assert [item["title"] for item in moved] == ["Movie A"]
        plex_library.update.assert_called_once()
        assert cleaner.state_manager.get_archive_moves() == {}
        radarr.move_movie.assert_not_called()

    def test_free_up_clears_the_outstanding_move_after_a_scan(self, cleaner, config, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        with patch("app.on_demand.PlexMediaServer", return_value=MagicMock()), \
             patch("app.on_demand.MediaCleaner", return_value=cleaner), \
             patch("app.on_demand.NotificationManager", return_value=MagicMock()):
            on_demand = OnDemandCleaner(config)
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        entry = {"library": _movie_library(), "instance": radarr, "media_type": "movie", "queue": []}

        freed = on_demand._delete(entry, dict(MOVIE))

        assert freed == 1000
        assert cleaner.state_manager.get_archive_moves() == {}

    def test_absent_radarr_command_does_not_confirm_a_finished_move(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        radarr = MagicMock()
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        radarr.get_commands.return_value = []

        space, moved = cleaner._reconcile_pending_moves(
            _movie_library(), radarr, [ARCHIVED_MOVIE], "movie"
        )

        assert space == 0
        assert moved == []
        assert "Radarr:movie:101" in cleaner.state_manager.get_archive_moves()

    def test_recovery_refreshes_the_movie_before_confirming(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = MOVIE

        space, moved = cleaner._reconcile_pending_moves(
            _movie_library(), radarr, [ARCHIVED_MOVIE], "movie"
        )

        assert space == 0
        assert moved == []
        radarr.get_movie_by_id.assert_called_with(101)
        assert "Radarr:movie:101" in cleaner.state_manager.get_archive_moves()

    def test_scan_clears_a_move_whose_instance_name_contains_a_colon(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr: Movies:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie", "library": "Movies"},
        )
        radarr = MagicMock()
        cleaner.files_moved.add((radarr, 101))
        library = _movie_library(radarr="Radarr: Movies")

        cleaner._forget_recorded_archive_moves(
            library, "movie", radarr, [ARCHIVED_MOVIE]
        )

        assert cleaner.state_manager.get_archive_moves() == {}

    def test_recovery_does_not_claim_another_library_move(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {
                "root_folder": "/data/archive/movies",
                "media_type": "movie",
                "library": "Kids",
            },
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE

        space, moved = cleaner._reconcile_pending_moves(
            _movie_library(), radarr, [ARCHIVED_MOVIE], "movie"
        )

        assert space == 0
        assert moved == []
        assert "Radarr:movie:101" in cleaner.state_manager.get_archive_moves()

    def test_running_move_recovery_does_not_claim_another_library_move(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {
                "root_folder": "/data/archive/movies",
                "media_type": "movie",
                "library": "Kids",
            },
        )
        pending = {
            **MOVIE,
            "path": "/data/archive/movies/Movie A",
            "movieFile": {"path": "/data/movies/Movie A/Movie A.mkv"},
        }
        radarr = MagicMock()
        radarr.get_commands.return_value = [{
            "id": 3,
            "name": "BulkMoveMovie",
            "status": "started",
            "body": {
                "movies": [{"movieId": 101}],
                "destinationRootFolder": "/data/archive/movies",
            },
        }]

        with patch("app.media_cleaner.time.sleep") as slept:
            space, moved = cleaner._reconcile_pending_moves(
                _movie_library(), radarr, [pending], "movie"
            )

        assert space == 0
        assert moved == []
        slept.assert_not_called()
        radarr.get_movie_by_id.assert_not_called()
        assert "Radarr:movie:101" in cleaner.state_manager.get_archive_moves()

    def test_recovery_does_not_claim_another_series_type_move(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        anime = _show_library(series_type="anime")
        cleaner.state_manager.remember_archive_move(
            "Sonarr:show:201",
            {
                "root_folder": "/data/archive/tv",
                "media_type": "show",
                "library": "TV Shows",
                "rule": "TV Shows::sonarr=Sonarr::series_type=anime",
            },
        )
        pending = {**ARCHIVED_SHOW, "seriesType": "anime"}
        sonarr = MagicMock()
        sonarr.get_series_by_id.return_value = pending

        space, moved = cleaner._reconcile_pending_moves(
            _show_library(series_type="standard"), sonarr, [pending], "show"
        )

        assert space == 0
        assert moved == []
        assert "Sonarr:show:201" in cleaner.state_manager.get_archive_moves()

        space, moved = cleaner._reconcile_pending_moves(
            anime, sonarr, [pending], "show"
        )

        assert space == 5000
        assert [item["title"] for item in moved] == ["Show A"]

    def test_legacy_show_move_stays_with_its_series_type(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Sonarr:show:201",
            {
                "root_folder": "/data/archive/tv",
                "media_type": "show",
                "library": "TV Shows",
            },
        )
        pending = {**ARCHIVED_SHOW, "seriesType": "anime"}
        sonarr = MagicMock()
        sonarr.get_series_by_id.return_value = pending

        space, moved = cleaner._reconcile_pending_moves(
            _show_library(series_type="standard"), sonarr, [pending], "show"
        )

        assert space == 0
        assert moved == []
        assert "Sonarr:show:201" in cleaner.state_manager.get_archive_moves()

    def test_completed_radarr_move_needs_the_destination_file(self, cleaner, tmp_path):
        archive = tmp_path / "archive"
        movie_dir = archive / "Movie A"
        movie_dir.mkdir(parents=True)
        movie = {
            **ARCHIVED_MOVIE,
            "path": str(movie_dir),
            "movieFile": {"path": str(movie_dir / "Movie A.mkv")},
        }
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = movie
        library = _movie_library(move={"root_folder": str(archive)})

        freed = cleaner.process_movie(library, radarr, dict(MOVIE), 1, 10)

        assert freed is None
        assert (radarr, 101) not in cleaner.files_moved

        (movie_dir / "Movie A.mkv").write_bytes(b"movie")
        freed = cleaner.process_movie(library, radarr, dict(MOVIE), 1, 10)

        assert freed == 1000
        assert (radarr, 101) in cleaner.files_moved

    def test_recovery_keeps_a_move_when_the_destination_file_is_missing(self, cleaner, tmp_path):
        from app.state import StateManager

        archive = tmp_path / "archive"
        movie_dir = archive / "Movie A"
        movie_dir.mkdir(parents=True)
        movie = {
            **ARCHIVED_MOVIE,
            "path": str(movie_dir),
            "movieFile": {"path": str(movie_dir / "Movie A.mkv")},
        }
        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {
                "root_folder": str(archive),
                "media_type": "movie",
                "library": "Movies",
                "rule": "Movies::radarr=Radarr",
            },
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = movie

        space, moved = cleaner._reconcile_pending_moves(
            _movie_library(move={"root_folder": str(archive)}), radarr, [movie], "movie"
        )

        assert space == 0
        assert moved == []
        assert "Radarr:movie:101" in cleaner.state_manager.get_archive_moves()

    def test_sidecar_file_does_not_confirm_a_completed_move(self, cleaner, tmp_path):
        archive = tmp_path / "archive"
        movie_dir = archive / "Movie A"
        movie_dir.mkdir(parents=True)
        (movie_dir / "Movie A.nfo").write_text("poster metadata")
        movie = {
            **ARCHIVED_MOVIE,
            "path": str(movie_dir),
            "movieFile": {"path": str(movie_dir / "Movie A.mkv")},
        }
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movie_by_id.return_value = movie

        freed = cleaner.process_movie(
            _movie_library(move={"root_folder": str(archive)}), radarr, dict(MOVIE), 1, 10
        )

        assert freed is None
        assert (radarr, 101) not in cleaner.files_moved

    def test_archive_candidate_checks_reuse_one_outstanding_move_snapshot(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        movies = [
            {**ARCHIVED_MOVIE, "id": 101, "title": "Movie A"},
            {**ARCHIVED_MOVIE, "id": 102, "title": "Movie B", "path": "/data/archive/movies/Movie B"},
            {**ARCHIVED_MOVIE, "id": 103, "title": "Movie C", "path": "/data/archive/movies/Movie C"},
        ]
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "action_mode": "delete",
            "root_folder": "/data/archive/movies",
        }
        plex_library = MagicMock()
        plex_library.all.return_value = []
        radarr = MagicMock()
        radarr.get_commands.return_value = []
        reads = {"count": 0}
        original = cleaner.state_manager.get_archive_moves

        def counted():
            reads["count"] += 1
            return original()

        cleaner.state_manager.get_archive_moves = counted

        with patch.object(cleaner, "_find_plex_item", return_value=MagicMock()), \
             patch("app.media_cleaner.find_watched_data", return_value=None), \
             patch("app.media_cleaner.sort_media", return_value=movies):
            candidates = list(cleaner.process_library_rules(
                library, plex_library, movies, {}, {}, radarr_instance=radarr
            ))

        assert [item["id"] for item in candidates] == [101, 102, 103]
        assert reads["count"] == 1

    def test_recovered_move_uses_the_action_budget(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [ARCHIVED_MOVIE]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library
        cleaner.get_movie_activity = MagicMock(return_value={})
        cleaner.process_library_rules = MagicMock(return_value=[{
            **MOVIE, "id": 102, "title": "Movie B", "path": "/data/movies/Movie B",
        }])
        cleaner.process_movie = MagicMock(return_value=1000)

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _space, moved, _preview = cleaner.process_library_movies(
                _movie_library(max_actions_per_run=1), radarr
            )

        assert [item["title"] for item in moved] == ["Movie A"]
        cleaner.process_movie.assert_not_called()

    def test_later_failure_keeps_a_recovered_move_in_the_result(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie"},
        )
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = [ARCHIVED_MOVIE]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        cleaner.get_plex_library = MagicMock(side_effect=RuntimeError("Plex library unavailable"))

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            with pytest.raises(RuntimeError):
                cleaner.process_library_movies(_movie_library(), radarr)

        assert [item["title"] for item in cleaner.last_moved] == ["Movie A"]
        assert "Radarr:movie:101" in cleaner.state_manager.get_archive_moves()

    def test_free_up_continues_after_one_library_recovery_fails(self, cleaner, config, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        config.settings["libraries"] = [
            _movie_library(),
            _movie_library(name="Kids"),
        ]
        config.settings["radarr"] = [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}]
        radarr = MagicMock()
        radarr.get_movies.side_effect = RuntimeError("Radarr unavailable")
        radarr.get_disk_space.return_value = [{"path": "/data", "freeSpace": 10_000}]

        with patch("app.on_demand.PlexMediaServer", return_value=MagicMock()), \
             patch("app.on_demand.MediaCleaner", return_value=cleaner), \
             patch("app.on_demand.DRadarr", return_value=radarr), \
             patch("app.on_demand.NotificationManager", return_value=MagicMock()):
            on_demand = OnDemandCleaner(config)
            on_demand.run(1000)

        assert on_demand.libraries_failed == 2

    def test_foreign_refresh_drops_an_item_the_archive_stage_deleted(self, config):
        from app.deleterr import Deleterr

        library = _movie_library(
            leaving_soon={"collection": {"name": "Leaving Soon"}, "duration": "7d"},
        )
        deleted = MagicMock()
        deleted.ratingKey = 55
        kept = MagicMock()
        kept.ratingKey = 56
        deleterr = object.__new__(Deleterr)
        deleterr.config = config
        deleterr.state_manager = MagicMock()
        deleterr.state_manager.get_tagged_dates.return_value = {}
        deleterr._get_death_row_items = MagicMock(return_value=[kept])
        deleterr._death_row_read_failed = False
        deleterr._sibling_owned_rating_keys = MagicMock(return_value=set())

        preserved = deleterr._refresh_foreign_plex_items(
            library, MagicMock(), [deleted, kept]
        )

        assert preserved == [kept]

    def test_archive_delete_waits_while_a_move_record_is_unconfirmed(self, cleaner, tmp_path):
        from app.state import StateManager

        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {"root_folder": "/data/archive/movies", "media_type": "movie", "library": "Movies"},
        )
        archive = archive_delete_library(_movie_library(
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        ))
        plex_library = MagicMock()
        plex_library.all.return_value = []
        radarr = MagicMock()
        radarr.get_commands.return_value = []

        with patch.object(cleaner, "_find_plex_item", return_value=MagicMock()), \
             patch("app.media_cleaner.find_watched_data", return_value=None), \
             patch("app.media_cleaner.sort_media", return_value=[ARCHIVED_MOVIE]):
            candidates = list(cleaner.process_library_rules(
                archive, plex_library, [ARCHIVED_MOVIE], {}, {}, radarr_instance=radarr
            ))

        assert candidates == []

    def test_archive_delete_waits_when_a_completed_move_left_no_movie_file(self, cleaner, tmp_path):
        from app.state import StateManager

        archive_root = tmp_path / "archive"
        movie_dir = archive_root / "Movie A"
        movie_dir.mkdir(parents=True)
        movie = {
            **ARCHIVED_MOVIE,
            "path": str(movie_dir),
            "movieFile": {"path": str(movie_dir / "Movie A.mkv")},
        }
        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr:movie:101",
            {
                "root_folder": str(archive_root),
                "media_type": "movie",
                "library": "Movies",
                "rule": "Movies::radarr=Radarr",
            },
        )
        archive = archive_delete_library(_movie_library(
            move={"root_folder": str(archive_root), "last_watched_threshold": 365},
        ))
        plex_library = MagicMock()
        plex_library.all.return_value = []
        radarr = _completed_radarr_move(MagicMock())

        with patch.object(cleaner, "_find_plex_item", return_value=MagicMock()), \
             patch("app.media_cleaner.find_watched_data", return_value=None), \
             patch("app.media_cleaner.sort_media", return_value=[movie]):
            candidates = list(cleaner.process_library_rules(
                archive, plex_library, [movie], {}, {}, radarr_instance=radarr
            ))

        assert candidates == []
        assert "Radarr:movie:101" in cleaner.state_manager.get_archive_moves()

    def test_partial_move_failure_still_reports_a_recovered_move(self, config):
        from app.deleterr import Deleterr
        from app.modules.notifications.models import RunResult

        deleterr = object.__new__(Deleterr)
        deleterr.run_result = RunResult()
        deleterr.media_cleaner = MagicMock()
        deleterr.media_cleaner.last_moved = [dict(MOVIE), {**MOVIE, "id": 102, "title": "Movie B"}]
        deleterr.media_cleaner.last_archive_deleted = []
        library = _movie_library()
        error = PartialDeletionError(
            RuntimeError("radarr down"),
            1000,
            [{**MOVIE, "id": 102, "title": "Movie B"}],
            moved=True,
        )

        deleterr._record_partial_library_result(
            library, error, "Movies", "Radarr", "movie"
        )

        assert [item.title for item in deleterr.run_result.moved_items] == ["Movie B", "Movie A"]


class TestConfigAndReport:
    def test_missing_root_folder_is_a_startup_error(self):
        library = {"name": "Movies", "radarr": "Radarr", "action_mode": "move"}
        validator = Config({
            "libraries": [library],
            "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        })

        with pytest.raises(SystemExit):
            with patch("app.config.hang_on_error", side_effect=SystemExit(1)):
                validator.validate_libraries()

    def test_unknown_root_folder_is_a_startup_error(self):
        validator = Config({
            "libraries": [_movie_library()],
            "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        })
        client = MagicMock()
        client.get_root_folder.return_value = [{"path": "/data/movies"}]

        with patch("app.config.DRadarr", return_value=client), \
             patch("app.config.hang_on_error", side_effect=SystemExit(1)), \
             pytest.raises(SystemExit):
            validator.validate_move_root_folders()

    def test_existing_root_folder_is_accepted(self):
        validator = Config({
            "libraries": [_movie_library()],
            "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        })
        client = MagicMock()
        client.get_root_folder.return_value = [{"path": "/data/archive/movies/"}]

        with patch("app.config.DRadarr", return_value=client):
            assert validator.validate_move_root_folders() is True

    def test_dry_run_report_lists_moves_separately(self):
        report = DryRunReport()
        report.add_library(_movie_library(), "movie", "Radarr", [], [], moved=[MOVIE])

        library = report.to_dict()["libraries"][0]
        assert library["would_delete"] == []
        assert library["would_move"][0]["title"] == "Movie A"

    def test_run_summary_lists_moved_items(self):
        result = RunResult(is_dry_run=False)
        result.add_moved(DeletedItem.from_radarr(MOVIE, "Movies", "Radarr"))

        summary = DiscordProvider({"webhook_url": "https://discord.example/webhook"}).build_summary(result)

        assert "Moved 1 items" in summary
        assert result.total_moved_bytes == 1000

    def test_providers_list_moved_titles(self):
        result = RunResult(is_dry_run=False)
        result.add_moved(DeletedItem.from_radarr(MOVIE, "Movies", "Radarr"))

        discord = DiscordProvider({"webhook_url": "https://discord.example/webhook"})._build_payload(
            result, "Deleterr", None
        )
        assert any(embed.get("title") == "Moved to Archive" for embed in discord["embeds"])
        assert "Movie A" in discord["embeds"][1]["description"]

        slack = SlackProvider({"webhook_url": "https://slack.example/webhook"})._build_payload(
            result, None, "Deleterr", ":wastebasket:"
        )
        slack_text = str(slack)
        assert "Moved to Archive" in slack_text
        assert "Movie A" in slack_text
        assert "Moved *1* items" in slack_text

        telegram = TelegramProvider({"bot_token": "token", "chat_id": "1"})._build_message(result)
        assert "Moved to Archive" in telegram
        assert "Movie A" in telegram

        webhook = WebhookProvider({"url": "https://example.com/webhook"})._build_payload(result)
        assert webhook["summary"]["moved_count"] == 1
        assert webhook["summary"]["total_moved_bytes"] == 1000
        assert webhook["moved"]["movies"][0]["title"] == "Movie A"

    def test_leaving_soon_previews_say_moving_to_archive(self):
        result = RunResult(is_dry_run=False, is_leaving_soon=True)
        result.moving_to_archive = True
        result.deletion_date_str = "December 27, 2026"
        result.add_preview(DeletedItem.from_radarr(MOVIE, "Movies", "Radarr"))

        discord = DiscordProvider({"webhook_url": "https://discord.example/webhook"})._build_preview_embed(result)
        assert discord["title"] == "Moving to archive"
        assert "Move date: December 27, 2026" in discord["description"]

        slack = str(SlackProvider({"webhook_url": "https://slack.example/webhook"})._build_preview_blocks(result))
        assert "Moving to archive" in slack
        assert "Move date" in slack

        telegram = TelegramProvider({"bot_token": "token", "chat_id": "1"})._build_message(result)
        assert "Moving to archive" in telegram
        assert "Move date" in telegram

    def test_move_only_run_sends_a_summary(self):
        manager = NotificationManager(MagicMock(settings={
            "notifications": {
                "enabled": True,
                "include_preview": False,
                "webhook": {"url": "https://example.com"},
            }
        }))
        result = RunResult(is_dry_run=False)
        result.add_moved(DeletedItem.from_radarr(MOVIE, "Movies", "Radarr"))

        assert manager.should_notify(result) is True

    def test_existing_delete_modes_are_unchanged(self):
        assert moves_to_archive({"action_mode": "delete"}) is False
        assert moves_to_archive({"action_mode": "delete_unmonitor"}) is False

    def test_archive_stage_ids_follow_the_parent_rule(self):
        first = _movie_library(
            radarr="Radarr-A",
            leaving_soon={"collection": {"name": "Leaving Soon"}},
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        )
        second = _movie_library(
            radarr="Radarr-B",
            leaving_soon={"collection": {"name": "Leaving Soon"}},
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        )

        assert archive_delete_library(first)["id"] == "Movies::radarr=Radarr-A-archive"
        assert archive_delete_library(second)["id"] == "Movies::radarr=Radarr-B-archive"

    def test_generated_archive_id_cannot_reuse_another_rule_id(self):
        settings = {
            "libraries": [
                _movie_library(
                    id="movies",
                    leaving_soon={"duration": "7d"},
                    move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
                ),
                {
                    "id": "movies-archive",
                    "name": "Other",
                    "radarr": "Radarr",
                    "action_mode": "delete",
                    "leaving_soon": {"duration": "7d"},
                },
            ],
            "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        }
        with patch("app.config.hang_on_error", side_effect=SystemExit(1)):
            with pytest.raises(SystemExit):
                Config(settings).validate_leaving_soon_state_keys()

    def test_move_rewrite_keeps_archive_stage_tags(self, config, tmp_path):
        from app.deleterr import Deleterr
        from app.state import StateManager

        library = _movie_library(
            leaving_soon={"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        )
        config.settings["libraries"] = [library]
        config.settings["dry_run"] = False
        archive = archive_delete_library(library)

        archive_item = MagicMock()
        archive_item.ratingKey = 55
        deleterr = object.__new__(Deleterr)
        deleterr.config = config
        deleterr.state_manager = StateManager(state_file=str(tmp_path / "state.json"))
        deleterr.state_manager.set_tagged_dates(archive["id"], {"55": "2026-12-20T00:00:00"})
        deleterr._get_death_row_items = MagicMock(return_value=[archive_item])
        deleterr._death_row_read_failed = False

        preserved = deleterr._refresh_foreign_plex_items(library, MagicMock(), [])

        assert preserved == [archive_item]

    def test_move_library_with_archive_leaving_soon_does_not_need_an_id(self):
        settings = {
            "libraries": [
                _movie_library(
                    leaving_soon={"collection": {"name": "Leaving Soon"}, "duration": "7d"},
                    move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
                ),
            ],
            "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        }

        assert Config(settings).validate_leaving_soon_state_keys() is True

    def test_failed_leaving_soon_refresh_skips_the_rewrite(self, config, tmp_path):
        from app.deleterr import Deleterr
        from app.state import StateManager

        library = _movie_library(
            leaving_soon={"collection": {"name": "Leaving Soon"}, "duration": "7d"},
            move={"root_folder": "/data/archive/movies", "last_watched_threshold": 365},
        )
        config.settings["libraries"] = [library]
        config.settings["dry_run"] = False
        deleterr = object.__new__(Deleterr)
        deleterr.config = config
        deleterr.state_manager = StateManager(state_file=str(tmp_path / "state.json"))
        deleterr.media_server = MagicMock()
        deleterr.media_server.get_library.return_value = MagicMock()
        deleterr.media_cleaner = MagicMock()
        deleterr.notifications = MagicMock()

        def fail_refresh(*_args, **_kwargs):
            deleterr._death_row_read_failed = True
            return []

        deleterr._refresh_foreign_plex_items = fail_refresh
        deleterr._process_library_leaving_soon(library, [dict(MOVIE)], "movie")

        deleterr.media_cleaner.process_leaving_soon.assert_not_called()
        assert deleterr.state_manager.get_tagged_dates(
            archive_delete_library(library)["id"]
        ) == {}

    def test_empty_library_root_folder_is_a_startup_error(self):
        validator = Config({
            "libraries": [{
                "name": "Movies",
                "radarr": "Radarr",
                "action_mode": "delete",
                "root_folder": "  ",
            }],
            "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        })

        with patch("app.config.hang_on_error", side_effect=SystemExit(1)), pytest.raises(SystemExit):
            validator.validate_library_root_folder(validator.settings["libraries"][0])

    def test_invalid_library_root_folder_matches_nothing(self, cleaner):
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "action_mode": "delete",
            "root_folder": "",
        }
        plex_library = MagicMock()
        plex_library.all.return_value = []
        plex_item = MagicMock()

        assert library_root_folder(library) == ""
        with patch.object(cleaner, "_find_plex_item", return_value=plex_item), \
             patch("app.media_cleaner.find_watched_data", return_value=None), \
             patch("app.media_cleaner.sort_media", return_value=[MOVIE, ARCHIVED_MOVIE]):
            candidates = list(cleaner.process_library_rules(
                library, plex_library, [MOVIE, ARCHIVED_MOVIE], {}, {},
                radarr_instance=MagicMock(get_commands=MagicMock(return_value=[])),
            ))

        assert candidates == []

    def test_archive_delete_skips_a_movie_whose_files_are_still_moving(self, cleaner):
        pending = {
            **MOVIE,
            "path": "/data/archive/movies/Movie A",
            "movieFile": {"path": "/data/movies/Movie A/Movie A.mkv"},
        }
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "action_mode": "delete",
            "root_folder": "/data/archive/movies",
        }
        plex_library = MagicMock()
        plex_library.all.return_value = []
        plex_item = MagicMock()

        archived = {**ARCHIVED_MOVIE, "id": 102, "title": "Movie B", "path": "/data/archive/movies/Movie B"}
        radarr = MagicMock()
        radarr.get_commands.return_value = [{
            "id": 4,
            "name": "BulkMoveMovie",
            "status": "started",
            "body": {"movies": [{"movieId": 101}]},
        }]
        with patch.object(cleaner, "_find_plex_item", return_value=plex_item), \
             patch("app.media_cleaner.find_watched_data", return_value=None), \
             patch("app.media_cleaner.sort_media", return_value=[pending, archived]):
            candidates = list(cleaner.process_library_rules(
                library, plex_library, [pending, archived], {}, {}, radarr_instance=radarr
            ))

        assert [item["id"] for item in candidates] == [102]

    def test_later_run_finishes_a_pending_radarr_move(self, cleaner):
        pending = {
            **MOVIE,
            "path": "/data/archive/movies/Movie A",
            "movieFile": {"path": "/data/movies/Movie A/Movie A.mkv"},
        }
        radarr = MagicMock()
        radarr.get_movies.return_value = [pending]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        polls = {"count": 0}

        def commands():
            polls["count"] += 1
            status = "started" if polls["count"] == 1 else "completed"
            return [{
                "id": 9,
                "name": "BulkMoveMovie",
                "status": status,
                "body": {"movies": [{"movieId": 101}]},
            }]

        radarr.get_commands.side_effect = commands
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library
        cleaner.process_library_rules = MagicMock(return_value=[])

        with patch("app.media_cleaner.time.sleep"):
            space, moved, _preview = cleaner.process_movies(
                _movie_library(), radarr, plex_library, {}, {}, 10,
            )

        assert space == 1000
        assert [item["title"] for item in moved] == ["Movie A"]
        radarr.move_movie.assert_not_called()
        plex_library.update.assert_called_once()

    def test_older_failed_radarr_command_does_not_block_a_retry(self, cleaner):
        radarr = MagicMock()
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        radarr.get_commands.return_value = [
            {
                "id": 1,
                "name": "BulkMoveMovie",
                "status": "failed",
                "body": {"movies": [{"movieId": 101}]},
            },
            {
                "id": 2,
                "name": "BulkMoveMovie",
                "status": "completed",
                "body": {"movies": [{"movieId": 101}]},
            },
        ]

        freed = cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)

        assert freed == 1000
        assert (radarr, 101) in cleaner.files_moved

    def test_unreadable_radarr_commands_do_not_count_a_move(self, cleaner):
        radarr = MagicMock()
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        radarr.get_commands.side_effect = RuntimeError("command list unavailable")

        with patch("app.media_cleaner.MOVE_TIMEOUT_SECONDS", 0), patch("app.media_cleaner.time.sleep"):
            freed = cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)

        assert freed is None
        assert (radarr, 101) not in cleaner.files_moved

    def test_archive_delete_skips_a_movie_when_command_status_is_unknown(self, cleaner):
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "action_mode": "delete",
            "root_folder": "/data/archive/movies",
        }
        plex_library = MagicMock()
        plex_library.all.return_value = []
        plex_item = MagicMock()
        radarr = MagicMock()
        radarr.get_commands.side_effect = RuntimeError("command list unavailable")

        with patch.object(cleaner, "_find_plex_item", return_value=plex_item), \
             patch("app.media_cleaner.find_watched_data", return_value=None), \
             patch("app.media_cleaner.sort_media", return_value=[ARCHIVED_MOVIE]):
            candidates = list(cleaner.process_library_rules(
                library, plex_library, [ARCHIVED_MOVIE], {}, {}, radarr_instance=radarr
            ))

        assert candidates == []

    def test_reconciled_move_uses_the_action_limit(self, cleaner):
        pending = {**MOVIE, "path": "/data/archive/movies/Movie A"}
        other = {**MOVIE, "id": 102, "title": "Movie B", "path": "/data/movies/Movie B"}
        radarr = MagicMock()
        radarr.get_movies.return_value = [pending, other]
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        polls = {"count": 0}

        def commands():
            polls["count"] += 1
            status = "started" if polls["count"] == 1 else "completed"
            return [{
                "id": 9,
                "name": "BulkMoveMovie",
                "status": status,
                "body": {"movies": [{"movieId": 101}]},
            }]

        radarr.get_commands.side_effect = commands
        plex_library = MagicMock()
        cleaner.get_plex_library.return_value = plex_library
        cleaner.process_library_rules = MagicMock(return_value=[other])
        cleaner.process_movie = MagicMock(return_value=1000)

        with patch("app.media_cleaner.time.sleep"):
            space, moved, _preview = cleaner.process_movies(
                _movie_library(max_actions_per_run=1), radarr, plex_library, {}, {}, 1,
            )

        assert [item["title"] for item in moved] == ["Movie A"]
        assert space == 1000
        cleaner.process_movie.assert_not_called()

    def test_second_show_rule_does_not_reconcile_the_same_move_twice(self, cleaner):
        pending = {**SHOW, "pendingPath": "/data/archive/tv/Show A"}
        sonarr = MagicMock()
        sonarr.get_series_by_id.return_value = ARCHIVED_SHOW
        library = _show_library()

        first_space, first_moved = cleaner._reconcile_pending_moves(library, sonarr, [pending], "show")
        second_space, second_moved = cleaner._reconcile_pending_moves(library, sonarr, [pending], "show")

        assert first_space == 5000
        assert [item["title"] for item in first_moved] == ["Show A"]
        assert second_space == 0
        assert second_moved == []

    def test_validate_reports_an_empty_library_root_folder(self):
        from app.validate import check_rules

        issues = check_rules({
            "libraries": [{
                "name": "Movies",
                "radarr": "Radarr",
                "action_mode": "delete",
                "root_folder": " ",
            }],
            "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        })

        assert any(issue.path == "libraries[0].root_folder" for issue in issues)

    def test_reconcile_reads_radarr_commands_once_for_the_library(self, cleaner):
        movies = [
            {**MOVIE, "id": 101, "title": "Movie A"},
            {**MOVIE, "id": 102, "title": "Movie B", "path": "/data/movies/Movie B"},
            {**MOVIE, "id": 103, "title": "Movie C", "path": "/data/movies/Movie C"},
        ]
        radarr = MagicMock()
        radarr.get_commands.return_value = []

        space, moved = cleaner._reconcile_pending_moves(
            _movie_library(), radarr, movies, "movie"
        )

        assert space == 0
        assert moved == []
        radarr.get_commands.assert_called_once()

    def test_archive_rule_reads_radarr_commands_once_for_the_library(self, cleaner):
        movies = [
            {**ARCHIVED_MOVIE, "id": 101, "title": "Movie A"},
            {**ARCHIVED_MOVIE, "id": 102, "title": "Movie B", "path": "/data/archive/movies/Movie B"},
        ]
        library = {
            "name": "Movies",
            "radarr": "Radarr",
            "action_mode": "delete",
            "root_folder": "/data/archive/movies",
        }
        plex_library = MagicMock()
        plex_library.all.return_value = []
        radarr = MagicMock()
        radarr.get_commands.return_value = []

        with patch.object(cleaner, "_find_plex_item", return_value=MagicMock()), \
             patch("app.media_cleaner.find_watched_data", return_value=None), \
             patch("app.media_cleaner.sort_media", return_value=movies):
            candidates = list(cleaner.process_library_rules(
                library, plex_library, movies, {}, {}, radarr_instance=radarr
            ))

        assert [item["id"] for item in candidates] == [101, 102]
        radarr.get_commands.assert_called_once()

    def test_reconcile_ignores_a_radarr_move_to_another_root(self, cleaner):
        pending = {**MOVIE, "path": "/data/other/movies/Movie A"}
        radarr = MagicMock()
        radarr.get_commands.return_value = [{
            "id": 3,
            "name": "BulkMoveMovie",
            "status": "started",
            "body": {
                "movies": [{"movieId": 101}],
                "destinationRootFolder": "/data/other/movies",
            },
        }]

        with patch("app.media_cleaner.time.sleep") as slept:
            space, moved = cleaner._reconcile_pending_moves(
                _movie_library(), radarr, [pending], "movie"
            )

        assert space == 0
        assert moved == []
        slept.assert_not_called()
        radarr.get_movie_by_id.assert_not_called()

    def test_reconcile_ignores_a_sonarr_move_to_another_root(self, cleaner):
        pending = {**SHOW, "pendingPath": "/data/other/tv/Show A"}
        sonarr = MagicMock()

        with patch("app.media_cleaner.time.sleep") as slept:
            space, moved = cleaner._reconcile_pending_moves(
                _show_library(), sonarr, [pending], "show"
            )

        assert space == 0
        assert moved == []
        slept.assert_not_called()
        sonarr.get_series_by_id.assert_not_called()

    def test_unreadable_commands_do_not_make_reconcile_wait(self, cleaner):
        radarr = MagicMock()
        radarr.get_commands.side_effect = RuntimeError("command list unavailable")
        movies = [
            dict(MOVIE),
            {**MOVIE, "id": 102, "title": "Movie B", "path": "/data/movies/Movie B"},
        ]

        with patch("app.media_cleaner.time.sleep") as slept:
            space, moved = cleaner._reconcile_pending_moves(
                _movie_library(), radarr, movies, "movie"
            )

        assert space == 0
        assert moved == []
        slept.assert_not_called()
        radarr.get_movie_by_id.assert_not_called()
        radarr.get_commands.assert_called_once()


SHOW_EPISODES = [
    {"id": 1, "episodeFileId": 11},
    {"id": 2, "episodeFileId": 11},
    {"id": 3, "episodeFileId": 0},
]

TWO_STAGE_TV_YAML = """
plex:
  url: "http://localhost:32400"
  token: "TOKEN"
sonarr:
  - name: "Sonarr"
    url: "http://localhost:8989"
    api_key: "KEY"
libraries:
  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: move
    last_watched_threshold: 90
    move:
      root_folder: "/data/archive/tv"
      last_watched_threshold: 365
"""

TWO_LIBRARY_TV_YAML = """
plex:
  url: "http://localhost:32400"
  token: "TOKEN"
sonarr:
  - name: "Sonarr"
    url: "http://localhost:8989"
    api_key: "KEY"
libraries:
  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: move
    last_watched_threshold: 90
    move:
      root_folder: "/data/archive/tv"
  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: delete
    root_folder: "/data/archive/tv"
    last_watched_threshold: 365
"""

TWO_LIBRARY_MOVIES_YAML = """
plex:
  url: "http://localhost:32400"
  token: "TOKEN"
radarr:
  - name: "Radarr"
    url: "http://localhost:7878"
    api_key: "KEY"
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: move
    last_watched_threshold: 90
    move:
      root_folder: "/data/archive/movies"
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    root_folder: "/data/archive/movies"
    last_watched_threshold: 365
"""

DELETE_TV_YAML = """
plex:
  url: "http://localhost:32400"
  token: "TOKEN"
sonarr:
  - name: "Sonarr"
    url: "http://localhost:8989"
    api_key: "KEY"
libraries:
  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: delete
    last_watched_threshold: 180
"""


def _days_ago(days):
    return datetime.now() - timedelta(days=days)


def _show(**extra):
    return {
        **SHOW,
        "seriesType": "standard",
        "alternateTitles": [],
        **extra,
    }


def _movie(**extra):
    return {
        **MOVIE,
        "alternateTitles": [],
        **extra,
    }


def _plex_item(media, kind):
    item = MagicMock()
    item.title = media["title"]
    item.year = media["year"]
    item.guid = f"plex://{kind}/{media['id']}"
    item.guids = []
    item.ratingKey = media["id"]
    item.locations = [media.get("path")]
    return item


def _activity_for(items, watched_days):
    activity = {}
    for media, days in zip(items, watched_days):
        kind = "show" if "tvdbId" in media else "movie"
        plex_item = _plex_item(media, kind)
        activity[plex_item.guid] = {
            "title": media["title"],
            "year": media["year"],
            "last_watched": _days_ago(days),
        }
    return activity


def _stub_library_run(cleaner, activity):
    plex_library = MagicMock()
    plex_library.all.return_value = []
    plex_library.totalSize = max(len(activity), 1)
    plex_library.key = 1
    cleaner.get_plex_library.return_value = plex_library
    cleaner.get_trakt_items = MagicMock(return_value={})
    cleaner.get_mdblist_items = MagicMock(return_value={})
    cleaner.get_imdb_items = MagicMock(return_value={})
    cleaner.get_plex_watchlist_items = MagicMock(return_value={})
    cleaner.get_show_activity = MagicMock(return_value=activity)
    cleaner.get_movie_activity = MagicMock(return_value=activity)
    cleaner.guard_empty_watch_activity = MagicMock()
    return plex_library


def _match_plex_items(media_items, kind):
    items = {media["id"]: _plex_item(media, kind) for media in media_items}

    def find(_pair, _index, media):
        return items[media["id"]]

    return find


class TestTwoStageCleanup:
    def test_sonarr_single_library_moves_then_deletes_from_the_archive(self, cleaner):
        live = _show()
        library = _show_library(
            last_watched_threshold=90,
            move={"root_folder": "/data/archive/tv", "last_watched_threshold": 365},
        )
        activity = _activity_for([live], [100])
        plex_library = _stub_library_run(cleaner, activity)
        sonarr = MagicMock()
        sonarr.get_series.return_value = [live]
        sonarr.get_series_by_id.return_value = {**live, "path": "/data/archive/tv/Show A"}

        with patch.object(cleaner, "_find_plex_item", side_effect=_match_plex_items([live], "show")):
            space, acted, _preview = cleaner.process_library(library, sonarr, [live])

        assert space == 5000
        assert [item["title"] for item in acted] == ["Show A"]
        assert [item["title"] for item in cleaner.last_moved] == ["Show A"]
        assert cleaner.last_archive_deleted == []
        sonarr.move_series.assert_called_once_with(201, "/data/archive/tv")
        sonarr.del_series.assert_not_called()
        plex_library.update.assert_called_once()

        archived_old = _show(path="/data/archive/tv/Show A")
        archived_fresh = _show(
            id=202, title="Show B", tvdbId=81190, path="/data/archive/tv/Show B",
        )
        catalog = [archived_old, archived_fresh]
        activity = _activity_for(catalog, [400, 100])
        plex_library = _stub_library_run(cleaner, activity)
        sonarr = MagicMock()
        sonarr.get_series.return_value = catalog
        sonarr.get_episode.return_value = [dict(episode) for episode in SHOW_EPISODES]
        cleaner.files_moved.clear()

        with patch.object(cleaner, "_find_plex_item", side_effect=_match_plex_items(catalog, "show")):
            space, acted, _preview = cleaner.process_library(library, sonarr, catalog)

        assert [item["title"] for item in cleaner.last_moved] == []
        assert [item["title"] for item in cleaner.last_archive_deleted] == ["Show A"]
        assert [item["title"] for item in acted] == ["Show A"]
        sonarr.move_series.assert_not_called()
        sonarr.del_series.assert_called_once_with(201, delete_files=True, add_exclusion=False)
        plex_library.update.assert_not_called()

    def test_sonarr_two_library_root_folder_never_deletes_live_shows(self, cleaner):
        live = _show()
        archived_ready = _show(
            id=202, title="Show B", tvdbId=81190, path="/data/archive/tv/Show B",
        )
        archived_recent = _show(
            id=203, title="Show C", tvdbId=81191, path="/data/archive/tv/Show C",
        )
        catalog = [live, archived_ready, archived_recent]
        move_library = _show_library(last_watched_threshold=90)
        delete_library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "action_mode": "delete",
            "root_folder": "/data/archive/tv",
            "last_watched_threshold": 365,
        }
        activity = _activity_for(catalog, [100, 400, 100])
        plex_library = _stub_library_run(cleaner, activity)
        sonarr = MagicMock()
        sonarr.get_series.return_value = catalog
        sonarr.get_series_by_id.return_value = {**live, "path": "/data/archive/tv/Show A"}
        sonarr.get_episode.return_value = [dict(episode) for episode in SHOW_EPISODES]

        with patch.object(cleaner, "_find_plex_item", side_effect=_match_plex_items(catalog, "show")):
            _space, moved, _preview = cleaner.process_library(move_library, sonarr, catalog)
            cleaner.files_moved.clear()
            _space, deleted, _preview = cleaner.process_library(delete_library, sonarr, catalog)

        assert [item["title"] for item in moved] == ["Show A"]
        sonarr.move_series.assert_called_once_with(201, "/data/archive/tv")
        plex_library.update.assert_called()
        assert [item["title"] for item in deleted] == ["Show B"]
        sonarr.del_series.assert_called_once_with(202, delete_files=True, add_exclusion=False)
        deleted_ids = [call.args[0] for call in sonarr.del_series.call_args_list]
        assert 201 not in deleted_ids
        assert 203 not in deleted_ids

    def test_radarr_two_library_root_folder_never_deletes_live_movies(self, cleaner):
        live = _movie()
        archived_ready = _movie(
            id=102, title="Movie B", tmdbId=551, path="/data/archive/movies/Movie B",
            movieFile={"path": "/data/archive/movies/Movie B/Movie B.mkv"},
        )
        archived_recent = _movie(
            id=103, title="Movie C", tmdbId=552, path="/data/archive/movies/Movie C",
            movieFile={"path": "/data/archive/movies/Movie C/Movie C.mkv"},
        )
        catalog = [live, archived_ready, archived_recent]
        move_library = _movie_library(last_watched_threshold=90)
        delete_library = {
            "name": "Movies",
            "radarr": "Radarr",
            "action_mode": "delete",
            "root_folder": "/data/archive/movies",
            "last_watched_threshold": 365,
        }
        activity = _activity_for(catalog, [100, 400, 100])
        plex_library = _stub_library_run(cleaner, activity)
        radarr = _completed_radarr_move(MagicMock())
        radarr.get_movies.return_value = catalog
        radarr.get_movie_by_id.return_value = {
            **live,
            "path": "/data/archive/movies/Movie A",
            "movieFile": {"path": "/data/archive/movies/Movie A/Movie A.mkv"},
        }

        with patch.object(cleaner, "_find_plex_item", side_effect=_match_plex_items(catalog, "movie")):
            _space, moved, _preview = cleaner.process_library_movies(move_library, radarr)
            cleaner.files_moved.clear()
            radarr.get_movies.return_value = [
                {
                    **live,
                    "path": "/data/archive/movies/Movie A",
                    "movieFile": {"path": "/data/archive/movies/Movie A/Movie A.mkv"},
                },
                archived_ready,
                archived_recent,
            ]
            _space, deleted, _preview = cleaner.process_library_movies(delete_library, radarr)

        assert [item["title"] for item in moved] == ["Movie A"]
        radarr.move_movie.assert_called_once_with(101, "/data/archive/movies")
        plex_library.update.assert_called()
        assert [item["title"] for item in deleted] == ["Movie B"]
        radarr.del_movie.assert_called_once_with(102, delete_files=True, add_exclusion=False)
        deleted_ids = [call.args[0] for call in radarr.del_movie.call_args_list]
        assert 101 not in deleted_ids
        assert 103 not in deleted_ids

    def test_two_stage_tv_shows_yaml_parses_and_delete_configs_still_delete(self, cleaner):
        two_stage = load_yaml(StringIO(TWO_STAGE_TV_YAML)).settings
        two_library = load_yaml(StringIO(TWO_LIBRARY_TV_YAML)).settings
        movies = load_yaml(StringIO(TWO_LIBRARY_MOVIES_YAML)).settings
        delete_settings = load_yaml(StringIO(DELETE_TV_YAML)).settings

        for settings in (two_stage, two_library, movies, delete_settings):
            assert check_schema(settings) == []
            assert check_rules(settings) == []

        library = two_stage["libraries"][0]
        assert library["action_mode"] == "move"
        assert library["move"]["root_folder"] == "/data/archive/tv"
        assert library["move"]["last_watched_threshold"] == 365
        archive = archive_delete_library(library)
        assert archive["action_mode"] == "delete"
        assert archive["root_folder"] == "/data/archive/tv"
        assert archive["last_watched_threshold"] == 365

        sonarr = MagicMock()
        sonarr.get_episode.return_value = [dict(episode) for episode in SHOW_EPISODES]
        cleaner.process_show(delete_settings["libraries"][0], sonarr, dict(SHOW), 1, 10)
        sonarr.del_series.assert_called_once_with(201, delete_files=True, add_exclusion=False)
        sonarr.move_series.assert_not_called()

