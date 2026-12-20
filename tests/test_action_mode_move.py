"""action_mode 'move' sends media to an archive root folder through Radarr and Sonarr (#350)."""

from unittest.mock import MagicMock, call, patch

import pytest

from app.config import Config
from app.media_cleaner import (
    MediaCleaner,
    archive_delete_library,
    item_in_root_folder,
    moves_to_archive,
)
from app.modules.notifications.providers.discord import DiscordProvider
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

ARCHIVED_MOVIE = {**MOVIE, "path": "/data/archive/movies/Movie A"}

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


def test_radarr_move_uses_the_movie_editor():
    radarr = DRadarr.__new__(DRadarr)
    radarr.instance = MagicMock()

    radarr.move_movie(101, "/data/archive/movies")

    radarr.instance.upd_movies.assert_called_once_with({
        "movieIds": [101],
        "rootFolderPath": "/data/archive/movies",
        "moveFiles": True,
    })


def test_sonarr_move_uses_the_series_editor():
    sonarr = DSonarr.__new__(DSonarr)
    sonarr.instance = MagicMock()
    sonarr.instance.ver_uri = "/v3"

    sonarr.move_series(201, "/data/archive/tv")

    sonarr.instance._put.assert_called_once_with(
        "series/editor",
        "/v3",
        data={
            "seriesIds": [201],
            "rootFolderPath": "/data/archive/tv",
            "moveFiles": True,
        },
    )


class TestMove:
    def test_movie_is_moved_and_space_counts_after_the_move_finishes(self, cleaner):
        radarr = MagicMock()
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
                library, plex_library, [ARCHIVED_MOVIE], {}, {}, radarr_instance=MagicMock()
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
                library, plex_library, [MOVIE, ARCHIVED_MOVIE], {}, {}, radarr_instance=MagicMock()
            ))

        assert [item["path"] for item in candidates] == [ARCHIVED_MOVIE["path"]]

    def test_plex_is_scanned_after_a_successful_move(self, cleaner):
        radarr = MagicMock()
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
        radarr = MagicMock()
        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        library = {**_movie_library(), "leaving_soon": {"collection": {"name": "Leaving Soon"}}}

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _space, moved, *_rest = deleterr._process_death_row(library, radarr, "movie")

        assert [item["title"] for item in moved] == ["Movie A"]
        radarr.move_movie.assert_called_once_with(101, "/data/archive/movies")
        radarr.del_movie.assert_not_called()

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

        radarr.get_movie_by_id.return_value = ARCHIVED_MOVIE
        freed = on_demand._delete(entry, dict(MOVIE))

        assert freed == 1000
        assert [item.title for item in on_demand.run_result.moved_items] == ["Movie A"]
        assert on_demand.run_result.deleted_items == []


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

    def test_existing_delete_modes_are_unchanged(self):
        assert moves_to_archive({"action_mode": "delete"}) is False
        assert moves_to_archive({"action_mode": "delete_unmonitor"}) is False
