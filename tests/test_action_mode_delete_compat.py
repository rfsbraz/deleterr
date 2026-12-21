"""action_mode 'delete' keeps sending the same calls to Radarr and Sonarr (#233).

Every path that deletes (a normal run, Leaving Soon and --free-up) must keep
removing the whole entry, so existing configs behave exactly as before.
"""

from unittest.mock import MagicMock, call, patch

import pytest

from app.config import Config
from app.media_cleaner import MediaCleaner
from app.on_demand import OnDemandCleaner

MOVIE = {
    "id": 101,
    "title": "Movie A",
    "year": 2020,
    "tmdbId": 550,
    "imdbId": "tt0137523",
    "path": "/data/movies/Movie A",
    "sizeOnDisk": 1000,
    "movieFileId": 501,
}

SHOW = {
    "id": 201,
    "title": "Show A",
    "year": 2020,
    "tmdbId": 1399,
    "tvdbId": 81189,
    "path": "/data/tv/Show A",
    "statistics": {"sizeOnDisk": 5000, "episodeFileCount": 2},
}

# Episode 3 has no file, episodes 1 and 2 share a file.
EPISODES = [
    {"id": 1, "episodeFileId": 11},
    {"id": 2, "episodeFileId": 11},
    {"id": 3, "episodeFileId": 0},
]

MOVIE_WRITES = [call.del_movie(101, delete_files=True, add_exclusion=False)]
MOVIE_WRITES_WITH_EXCLUSION = [call.del_movie(101, delete_files=True, add_exclusion=True)]
SHOW_WRITES = [
    call.upd_episode_monitor([1, 2, 3], False),
    call.del_episode_file(11),
    call.del_episode_file(11),
    call.del_series(201, delete_files=True, add_exclusion=False),
]
SHOW_WRITES_WITH_EXCLUSION = [
    call.upd_episode_monitor([1, 2, 3], False),
    call.del_episode_file(11),
    call.del_episode_file(11),
    call.del_series(201, delete_files=True, add_exclusion=True),
]


def _writes(instance):
    """The calls that change something in Radarr/Sonarr, in order. Reads (get_*) are left out."""
    return [c for c in instance.mock_calls if not c[0].startswith("get_")]


def _movie_library(**extra):
    return {"name": "Movies", "radarr": "Radarr", "action_mode": "delete", **extra}


def _show_library(**extra):
    return {"name": "TV Shows", "sonarr": "Sonarr", "action_mode": "delete", **extra}


def _sonarr():
    sonarr = MagicMock()
    sonarr.get_episode.return_value = [dict(e) for e in EPISODES]
    return sonarr


def _seerr_library(library):
    return {**library, "exclude": {"seerr": {"update_status": True}}}


@pytest.fixture(autouse=True)
def mock_plex_server():
    with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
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
    return media_cleaner


# --------------------------------------------------------------------------- #
# Normal run
# --------------------------------------------------------------------------- #

class TestNormalRun:
    def test_movie_entry_and_files_are_deleted(self, cleaner):
        radarr = MagicMock()

        cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)

        assert _writes(radarr) == MOVIE_WRITES

    def test_movie_list_exclusion_is_passed_on(self, cleaner):
        radarr = MagicMock()

        cleaner.process_movie(
            _movie_library(add_list_exclusion_on_delete=True), radarr, dict(MOVIE), 1, 10
        )

        assert _writes(radarr) == MOVIE_WRITES_WITH_EXCLUSION

    def test_show_episodes_are_unmonitored_files_deleted_then_series(self, cleaner):
        sonarr = _sonarr()

        cleaner.process_show(_show_library(), sonarr, dict(SHOW), 1, 10)

        assert _writes(sonarr) == SHOW_WRITES

    def test_show_list_exclusion_is_passed_on(self, cleaner):
        sonarr = _sonarr()

        cleaner.process_show(
            _show_library(add_list_exclusion_on_delete=True), sonarr, dict(SHOW), 1, 10
        )

        assert _writes(sonarr) == SHOW_WRITES_WITH_EXCLUSION

    def test_seerr_is_updated_for_movies_and_shows(self, cleaner):
        cleaner.process_movie(_seerr_library(_movie_library()), MagicMock(), dict(MOVIE), 1, 10)
        cleaner.process_show(_seerr_library(_show_library()), _sonarr(), dict(SHOW), 1, 10)

        assert cleaner.seerr.mark_as_deleted.call_args_list == [call(550, "movie"), call(1399, "tv")]

    def test_dry_run_sends_no_writes(self, cleaner, config):
        config.settings["dry_run"] = True
        radarr, sonarr = MagicMock(), _sonarr()

        cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)
        cleaner.process_show(_show_library(), sonarr, dict(SHOW), 1, 10)

        assert _writes(radarr) == []
        assert _writes(sonarr) == []
        cleaner.seerr.mark_as_deleted.assert_not_called()


# --------------------------------------------------------------------------- #
# Leaving Soon (death row)
# --------------------------------------------------------------------------- #

@pytest.fixture
def deleterr(config, cleaner):
    from app.deleterr import Deleterr

    instance = object.__new__(Deleterr)
    instance.config = config
    instance.media_server = MagicMock()
    instance.media_cleaner = cleaner
    instance.state_manager = MagicMock()
    instance.notifications = MagicMock()
    instance.run_result = MagicMock()
    instance.radarr = {}
    instance.sonarr = {}
    instance.libraries_processed = 0
    instance.libraries_failed = 0
    return instance


def _run_death_row(deleterr, library, instance, media_type, item):
    """Run the death row pass with one item that is tagged and still matches the rules."""
    plex_item = MagicMock()
    plex_item.ratingKey = 1001
    deleterr.media_server.find_item.return_value = plex_item
    deleterr._get_death_row_items = MagicMock(return_value=[plex_item])
    deleterr._get_deletion_candidates = MagicMock(return_value=[item])
    library = {**library, "leaving_soon": {"collection": {"name": "Leaving Soon"}}}

    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        result = deleterr._process_death_row(library, instance, media_type, [])

    return result[1]


class TestLeavingSoon:
    def test_movie_entry_and_files_are_deleted(self, deleterr):
        radarr = MagicMock()

        deleted = _run_death_row(deleterr, _movie_library(), radarr, "movie", dict(MOVIE))

        assert [m["title"] for m in deleted] == ["Movie A"]
        assert _writes(radarr) == MOVIE_WRITES

    def test_movie_list_exclusion_is_passed_on(self, deleterr):
        radarr = MagicMock()

        _run_death_row(
            deleterr, _movie_library(add_list_exclusion_on_delete=True), radarr, "movie", dict(MOVIE)
        )

        assert _writes(radarr) == MOVIE_WRITES_WITH_EXCLUSION

    def test_show_episodes_are_unmonitored_files_deleted_then_series(self, deleterr):
        sonarr = _sonarr()

        deleted = _run_death_row(deleterr, _show_library(), sonarr, "show", dict(SHOW))

        assert [s["title"] for s in deleted] == ["Show A"]
        assert _writes(sonarr) == SHOW_WRITES

    def test_show_list_exclusion_is_passed_on(self, deleterr):
        sonarr = _sonarr()

        _run_death_row(
            deleterr, _show_library(add_list_exclusion_on_delete=True), sonarr, "show", dict(SHOW)
        )

        assert _writes(sonarr) == SHOW_WRITES_WITH_EXCLUSION

    def test_seerr_is_updated_for_movies_and_shows(self, deleterr, cleaner):
        _run_death_row(deleterr, _seerr_library(_movie_library()), MagicMock(), "movie", dict(MOVIE))
        _run_death_row(deleterr, _seerr_library(_show_library()), _sonarr(), "show", dict(SHOW))

        assert cleaner.seerr.mark_as_deleted.call_args_list == [call(550, "movie"), call(1399, "tv")]

    def test_dry_run_sends_no_writes(self, deleterr, config, cleaner):
        config.settings["dry_run"] = True
        radarr, sonarr = MagicMock(), _sonarr()

        _run_death_row(deleterr, _movie_library(), radarr, "movie", dict(MOVIE))
        _run_death_row(deleterr, _show_library(), sonarr, "show", dict(SHOW))

        assert _writes(radarr) == []
        assert _writes(sonarr) == []
        cleaner.seerr.mark_as_deleted.assert_not_called()


# --------------------------------------------------------------------------- #
# --free-up
# --------------------------------------------------------------------------- #

@pytest.fixture
def on_demand(config, cleaner):
    with patch("app.on_demand.PlexMediaServer", return_value=MagicMock()), \
         patch("app.on_demand.MediaCleaner", return_value=cleaner), \
         patch("app.on_demand.NotificationManager", return_value=MagicMock()):
        return OnDemandCleaner(config)


def _free_up(on_demand, library, instance, media_type, item):
    entry = {"library": library, "instance": instance, "media_type": media_type, "queue": []}
    return on_demand._delete(entry, item)


class TestFreeUp:
    def test_movie_entry_and_files_are_deleted(self, on_demand):
        radarr = MagicMock()

        freed = _free_up(on_demand, _movie_library(), radarr, "movie", dict(MOVIE))

        assert freed == 1000
        assert _writes(radarr) == MOVIE_WRITES

    def test_movie_list_exclusion_is_passed_on(self, on_demand):
        radarr = MagicMock()

        _free_up(on_demand, _movie_library(add_list_exclusion_on_delete=True), radarr, "movie", dict(MOVIE))

        assert _writes(radarr) == MOVIE_WRITES_WITH_EXCLUSION

    def test_show_episodes_are_unmonitored_files_deleted_then_series(self, on_demand):
        sonarr = _sonarr()

        freed = _free_up(on_demand, _show_library(), sonarr, "show", dict(SHOW))

        assert freed == 5000
        assert _writes(sonarr) == SHOW_WRITES

    def test_show_list_exclusion_is_passed_on(self, on_demand):
        sonarr = _sonarr()

        _free_up(on_demand, _show_library(add_list_exclusion_on_delete=True), sonarr, "show", dict(SHOW))

        assert _writes(sonarr) == SHOW_WRITES_WITH_EXCLUSION

    def test_seerr_is_updated_for_movies_and_shows(self, on_demand, cleaner):
        _free_up(on_demand, _seerr_library(_movie_library()), MagicMock(), "movie", dict(MOVIE))
        _free_up(on_demand, _seerr_library(_show_library()), _sonarr(), "show", dict(SHOW))

        assert cleaner.seerr.mark_as_deleted.call_args_list == [call(550, "movie"), call(1399, "tv")]

    def test_dry_run_sends_no_writes(self, on_demand, cleaner):
        on_demand.is_dry_run = True
        radarr, sonarr = MagicMock(), _sonarr()

        _free_up(on_demand, _movie_library(), radarr, "movie", dict(MOVIE))
        _free_up(on_demand, _show_library(), sonarr, "show", dict(SHOW))

        assert _writes(radarr) == []
        assert _writes(sonarr) == []
        cleaner.seerr.mark_as_deleted.assert_not_called()


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def _validate(library):
    settings = {
        "plex": {"url": "http://localhost:32400", "token": "TOKEN"},
        "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        "sonarr": [{"name": "Sonarr", "url": "http://localhost:8989", "api_key": "KEY"}],
        "libraries": [library],
    }
    return Config(settings).validate_libraries()


@pytest.mark.parametrize("value", [True, False])
def test_list_exclusion_is_still_accepted_with_delete(value):
    with patch("app.config.hang_on_error", side_effect=SystemExit(1)):
        _validate(_movie_library(add_list_exclusion_on_delete=value))
        _validate(_show_library(add_list_exclusion_on_delete=value))
