"""deleterr --apply executes a dry-run plan (#349). Services are faked, titles are made up."""

import json
import sys
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app import deleterr
from app.deleterr import Deleterr
from app.media_cleaner import MediaCleaner
from app.plan import PlanError, load_plan, match_plan
from app.report import DryRunReport

NOW = datetime.now()

FILMS = {
    1: ("Old Western", 900, 400),
    2: ("Dusty Comedy", 900, None),
    3: ("Another Old", 900, None),
}

SHOWS = {
    11: ("Old Show", 900, 400),
    12: ("Dusty Show", 900, None),
}


def plex_item(key, title, kind):
    guid = "tmdb" if kind == "movie" else "tvdb"
    return MagicMock(
        guid=f"plex://{kind}/{key}",
        guids=[MagicMock(id=f"{guid}://{key}")],
        ratingKey=key,
        title=title,
        year=2001,
        collections=[],
        genres=[],
        labels=[],
        studio=None,
        addedAt=NOW - timedelta(days=900),
        isPartialObject=lambda: False,
    )


def movie_library(**extra):
    library = {
        "name": "Films",
        "radarr": "Radarr Test",
        "action_mode": "delete",
        "last_watched_threshold": 180,
        "added_at_threshold": 30,
        "max_actions_per_run": 10,
    }
    library.update(extra)
    return library


def show_library(**extra):
    library = {
        "name": "Series",
        "sonarr": "Sonarr Test",
        "action_mode": "delete",
        "last_watched_threshold": 180,
        "added_at_threshold": 30,
        "max_actions_per_run": 10,
    }
    library.update(extra)
    return library


def movies():
    return [
        {
            "id": key, "title": title, "year": 2001, "alternateTitles": [], "movieFileId": 1,
            "tmdbId": key, "imdbId": f"tt{key:07d}", "sizeOnDisk": 1000 * key,
            "path": f"/movies/{title}",
        }
        for key, (title, *_rest) in FILMS.items()
    ]


def series():
    return [
        {
            "id": key, "title": title, "year": 2001, "alternateTitles": [], "tvdbId": key,
            "imdbId": f"tt{key:07d}", "path": f"/tv/{title}",
            "statistics": {"sizeOnDisk": 1000 * key, "episodeFileCount": 1, "episodeCount": 1},
            "seasons": [], "added": (NOW - timedelta(days=900)).isoformat() + "Z",
            "status": "ended", "ended": True, "seriesType": "standard",
        }
        for key, (title, *_rest) in SHOWS.items()
    ]


def build_movie(library=None, dry_run=False, films=FILMS):
    library = library or movie_library()
    config = MagicMock(settings={
        "dry_run": dry_run,
        "plex": {"url": "http://plex.invalid", "token": "t"},
        "radarr": [{"name": "Radarr Test", "url": "http://radarr.invalid", "api_key": "k"}],
        "sonarr": [],
        "libraries": [library],
        "scheduler": {"enabled": False},
    })
    items = [plex_item(key, title, "movie") for key, (title, *_rest) in films.items()]
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = items
    radarr = MagicMock()
    radarr.get_disk_space.return_value = []
    radarr.get_movies.return_value = [
        movie for movie in movies() if movie["id"] in films
    ]
    radarr.get_commands.return_value = []
    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)
    cleaner.get_plex_library = MagicMock(return_value=plex_library)
    cleaner.watch_provider = MagicMock()
    cleaner.watch_provider.get_activity.return_value = {
        f"plex://movie/{key}": {"last_watched": NOW - timedelta(days=watched), "title": films[key][0], "year": 2001}
        for key, (*_rest, watched) in films.items() if watched is not None
    }
    return config, cleaner, radarr


def build_show(library=None, dry_run=False):
    library = library or show_library()
    config = MagicMock(settings={
        "dry_run": dry_run,
        "plex": {"url": "http://plex.invalid", "token": "t"},
        "radarr": [],
        "sonarr": [{"name": "Sonarr Test", "url": "http://sonarr.invalid", "api_key": "k"}],
        "libraries": [library],
        "scheduler": {"enabled": False},
    })
    items = [plex_item(key, title, "show") for key, (title, *_rest) in SHOWS.items()]
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = items
    sonarr = MagicMock()
    sonarr.get_disk_space.return_value = []
    sonarr.get_series.return_value = series()
    sonarr.get_episode.return_value = [{"id": 10, "episodeFileId": 5}]
    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)
    cleaner.get_plex_library = MagicMock(return_value=plex_library)
    cleaner.watch_provider = MagicMock()
    cleaner.watch_provider.get_activity.return_value = {
        f"plex://show/{key}": {"last_watched": NOW - timedelta(days=watched), "title": SHOWS[key][0], "year": 2001}
        for key, (*_rest, watched) in SHOWS.items() if watched is not None
    }
    return config, cleaner, sonarr


def plan_from_movie_run(library=None):
    report = DryRunReport()
    config, cleaner, radarr = build_movie(library=library, dry_run=True)
    with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
            patch("app.deleterr.PlexMediaServer"), patch("app.deleterr.StateManager"), \
            patch("app.deleterr.NotificationManager"), \
            patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
        Deleterr(config, report=report)
    return report.to_dict()


def plan_from_show_run(library=None):
    report = DryRunReport()
    config, cleaner, sonarr = build_show(library=library, dry_run=True)
    with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
            patch("app.deleterr.PlexMediaServer"), patch("app.deleterr.StateManager"), \
            patch("app.deleterr.NotificationManager"), \
            patch("app.deleterr.DRadarr"), patch("app.deleterr.DSonarr", return_value=sonarr):
        Deleterr(config, report=report)
    return report.to_dict()


def apply_movies(plan, library=None, dry_run=False, setup=None):
    config, cleaner, radarr = build_movie(library=library, dry_run=dry_run)
    if setup:
        setup(config, cleaner, radarr)
    matched = match_plan(plan, config.settings)
    with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
            patch("app.deleterr.PlexMediaServer"), patch("app.deleterr.StateManager"), \
            patch("app.deleterr.NotificationManager") as notifications, \
            patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
        instance = Deleterr(config, plan=matched)
    return instance, radarr, notifications


def apply_shows(plan, library=None, dry_run=False, setup=None):
    config, cleaner, sonarr = build_show(library=library, dry_run=dry_run)
    if setup:
        setup(config, cleaner, sonarr)
    matched = match_plan(plan, config.settings)
    with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
            patch("app.deleterr.PlexMediaServer"), patch("app.deleterr.StateManager"), \
            patch("app.deleterr.NotificationManager") as notifications, \
            patch("app.deleterr.DRadarr"), patch("app.deleterr.DSonarr", return_value=sonarr):
        instance = Deleterr(config, plan=matched)
    return instance, sonarr, notifications


def write_plan(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


class TestPlanFile:
    def test_dry_run_report_is_a_versioned_plan_with_ids(self):
        document = plan_from_movie_run()

        assert document["plan_version"] == 1
        assert document["dry_run"] is True
        films = document["libraries"][0]
        assert films["action_mode"] == "delete"
        western = next(item for item in films["would_delete"] if item["title"] == "Old Western")
        assert western["arr_id"] == 1
        assert western["tmdb_id"] == 1
        assert western["imdb_id"] == "tt0000001"
        assert films["would_move"] == []

    def test_existing_report_fields_stay_in_place(self):
        document = plan_from_movie_run()
        films = document["libraries"][0]

        assert {"name", "type", "instance", "leaving_soon", "would_delete", "would_move", "next_up", "kept", "notes"} <= set(films)
        assert films["would_delete"][0]["title"]
        assert "matched" in films["would_delete"][0]
        assert "size_bytes" in films["would_delete"][0]

    def test_missing_plan_version_is_rejected(self, tmp_path):
        path = write_plan(tmp_path / "plan.json", {"dry_run": True, "libraries": []})

        with pytest.raises(PlanError, match="plan_version"):
            load_plan(path)

    def test_wrong_plan_version_is_rejected(self, tmp_path):
        path = write_plan(tmp_path / "plan.json", {"plan_version": 99, "libraries": []})

        with pytest.raises(PlanError, match="plan_version"):
            load_plan(path)

    def test_malformed_json_is_rejected(self, tmp_path):
        path = tmp_path / "plan.json"
        path.write_text("{", encoding="utf-8")

        with pytest.raises(PlanError, match="not valid JSON"):
            load_plan(path)

    def test_missing_file_is_rejected(self, tmp_path):
        with pytest.raises(PlanError, match="does not exist"):
            load_plan(tmp_path / "missing.json")


class TestMatchPlan:
    def test_library_from_another_instance_is_refused(self):
        document = plan_from_movie_run()
        settings = {"libraries": [movie_library(radarr="Other Radarr")]}

        with pytest.raises(PlanError, match="instance"):
            match_plan(document, settings)

    def test_changed_action_mode_is_refused(self):
        document = plan_from_movie_run()
        settings = {"libraries": [movie_library(action_mode="delete_unmonitor")]}

        with pytest.raises(PlanError, match="action_mode"):
            match_plan(document, settings)

    def test_unknown_library_is_refused(self):
        document = plan_from_movie_run()

        with pytest.raises(PlanError, match="not in the current config"):
            match_plan(document, {"libraries": [movie_library(name="Other")]})

    def test_changed_type_is_refused(self):
        document = plan_from_movie_run()
        settings = {"libraries": [show_library(name="Films")]}

        with pytest.raises(PlanError, match="type"):
            match_plan(document, settings)

    def test_invalid_arr_id_is_rejected(self, tmp_path):
        document = {
            "plan_version": 1,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "delete",
                "would_delete": [{"title": "Old Western", "arr_id": True}],
                "would_move": [],
            }],
        }
        path = write_plan(tmp_path / "plan.json", document)

        with pytest.raises(PlanError, match="arr_id"):
            match_plan(load_plan(path), {"libraries": [movie_library()]})

    def test_plan_for_one_library_id_does_not_authorize_a_sibling(self):
        primary = movie_library(id="primary")
        secondary = movie_library(id="secondary", radarr="Radarr Other")
        document = plan_from_movie_run(primary)
        document["libraries"][0]["id"] = "primary"
        matched = match_plan(document, {"libraries": [primary, secondary]})

        assert matched.has_library(primary)
        assert not matched.has_library(secondary)


class TestApplyMovies:
    def test_delete_only_planned_titles(self):
        plan = plan_from_movie_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 1
        ]

        instance, radarr, _ = apply_movies(plan)

        radarr.del_movie.assert_called_once()
        assert radarr.del_movie.call_args[0][0] == 1
        assert [item["arr_id"] for item in instance.plan.applied] == [1]
        assert instance.plan.skipped == []

    def test_titles_missing_from_the_plan_are_never_deleted(self):
        plan = plan_from_movie_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 1
        ]

        _, radarr, _ = apply_movies(plan)

        deleted_ids = [call.args[0] for call in radarr.del_movie.call_args_list]
        assert deleted_ids == [1]
        assert 2 not in deleted_ids and 3 not in deleted_ids

    def test_delete_unmonitor_unmonitors_and_deletes_the_file(self):
        library = movie_library(action_mode="delete_unmonitor")
        plan = plan_from_movie_run(library)

        _, radarr, _ = apply_movies(plan, library=library)

        radarr.unmonitor_movie.assert_called()
        radarr.del_movie_file.assert_called()
        radarr.del_movie.assert_not_called()

    def test_move_sends_planned_movies_to_the_archive(self):
        library = movie_library(action_mode="move", move={"root_folder": "/data/archive/movies"})
        plan = plan_from_movie_run(library)
        planned_ids = {item["arr_id"] for item in plan["libraries"][0]["would_move"]}

        def finish_move(config, cleaner, radarr):
            def movie_by_id(movie_id):
                movie = next(item for item in movies() if item["id"] == movie_id)
                return {
                    **movie,
                    "path": f"/data/archive/movies/{movie['title']}",
                    "movieFile": {"path": f"/data/archive/movies/{movie['title']}/{movie['title']}.mkv"},
                }

            radarr.get_movie_by_id.side_effect = movie_by_id
            radarr.get_commands.return_value = [
                {"name": "BulkMoveMovie", "status": "completed", "body": {"movies": [{"movieId": movie_id}]}}
                for movie_id in planned_ids
            ]
            state = MagicMock()
            state.get_archive_moves.return_value = {}
            cleaner.state_manager = state

        _, radarr, _ = apply_movies(plan, library=library, setup=finish_move)

        moved_ids = [call.args[0] for call in radarr.move_movie.call_args_list]
        assert set(moved_ids) == planned_ids
        radarr.del_movie.assert_not_called()

    def test_watched_plan_item_is_skipped(self):
        plan = plan_from_movie_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 1
        ]

        def now_watched(config, cleaner, radarr):
            cleaner.watch_provider.get_activity.return_value["plex://movie/1"] = {
                "last_watched": NOW - timedelta(days=2), "title": "Old Western", "year": 2001,
            }

        instance, radarr, _ = apply_movies(plan, setup=now_watched)

        radarr.del_movie.assert_not_called()
        assert instance.plan.skipped[0]["arr_id"] == 1
        assert instance.plan.skipped[0]["reason"]

    def test_excluded_plan_item_is_skipped(self):
        plan = plan_from_movie_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 1
        ]
        library = movie_library(exclude={"titles": ["Old Western"]})

        instance, radarr, _ = apply_movies(plan, library=library)

        radarr.del_movie.assert_not_called()
        assert "exclude.titles" in instance.plan.skipped[0]["reason"]

    def test_missing_plan_item_is_skipped(self):
        plan = plan_from_movie_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 1
        ]

        def gone(config, cleaner, radarr):
            radarr.get_movies.return_value = [movie for movie in movies() if movie["id"] != 1]

        instance, radarr, _ = apply_movies(plan, setup=gone)

        radarr.del_movie.assert_not_called()
        assert instance.plan.skipped[0]["reason"] == "missing from Radarr"

    def test_dry_run_apply_changes_nothing(self):
        plan = plan_from_movie_run()

        _, radarr, _ = apply_movies(plan, dry_run=True)

        radarr.del_movie.assert_not_called()
        radarr.del_movie_file.assert_not_called()
        radarr.move_movie.assert_not_called()

    def test_unfinished_show_delete_is_a_failure_not_a_stale_skip(self):
        from pyarr.exceptions import PyarrServerError

        plan = plan_from_show_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 11
        ]

        def lock_file(config, cleaner, sonarr):
            sonarr.del_episode_file.side_effect = PyarrServerError("file is locked", {})

        instance, sonarr, _ = apply_shows(plan, setup=lock_file)

        sonarr.del_series.assert_not_called()
        assert instance.plan.applied == []
        assert instance.plan.failures
        assert instance.library_failures

    def test_empty_plan_deletes_nothing(self):
        plan = plan_from_movie_run()
        plan["libraries"][0]["would_delete"] = []
        plan["libraries"][0]["would_move"] = []

        instance, radarr, _ = apply_movies(plan)

        radarr.del_movie.assert_not_called()
        assert instance.plan.applied == []
        assert instance.plan.skipped == []


class TestApplyShows:
    def test_delete_only_planned_shows(self):
        plan = plan_from_show_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 11
        ]

        instance, sonarr, _ = apply_shows(plan)

        sonarr.del_series.assert_called_once()
        assert sonarr.del_series.call_args[0][0] == 11
        assert [item["arr_id"] for item in instance.plan.applied] == [11]

    def test_shows_missing_from_the_plan_are_never_deleted(self):
        plan = plan_from_show_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 11
        ]

        _, sonarr, _ = apply_shows(plan)

        deleted_ids = [call.args[0] for call in sonarr.del_series.call_args_list]
        assert deleted_ids == [11]

    def test_delete_unmonitor_unmonitors_and_deletes_episode_files(self):
        library = show_library(action_mode="delete_unmonitor")
        plan = plan_from_show_run(library)

        _, sonarr, _ = apply_shows(plan, library=library)

        sonarr.unmonitor_series.assert_called()
        sonarr.del_episode_file.assert_called()
        sonarr.del_series.assert_not_called()

    def test_move_sends_planned_shows_to_the_archive(self):
        library = show_library(action_mode="move", move={"root_folder": "/data/archive/tv"})
        plan = plan_from_show_run(library)
        planned_ids = {item["arr_id"] for item in plan["libraries"][0]["would_move"]}

        def finish_move(config, cleaner, sonarr):
            def series_by_id(series_id):
                show = next(item for item in series() if item["id"] == series_id)
                return {**show, "path": f"/data/archive/tv/{show['title']}"}

            sonarr.get_series_by_id.side_effect = series_by_id
            state = MagicMock()
            state.get_archive_moves.return_value = {}
            cleaner.state_manager = state

        _, sonarr, _ = apply_shows(plan, library=library, setup=finish_move)

        moved_ids = [call.args[0] for call in sonarr.move_series.call_args_list]
        assert set(moved_ids) == planned_ids
        sonarr.del_series.assert_not_called()

    def test_plan_report_includes_sonarr_ids(self):
        document = plan_from_show_run()
        show = document["libraries"][0]["would_delete"][0]

        assert document["libraries"][0]["type"] == "show"
        assert show["arr_id"] in SHOWS
        assert show["tvdb_id"] == show["arr_id"]


class TestApplyCommand:
    @pytest.fixture
    def cli(self, monkeypatch, tmp_path):
        config = MagicMock()
        config.settings = {
            "dry_run": True,
            "libraries": [movie_library()],
            "scheduler": {"enabled": True},
        }
        created = {}

        def fake_deleterr(cfg, report=None, plan=None):
            created["plan"] = plan
            created["dry_run"] = cfg.settings.get("dry_run")
            return MagicMock(has_fatal_errors=MagicMock(return_value=False), library_failures=[])

        monkeypatch.setattr(deleterr, "load_config", MagicMock(return_value=config))
        monkeypatch.setattr(deleterr, "Deleterr", MagicMock(side_effect=fake_deleterr))
        monkeypatch.setattr(deleterr, "acquire_instance_lock", MagicMock(return_value=True))
        monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
        monkeypatch.setattr(deleterr.logger, "error", MagicMock())

        def invoke(*argv):
            monkeypatch.setattr(sys, "argv", ["deleterr", *argv])
            try:
                deleterr.main()
                return 0
            except SystemExit as exit_info:
                return exit_info.code

        invoke.created, invoke.config, invoke.tmp = created, config, tmp_path
        return invoke

    def _valid_plan(self):
        return {
            "plan_version": 1,
            "dry_run": True,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "delete",
                "would_delete": [{"title": "Old Western", "year": 2001, "arr_id": 1}],
                "would_move": [],
            }],
        }

    def test_apply_runs_once_and_deletes_the_plan_file(self, cli):
        path = write_plan(cli.tmp / "plan.json", self._valid_plan())

        assert cli("--apply", str(path)) == 0

        assert cli.created["dry_run"] is False
        assert cli.created["plan"] is not None
        assert not path.exists()
        deleterr.acquire_instance_lock.assert_called_once()

    def test_dry_run_apply_previews_and_keeps_the_plan_file(self, cli):
        path = write_plan(cli.tmp / "plan.json", self._valid_plan())

        assert cli("--dry-run", "--apply", str(path)) == 0

        assert cli.created["dry_run"] is True
        assert path.exists()

    def test_apply_with_report_json_is_rejected_before_the_plan_is_rewritten(self, cli, capsys):
        path = write_plan(cli.tmp / "plan.json", self._valid_plan())
        original = path.read_text(encoding="utf-8")

        assert cli("--dry-run", "--report-json", str(path), "--apply", str(path)) == 2

        assert "--apply" in capsys.readouterr().err
        assert path.read_text(encoding="utf-8") == original
        deleterr.Deleterr.assert_not_called()

    def test_unfinished_apply_keeps_the_plan_file(self, cli):
        path = write_plan(cli.tmp / "plan.json", self._valid_plan())

        def fake_deleterr(cfg, report=None, plan=None):
            plan.failures.append({"arr_id": 1, "reason": "the delete or move did not finish"})
            cli.created["plan"] = plan
            return MagicMock(has_fatal_errors=MagicMock(return_value=False), library_failures=[])

        deleterr.Deleterr.side_effect = fake_deleterr

        assert cli("--apply", str(path)) == 1
        assert path.exists()

    def test_empty_apply_path_is_rejected(self, cli, capsys):
        assert cli("--apply", "") == 2

        assert "--apply" in capsys.readouterr().err
        deleterr.Deleterr.assert_not_called()

    def test_missing_plan_exits_1_and_runs_nothing(self, cli):
        assert cli("--apply", str(cli.tmp / "missing.json")) == 1

        deleterr.Deleterr.assert_not_called()
        deleterr.acquire_instance_lock.assert_not_called()

    def test_malformed_plan_exits_1_and_runs_nothing(self, cli):
        path = cli.tmp / "plan.json"
        path.write_text("nope", encoding="utf-8")

        assert cli("--apply", str(path)) == 1

        deleterr.Deleterr.assert_not_called()

    def test_wrong_plan_version_exits_1_and_runs_nothing(self, cli):
        path = write_plan(cli.tmp / "plan.json", {"plan_version": 2, "libraries": []})

        assert cli("--apply", str(path)) == 1

        deleterr.Deleterr.assert_not_called()

    def test_mismatched_library_exits_1_and_runs_nothing(self, cli):
        document = self._valid_plan()
        document["libraries"][0]["instance"] = "Other"
        path = write_plan(cli.tmp / "plan.json", document)

        assert cli("--apply", str(path)) == 1

        deleterr.Deleterr.assert_not_called()
        assert path.exists()

    def test_empty_plan_exits_0(self, cli):
        document = self._valid_plan()
        document["libraries"][0]["would_delete"] = []
        path = write_plan(cli.tmp / "plan.json", document)

        assert cli("--apply", str(path)) == 0

        assert not path.exists()
