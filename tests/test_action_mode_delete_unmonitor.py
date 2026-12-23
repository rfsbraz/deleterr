"""action_mode 'delete_unmonitor' unmonitors the item and deletes only its files (#233).

The entry stays in Radarr/Sonarr. If unmonitoring fails, no file is deleted, so
the item cannot be downloaded again and the next run retries it.
"""

import logging
from unittest.mock import MagicMock, call, patch

import pytest
from pyarr.exceptions import PyarrResourceNotFound, PyarrServerError

from app.config import Config
from app.constants import COLLECTION_GROUP_KEY
from app.logger import log_deletion
from app.media_cleaner import MediaCleaner, has_files, keeps_arr_entry
from app.modules.radarr import DRadarr
from app.modules.sonarr import DSonarr
from app.on_demand import OnDemandCleaner
from app.state import StateManager

MOVIE = {
    "id": 101,
    "title": "Movie A",
    "year": 2020,
    "tmdbId": 550,
    "imdbId": "tt0137523",
    "path": "/data/movies/Movie A",
    "sizeOnDisk": 1000,
    "movieFileId": 501,
    "alternateTitles": [],
}

SHOW = {
    "id": 201,
    "title": "Show A",
    "year": 2020,
    "tmdbId": 1399,
    "tvdbId": 81189,
    "path": "/data/tv/Show A",
    "statistics": {"sizeOnDisk": 5000, "episodeFileCount": 2},
    "alternateTitles": [],
}

# Episode 3 has no file, episodes 1 and 2 share a file.
EPISODES = [
    {"id": 1, "episodeFileId": 11},
    {"id": 2, "episodeFileId": 11},
    {"id": 3, "episodeFileId": 0},
]

MOVIE_WRITES = [call.unmonitor_movie(101), call.del_movie_file(501)]
SHOW_WRITES = [
    call.unmonitor_series(201),
    call.upd_episode_monitor([1, 2, 3], False),
    call.del_episode_file(11),
    call.del_episode_file(11),
]


def _writes(instance):
    """The calls that change something in Radarr/Sonarr, in order. Reads (get_*) and hashing are left out."""
    return [c for c in instance.mock_calls if not c[0].startswith(("get_", "__hash__"))]


def _movie_library(**extra):
    return {"name": "Movies", "radarr": "Radarr", "action_mode": "delete_unmonitor", **extra}


def _show_library(**extra):
    return {"name": "TV Shows", "sonarr": "Sonarr", "action_mode": "delete_unmonitor", **extra}


def _seerr_library(library):
    return {**library, "exclude": {"seerr": {"update_status": True}}}


def _sonarr():
    sonarr = MagicMock()
    sonarr.get_episode.return_value = [dict(e) for e in EPISODES]
    return sonarr


def _failing_radarr():
    radarr = MagicMock()
    radarr.unmonitor_movie.side_effect = PyarrServerError("Server Error", {})
    return radarr


def _failing_sonarr():
    sonarr = _sonarr()
    sonarr.unmonitor_series.side_effect = PyarrServerError("Server Error", {})
    return sonarr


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
    def test_movie_is_unmonitored_then_its_file_deleted(self, cleaner):
        radarr = MagicMock()

        cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 1, 10)

        assert _writes(radarr) == MOVIE_WRITES

    def test_movie_file_is_kept_when_unmonitor_fails(self, cleaner):
        radarr = _failing_radarr()

        with pytest.raises(PyarrServerError):
            cleaner.process_movie(_seerr_library(_movie_library()), radarr, dict(MOVIE), 1, 10)

        radarr.del_movie_file.assert_not_called()
        radarr.del_movie.assert_not_called()
        cleaner.seerr.mark_as_deleted.assert_not_called()

    def test_movie_file_already_gone_is_not_an_error(self, cleaner):
        radarr = MagicMock()
        radarr.del_movie_file.side_effect = PyarrResourceNotFound("Not Found")

        cleaner.process_movie(_seerr_library(_movie_library()), radarr, dict(MOVIE), 1, 10)

        assert _writes(radarr) == MOVIE_WRITES
        cleaner.seerr.mark_as_deleted.assert_called_once_with(550, "movie")

    def test_movie_file_id_from_older_radarr_versions(self, cleaner):
        """Older Radarr versions send the file id only inside movieFile."""
        radarr = MagicMock()
        movie = {key: value for key, value in MOVIE.items() if key != "movieFileId"}

        cleaner.process_movie(_movie_library(), radarr, {**movie, "movieFile": {"id": 501}}, 1, 10)

        assert _writes(radarr) == MOVIE_WRITES

    def test_seerr_is_not_updated_when_the_file_cannot_be_deleted(self, cleaner):
        radarr = MagicMock()
        radarr.del_movie_file.side_effect = PyarrServerError("file is in use", {})

        with pytest.raises(PyarrServerError):
            cleaner.process_movie(_seerr_library(_movie_library()), radarr, dict(MOVIE), 1, 10)

        cleaner.seerr.mark_as_deleted.assert_not_called()

    def test_movie_without_file_is_only_unmonitored(self, cleaner):
        radarr = MagicMock()

        cleaner.process_movie(_movie_library(), radarr, {**MOVIE, "movieFileId": 0}, 1, 10)

        assert _writes(radarr) == [call.unmonitor_movie(101)]

    def test_show_is_unmonitored_then_its_files_deleted_and_the_entry_kept(self, cleaner):
        sonarr = _sonarr()

        cleaner.process_show(_show_library(), sonarr, dict(SHOW), 1, 10)

        assert _writes(sonarr) == SHOW_WRITES

    def test_show_files_are_kept_when_unmonitor_fails(self, cleaner):
        sonarr = _failing_sonarr()

        with pytest.raises(PyarrServerError):
            cleaner.process_show(_seerr_library(_show_library()), sonarr, dict(SHOW), 1, 10)

        assert _writes(sonarr) == [call.unmonitor_series(201)]
        cleaner.seerr.mark_as_deleted.assert_not_called()

    def test_show_with_a_file_in_use_is_retried(self, cleaner):
        sonarr = _sonarr()
        sonarr.del_episode_file.side_effect = PyarrServerError("file is in use", {})

        assert cleaner.delete_series(sonarr, dict(SHOW), keep_entry=True) is False

        sonarr.del_series.assert_not_called()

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


def _death_row(deleterr, library, instance, media_type, candidates):
    """Run the death row pass with one tagged Plex item (ratingKey 1001) and the given candidates.

    Returns (saved_space, deleted, preview, saved, prior, foreign).
    """
    plex_item = MagicMock()
    plex_item.ratingKey = 1001
    deleterr.media_server.find_item.return_value = plex_item
    deleterr._get_death_row_items = MagicMock(return_value=[plex_item])
    deleterr._get_deletion_candidates = MagicMock(return_value=candidates)
    library = {**library, "leaving_soon": {"collection": {"name": "Leaving Soon"}}}

    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        return deleterr._process_death_row(library, instance, media_type, [])


def _run_death_row(deleterr, library, instance, media_type, item):
    """Run the death row pass with one item that is tagged and still matches the rules."""
    return _death_row(deleterr, library, instance, media_type, [item])[1]


class TestLeavingSoon:
    def test_movie_is_unmonitored_then_its_file_deleted(self, deleterr):
        radarr = MagicMock()

        deleted = _run_death_row(deleterr, _movie_library(), radarr, "movie", dict(MOVIE))

        assert [m["title"] for m in deleted] == ["Movie A"]
        assert _writes(radarr) == MOVIE_WRITES

    def test_movie_stays_on_death_row_when_unmonitor_fails(self, deleterr):
        radarr = _failing_radarr()

        _, deleted, preview, *_ = _death_row(deleterr, _movie_library(), radarr, "movie", [dict(MOVIE)])

        assert deleted == []
        assert [m["title"] for m in preview] == ["Movie A"]
        radarr.del_movie_file.assert_not_called()
        deleterr.state_manager.remove_items.assert_not_called()

    def test_rest_of_a_collection_is_left_alone_when_unmonitor_fails(self, deleterr):
        """keep_collections_together: nothing is half deleted, and every member stays tagged."""
        radarr = _failing_radarr()
        movies = [
            {**MOVIE, "id": key, "title": title, "tmdbId": key, COLLECTION_GROUP_KEY: "Trilogy"}
            for key, title in ((1, "Part 1"), (2, "Part 2"))
        ]
        plex_items = {key: MagicMock(ratingKey=key) for key in (1, 2)}
        deleterr.media_server.find_item.side_effect = lambda _library, **kw: plex_items[kw["tmdb_id"]]
        deleterr._get_death_row_items = MagicMock(return_value=list(plex_items.values()))
        deleterr._get_deletion_candidates = MagicMock(return_value=movies)
        library = _movie_library(
            keep_collections_together=True, leaving_soon={"collection": {"name": "Leaving Soon"}}
        )

        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _, deleted, preview, *_ = deleterr._process_death_row(library, radarr, "movie", [])

        assert deleted == []
        assert _writes(radarr) == [call.unmonitor_movie(1)]
        assert {m["title"] for m in preview} == {"Part 1", "Part 2"}

    def test_show_is_unmonitored_then_its_files_deleted_and_the_entry_kept(self, deleterr):
        sonarr = _sonarr()

        deleted = _run_death_row(deleterr, _show_library(), sonarr, "show", dict(SHOW))

        assert [s["title"] for s in deleted] == ["Show A"]
        assert _writes(sonarr) == SHOW_WRITES

    def test_show_stays_on_death_row_when_unmonitor_fails(self, deleterr):
        sonarr = _failing_sonarr()

        _, deleted, preview, *_ = _death_row(deleterr, _show_library(), sonarr, "show", [dict(SHOW)])

        assert deleted == []
        assert [s["title"] for s in preview] == ["Show A"]
        assert _writes(sonarr) == [call.unmonitor_series(201)]

    @pytest.mark.parametrize("action_mode", ["delete", "delete_unmonitor"])
    def test_deleted_item_is_not_reported_as_saved_next_run(self, deleterr, tmp_path, action_mode):
        """Plex may still list a movie after its file is gone. That is not a save, in either mode."""
        deleterr.state_manager = StateManager(state_file=str(tmp_path / "state.json"))
        deleterr.state_manager.set_tagged_dates("Movies", {"1001": "2026-01-01T00:00:00"})
        deleterr.media_server.get_guids.return_value = {"tmdb_id": 550}
        library = _movie_library(action_mode=action_mode)
        radarr = MagicMock()
        radarr.get_movies.return_value = [dict(MOVIE)]

        _, deleted, *_ = _death_row(deleterr, library, radarr, "movie", [dict(MOVIE)])
        radarr.get_movies.return_value = [{**MOVIE, "movieFileId": 0}] if action_mode == "delete_unmonitor" else []
        _, _, _, saved, *_ = _death_row(deleterr, library, radarr, "movie", [])

        assert [m["title"] for m in deleted] == ["Movie A"]
        assert saved == []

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
    def test_movie_is_unmonitored_then_its_file_deleted(self, on_demand):
        radarr = MagicMock()

        freed = _free_up(on_demand, _movie_library(), radarr, "movie", dict(MOVIE))

        assert freed == 1000
        assert _writes(radarr) == MOVIE_WRITES

    def test_movie_does_not_count_when_unmonitor_fails(self, on_demand):
        radarr = _failing_radarr()

        assert _free_up(on_demand, _movie_library(), radarr, "movie", dict(MOVIE)) is None
        radarr.del_movie_file.assert_not_called()

    def test_show_is_unmonitored_then_its_files_deleted_and_the_entry_kept(self, on_demand):
        sonarr = _sonarr()

        freed = _free_up(on_demand, _show_library(), sonarr, "show", dict(SHOW))

        assert freed == 5000
        assert _writes(sonarr) == SHOW_WRITES

    def test_show_does_not_count_when_unmonitor_fails(self, on_demand):
        sonarr = _failing_sonarr()

        assert _free_up(on_demand, _show_library(), sonarr, "show", dict(SHOW)) is None
        assert _writes(sonarr) == [call.unmonitor_series(201)]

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
# Candidates
# --------------------------------------------------------------------------- #

def _candidates(cleaner, library, all_data, **instance):
    cleaner.get_plex_item = MagicMock(return_value=MagicMock())
    cleaner.is_movie_actionable = MagicMock(return_value=True)
    return list(cleaner.process_library_rules({**library, "sort": {}}, MagicMock(), all_data, {}, {}, **instance))


NO_FILE_MOVIE = {**MOVIE, "id": 102, "title": "Movie B", "movieFileId": 0}
NO_FILE_SHOW = {**SHOW, "id": 202, "title": "Show B", "statistics": {"sizeOnDisk": 0, "episodeFileCount": 0}}


class TestCandidates:
    def test_items_without_files_are_skipped(self, cleaner):
        """Entries left by an earlier run must not come back as candidates, even if Plex still lists them."""
        movies = _candidates(cleaner, _movie_library(), [dict(MOVIE), dict(NO_FILE_MOVIE)])
        shows = _candidates(cleaner, _show_library(), [dict(SHOW), dict(NO_FILE_SHOW)])

        assert [m["title"] for m in movies] == ["Movie A"]
        assert [s["title"] for s in shows] == ["Show A"]

    def test_delete_still_considers_items_without_files(self, cleaner):
        library = {**_movie_library(), "action_mode": "delete"}

        movies = _candidates(cleaner, library, [dict(MOVIE), dict(NO_FILE_MOVIE)])

        assert [m["title"] for m in movies] == ["Movie A", "Movie B"]

    @pytest.mark.parametrize(
        "media_data, expected",
        [
            ({"movieFileId": 501}, True),
            ({"movieFileId": 0}, False),
            ({}, False),
            ({"movieFile": {"id": 501}}, True),
            ({"movieFile": None}, False),
            ({"statistics": None}, False),
            ({"statistics": {"episodeFileCount": 3}}, True),
            ({"statistics": {"episodeFileCount": 0}}, False),
        ],
    )
    def test_has_files(self, media_data, expected):
        assert has_files(media_data) is expected

    def test_keeps_arr_entry(self):
        assert keeps_arr_entry(_movie_library()) is True
        assert keeps_arr_entry({"action_mode": "delete"}) is False


# --------------------------------------------------------------------------- #
# Several rules that match the same item
# --------------------------------------------------------------------------- #

class TestOverlappingRules:
    """The entry still exists after the first rule, so a second rule must not count or remove it."""

    @pytest.fixture(params=["delete_unmonitor", "delete"])
    def second_mode(self, request):
        return {"action_mode": request.param}

    def test_second_rule_skips_the_movie(self, cleaner, second_mode):
        radarr = MagicMock()
        cleaner.process_movie(_movie_library(), radarr, dict(MOVIE), 0, 10)

        fresh = {**MOVIE, "movieFileId": 0, "sizeOnDisk": 0}

        assert _candidates(cleaner, _movie_library(**second_mode), [fresh], radarr_instance=radarr) == []

    def test_second_rule_skips_the_show(self, cleaner, second_mode):
        """Sonarr's series list is fetched once per run, so it still shows the deleted files."""
        sonarr = _sonarr()
        cleaner.process_show(_show_library(), sonarr, dict(SHOW), 0, 10)

        assert _candidates(cleaner, _show_library(**second_mode), [dict(SHOW)], sonarr_instance=sonarr) == []

    def test_same_id_on_another_instance_is_not_skipped(self, cleaner):
        cleaner.process_movie(_movie_library(), MagicMock(), dict(MOVIE), 0, 10)

        assert len(_candidates(cleaner, _movie_library(), [dict(MOVIE)], radarr_instance=MagicMock())) == 1

    def test_show_with_a_file_in_use_is_not_skipped(self, cleaner):
        sonarr = _sonarr()
        sonarr.del_episode_file.side_effect = PyarrServerError("file is in use", {})
        cleaner.delete_series(sonarr, dict(SHOW), keep_entry=True)

        assert len(_candidates(cleaner, _show_library(), [dict(SHOW)], sonarr_instance=sonarr)) == 1

    @staticmethod
    def _free_up_disk(on_demand, instance, media_type, target, *queues):
        """Run --free-up on one disk with a queue per (library, items). Returns the disk."""
        disk = {
            "path": "/data", "free_space": 0, "target": target, "deficit": target, "instance": instance,
            "libraries": [
                {"library": library, "instance": instance, "media_type": media_type, "queue": items}
                for library, items in queues
            ],
        }
        on_demand._process_disk(disk)
        return disk

    def test_free_up_counts_a_movie_once_and_goes_on_to_the_next(self, on_demand, second_mode):
        radarr = MagicMock()
        next_movie = {**MOVIE, "id": 102, "title": "Movie B", "movieFileId": 502}

        disk = self._free_up_disk(
            on_demand, radarr, "movie", 2000,
            (_movie_library(), [dict(MOVIE), next_movie]),
            (_movie_library(**second_mode), [dict(MOVIE)]),
        )

        assert disk["freed"] == 2000
        assert [i.title for i in on_demand.run_result.deleted_items] == ["Movie A", "Movie B"]
        assert _writes(radarr) == MOVIE_WRITES + [call.unmonitor_movie(102), call.del_movie_file(502)]

    def test_free_up_counts_a_show_once(self, on_demand, second_mode):
        sonarr = _sonarr()

        disk = self._free_up_disk(
            on_demand, sonarr, "show", 10000,
            (_show_library(), [dict(SHOW)]),
            (_show_library(**second_mode), [dict(SHOW)]),
        )

        assert disk["freed"] == 5000
        assert _writes(sonarr) == SHOW_WRITES

    def test_free_up_does_not_split_a_collection_after_a_failure(self, on_demand):
        """The second rule tries the failed movie again, so it stops there and keeps the rest too."""
        radarr = _failing_radarr()
        movies = [{**MOVIE, "id": key, COLLECTION_GROUP_KEY: "Trilogy"} for key in (1, 2)]

        disk = self._free_up_disk(
            on_demand, radarr, "movie", 9000,
            (_movie_library(), [dict(m) for m in movies]),
            (_movie_library(), [dict(m) for m in movies]),
        )

        assert disk["freed"] == 0
        assert _writes(radarr) == [call.unmonitor_movie(1), call.unmonitor_movie(1)]


# --------------------------------------------------------------------------- #
# Radarr and Sonarr calls
# --------------------------------------------------------------------------- #

def test_radarr_unmonitors_through_the_movie_editor():
    radarr = DRadarr("Radarr", "http://localhost:7878", "KEY")
    radarr.instance = MagicMock()

    radarr.unmonitor_movie(101)
    radarr.del_movie_file(501)

    assert radarr.instance.mock_calls == [
        call.http_utils.request(
            "movie/editor",
            method="PUT",
            json_data={"movieIds": [101], "monitored": False},
        ),
        call.movie_file.delete(501),
    ]


def test_sonarr_unmonitors_a_fresh_copy_of_the_series_and_its_seasons():
    """Seerr re-monitors requested seasons, and Sonarr only re-monitors episodes when a season's flag changes."""
    sonarr = DSonarr("Sonarr", "http://localhost:8989", "KEY")
    sonarr.instance = MagicMock()
    sonarr.instance.series.get.return_value = {
        "id": 201,
        "title": "Show A",
        "monitored": True,
        "seasons": [{"seasonNumber": 0, "monitored": False}, {"seasonNumber": 1, "monitored": True}],
    }

    sonarr.unmonitor_series(201)

    assert sonarr.instance.mock_calls == [
        call.series.get(201),
        call.series.update({
            "id": 201,
            "title": "Show A",
            "monitored": False,
            "seasons": [{"seasonNumber": 0, "monitored": False}, {"seasonNumber": 1, "monitored": False}],
        }),
    ]


# --------------------------------------------------------------------------- #
# Config and logs
# --------------------------------------------------------------------------- #

def _validate(library):
    settings = {
        "plex": {"url": "http://localhost:32400", "token": "TOKEN"},
        "radarr": [{"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}],
        "sonarr": [{"name": "Sonarr", "url": "http://localhost:8989", "api_key": "KEY"}],
        "libraries": [library],
    }
    return Config(settings).validate_libraries()


def test_mode_is_accepted_for_movies_and_shows():
    with patch("app.config.hang_on_error", side_effect=SystemExit(1)):
        assert _validate(_movie_library())
        assert _validate(_show_library())


def _rejection(library):
    with patch("app.config.hang_on_error", side_effect=SystemExit(1)) as hang, pytest.raises(SystemExit):
        _validate(library)
    return hang.call_args.args[0]


def test_list_exclusion_is_rejected():
    """The entry stays in Radarr, so there is nothing a list could add again."""
    message = _rejection(_movie_library(add_list_exclusion_on_delete=True))

    assert message == (
        "'add_list_exclusion_on_delete' can only be set when action_mode is 'delete', "
        "not 'delete_unmonitor', for library 'Movies'."
    )


def test_sonarr_list_exclusion_is_rejected_with_delete_unmonitor():
    """The series stays in Sonarr, so there is nothing a list could add again."""
    message = _rejection(_show_library(add_list_exclusion_on_delete=True))

    assert message == (
        "'add_list_exclusion_on_delete' can only be set when action_mode is 'delete', "
        "not 'delete_unmonitor', for library 'TV Shows'."
    )


def test_list_exclusion_that_is_off_is_accepted():
    with patch("app.config.hang_on_error", side_effect=SystemExit(1)):
        assert _validate(_movie_library(add_list_exclusion_on_delete=False))
        assert _validate(_show_library(add_list_exclusion_on_delete=False))


def test_unknown_mode_lists_the_valid_ones():
    message = _rejection(_movie_library(action_mode="unmonitor"))

    assert message.endswith("it should be one of: 'delete', 'delete_unmonitor', 'move'.")


@pytest.mark.parametrize(
    "is_dry_run, expected",
    [
        (False, "Unmonitoring and deleting the files of movie 'Movie A'"),
        (True, "[DRY-RUN] Would have unmonitored and deleted the files of movie 'Movie A'"),
    ],
)
def test_log_says_the_entry_is_unmonitored(is_dry_run, expected, caplog):
    with caplog.at_level(logging.INFO):
        log_deletion("Movie A", 1000, "movie", is_dry_run, unmonitor=True)

    assert expected in caplog.text
