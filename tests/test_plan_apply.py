"""deleterr --apply executes a dry-run plan (#349). Services are faked, titles are made up."""

import json
import os
import sys
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app import deleterr
from app.deleterr import Deleterr
from app.media_cleaner import MediaCleaner
from app.plan import MAX_PLAN_BYTES, PlanError, ids_match, load_plan, match_plan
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

    def test_boolean_plan_version_is_rejected(self, tmp_path):
        path = write_plan(tmp_path / "plan.json", {"plan_version": True, "libraries": []})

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
            match_plan(load_plan(path).document, {"libraries": [movie_library()]})

    @pytest.mark.parametrize("arr_id", [True, 0, -1])
    def test_non_positive_arr_id_is_rejected(self, tmp_path, arr_id):
        document = {
            "plan_version": 1,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "delete",
                "would_delete": [{"title": "Old Western", "arr_id": arr_id}],
                "would_move": [],
            }],
        }
        path = write_plan(tmp_path / "plan.json", document)

        with pytest.raises(PlanError, match="arr_id"):
            match_plan(load_plan(path).document, {"libraries": [movie_library()]})

    def test_plan_for_one_library_id_does_not_authorize_a_sibling(self):
        movies_4k = movie_library(name="Movies", id="movies-4k")
        movies_hd = movie_library(name="Movies", id="movies-hd", radarr="Radarr HD")
        document = plan_from_movie_run(movies_4k)
        document["libraries"][0]["id"] = "movies-4k"
        document["libraries"][0]["name"] = "Movies"
        matched = match_plan(document, {"libraries": [movies_4k, movies_hd]})
        movie = {"id": 1, "tmdbId": 1, "imdbId": "tt0000001"}

        assert matched.has_library(movies_4k)
        assert matched.allows(movies_4k, movie, "delete")
        assert not matched.has_library(movies_hd)
        assert not matched.allows(movies_hd, movie, "delete")

    def test_both_duplicate_library_ids_match_only_their_own_row(self):
        movies_4k = movie_library(name="Movies", id="movies-4k")
        movies_hd = movie_library(name="Movies", id="movies-hd", radarr="Radarr HD")
        document = {
            "plan_version": 1,
            "libraries": [
                {
                    "name": "Movies",
                    "id": "movies-4k",
                    "type": "movie",
                    "instance": "Radarr Test",
                    "action_mode": "delete",
                    "would_delete": [{"title": "Old Western", "arr_id": 1, "tmdb_id": 1}],
                    "would_move": [],
                },
                {
                    "name": "Movies",
                    "id": "movies-hd",
                    "type": "movie",
                    "instance": "Radarr HD",
                    "action_mode": "delete",
                    "would_delete": [{"title": "Dusty Comedy", "arr_id": 2, "tmdb_id": 2}],
                    "would_move": [],
                },
            ],
        }
        matched = match_plan(document, {"libraries": [movies_4k, movies_hd]})

        assert matched.has_library(movies_4k)
        assert matched.has_library(movies_hd)
        assert [item["arr_id"] for item in matched.planned_items(movies_4k, "delete")] == [1]
        assert [item["arr_id"] for item in matched.planned_items(movies_hd, "delete")] == [2]
        assert matched.allows(movies_4k, {"id": 1, "tmdbId": 1}, "delete")
        assert not matched.allows(movies_4k, {"id": 2, "tmdbId": 2}, "delete")
        assert matched.allows(movies_hd, {"id": 2, "tmdbId": 2}, "delete")
        assert not matched.allows(movies_hd, {"id": 1, "tmdbId": 1}, "delete")

    @pytest.mark.parametrize("would_move", [{}, False, 0, ""])
    def test_malformed_would_move_is_rejected(self, would_move):
        document = {
            "plan_version": 1,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "delete",
                "would_delete": [{"title": "Old Western", "arr_id": 1}],
                "would_move": would_move,
            }],
        }

        with pytest.raises(PlanError, match="would_move"):
            match_plan(document, {"libraries": [movie_library()]})

    def test_missing_live_external_id_does_not_match(self):
        planned = {"arr_id": 1, "tmdb_id": 1}

        assert ids_match(planned, {"id": 1, "tmdbId": 1})
        assert not ids_match(planned, {"id": 1})
        assert not ids_match({"arr_id": True}, {"id": 1})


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

    def test_lower_action_limit_defers_remaining_planned_titles(self):
        plan = plan_from_movie_run()
        library = movie_library(max_actions_per_run=1)

        instance, radarr, _ = apply_movies(plan, library=library)

        assert [call.args[0] for call in radarr.del_movie.call_args_list] == [1]
        assert [item["arr_id"] for item in instance.plan.applied] == [1]
        assert instance.plan.skipped == []
        assert [item["arr_id"] for item in instance.plan.deferred] == [2, 3]
        assert all(
            item["reason"] == "deferred by max_actions_per_run"
            for item in instance.plan.deferred
        )
        assert instance.library_failures
        assert all(
            item["reason"] != "no longer qualifies under the current rules"
            for item in instance.plan.skipped
        )

    def test_action_limit_with_preview_disabled_still_defers_planned_titles(self):
        plan = plan_from_movie_run()
        library = movie_library(max_actions_per_run=1, preview_next=0)

        instance, radarr, _ = apply_movies(plan, library=library)

        assert [call.args[0] for call in radarr.del_movie.call_args_list] == [1]
        assert [item["arr_id"] for item in instance.plan.deferred] == [2, 3]
        assert instance.plan.skipped == []
        assert instance.library_failures

    def test_watched_title_is_skipped_while_the_action_limit_defers_another(self):
        plan = plan_from_movie_run()
        library = movie_library(max_actions_per_run=1)

        def now_watched(config, cleaner, radarr):
            cleaner.watch_provider.get_activity.return_value["plex://movie/2"] = {
                "last_watched": NOW - timedelta(days=2), "title": "Dusty Comedy", "year": 2001,
            }

        instance, radarr, _ = apply_movies(plan, library=library, setup=now_watched)

        assert [call.args[0] for call in radarr.del_movie.call_args_list] == [1]
        skipped = {item["arr_id"]: item["reason"] for item in instance.plan.skipped}
        assert 2 in skipped
        assert skipped[2] != "no longer qualifies under the current rules"
        assert [item["arr_id"] for item in instance.plan.deferred] == [3]
        assert instance.library_failures

    def test_retry_after_a_deferred_apply_finishes_the_remaining_titles(self):
        plan = plan_from_movie_run()
        first, radarr, _ = apply_movies(plan, library=movie_library(max_actions_per_run=1))
        assert [item["arr_id"] for item in first.plan.deferred] == [2, 3]

        def remaining(config, cleaner, radarr):
            radarr.get_movies.return_value = [movie for movie in movies() if movie["id"] != 1]

        second, radarr, _ = apply_movies(plan, setup=remaining)

        assert [call.args[0] for call in radarr.del_movie.call_args_list] == [2, 3]
        assert [item["arr_id"] for item in second.plan.applied] == [2, 3]
        assert second.plan.deferred == []
        assert second.plan.skipped[0]["reason"] == "missing from Radarr"
        assert second.library_failures == []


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

    def test_lower_action_limit_defers_remaining_planned_shows(self):
        plan = plan_from_show_run()
        library = show_library(max_actions_per_run=1)

        instance, sonarr, _ = apply_shows(plan, library=library)

        assert [call.args[0] for call in sonarr.del_series.call_args_list] == [11]
        assert [item["arr_id"] for item in instance.plan.applied] == [11]
        assert instance.plan.skipped == []
        assert [item["arr_id"] for item in instance.plan.deferred] == [12]
        assert instance.plan.deferred[0]["reason"] == "deferred by max_actions_per_run"
        assert instance.library_failures

    def test_series_type_mismatch_is_skipped_not_deferred(self):
        plan = plan_from_show_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 11
        ]

        def mismatch(config, cleaner, sonarr):
            shows = series()
            shows[0] = {**shows[0], "seriesType": "anime"}
            sonarr.get_series.return_value = shows

        instance, sonarr, _ = apply_shows(plan, setup=mismatch)

        sonarr.del_series.assert_not_called()
        assert instance.plan.applied == []
        assert instance.plan.deferred == []
        assert instance.plan.skipped[0]["arr_id"] == 11
        assert instance.plan.skipped[0]["reason"] == "series_type: anime"
        assert instance.library_failures == []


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

        config_path = tmp_path / "settings.yaml"
        config_path.write_text(
            "plex:\n  url: http://plex.invalid\n  token: t\n"
            "radarr:\n  - name: Radarr Test\n    url: http://radarr.invalid\n    api_key: k\n"
            "libraries:\n  - name: Films\n    radarr: Radarr Test\n    action_mode: delete\n"
            "    last_watched_threshold: 180\n    added_at_threshold: 30\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(deleterr, "load_config", MagicMock(return_value=config))
        monkeypatch.setattr(deleterr, "Deleterr", MagicMock(side_effect=fake_deleterr))
        monkeypatch.setattr(deleterr, "acquire_instance_lock", MagicMock(return_value=True))
        monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
        monkeypatch.setattr(deleterr.logger, "error", MagicMock())

        def invoke(*argv):
            monkeypatch.setattr(sys, "argv", ["deleterr", "--config", str(config_path), *argv])
            try:
                deleterr.main()
                return 0
            except SystemExit as exit_info:
                return exit_info.code

        invoke.created, invoke.config, invoke.tmp = created, config, tmp_path
        invoke.config_path = config_path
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

    @pytest.mark.parametrize("flag", ["--validate", "--inventory"])
    def test_apply_with_read_only_commands_is_rejected(self, cli, flag, capsys):
        path = write_plan(cli.tmp / "plan.json", self._valid_plan())
        original = path.read_text(encoding="utf-8")

        assert cli(flag, "--apply", str(path)) == 2

        assert "--apply" in capsys.readouterr().err
        assert path.read_text(encoding="utf-8") == original
        deleterr.Deleterr.assert_not_called()

    def test_static_config_problems_fail_apply_without_running(self, cli):
        path = write_plan(cli.tmp / "plan.json", self._valid_plan())
        cli.config_path.write_text("libraries: [\n", encoding="utf-8")

        assert cli("--apply", str(path)) == 1

        deleterr.Deleterr.assert_not_called()
        assert path.exists()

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


class TestPlanFileSafety:
    def _plan(self, tmp_path):
        return write_plan(tmp_path / "plan.json", {
            "plan_version": 1,
            "libraries": [],
        })

    def test_symlink_plan_is_rejected(self, tmp_path):
        real = self._plan(tmp_path)
        link = tmp_path / "plan-link.json"
        link.symlink_to(real)

        with pytest.raises(PlanError, match="cannot be read"):
            load_plan(link)

        assert real.exists()

    def test_fifo_plan_is_rejected(self, tmp_path):
        fifo = tmp_path / "plan.json"
        os.mkfifo(fifo)

        with pytest.raises(PlanError, match="regular file"):
            load_plan(fifo)

    def test_oversized_plan_is_rejected(self, tmp_path):
        path = tmp_path / "plan.json"
        path.write_bytes(b"{" + b" " * (MAX_PLAN_BYTES + 1))

        with pytest.raises(PlanError, match="larger"):
            load_plan(path)

    def test_replaced_plan_is_not_unlinked(self, tmp_path):
        path = self._plan(tmp_path)
        loaded = load_plan(path)
        replacement = tmp_path / "replacement.json"
        replacement.write_text('{"plan_version": 1, "libraries": [], "replaced": true}', encoding="utf-8")
        os.replace(replacement, path)

        with pytest.raises(PlanError, match="replaced"):
            loaded.consume()

        loaded.close()
        assert path.read_text(encoding="utf-8").endswith('"replaced": true}')

    def test_consume_leaves_a_replacement_created_after_quarantine(self, tmp_path, monkeypatch):
        path = self._plan(tmp_path)
        loaded = load_plan(path)
        real_rename = os.rename

        def rename_then_replace(src, dst, *args, **kwargs):
            result = real_rename(src, dst, *args, **kwargs)
            if src == path.name:
                path.write_text('{"plan_version": 1, "libraries": [], "replaced": true}', encoding="utf-8")
            return result

        monkeypatch.setattr("app.plan.os.rename", rename_then_replace)
        loaded.consume()
        loaded.close()

        assert path.read_text(encoding="utf-8").endswith('"replaced": true}')


class TestApplyFailurePaths:
    def _run_main(self, monkeypatch, tmp_path, config, cleaner, service, kind):
        config_path = tmp_path / "settings.yaml"
        if kind == "movie":
            config_path.write_text(
                "plex:\n  url: http://plex.invalid\n  token: t\n"
                "radarr:\n  - name: Radarr Test\n    url: http://radarr.invalid\n    api_key: k\n"
                "libraries:\n  - name: Films\n    radarr: Radarr Test\n    action_mode: delete\n"
                "    last_watched_threshold: 180\n    added_at_threshold: 30\n",
                encoding="utf-8",
            )
            radarr_patch = patch("app.deleterr.DRadarr", return_value=service)
            sonarr_patch = patch("app.deleterr.DSonarr")
        else:
            config_path.write_text(
                "plex:\n  url: http://plex.invalid\n  token: t\n"
                "sonarr:\n  - name: Sonarr Test\n    url: http://sonarr.invalid\n    api_key: k\n"
                "libraries:\n  - name: Series\n    sonarr: Sonarr Test\n    action_mode: delete\n"
                "    last_watched_threshold: 180\n    added_at_threshold: 30\n",
                encoding="utf-8",
            )
            radarr_patch = patch("app.deleterr.DRadarr")
            sonarr_patch = patch("app.deleterr.DSonarr", return_value=service)

        plan_path = tmp_path / "plan.json"
        monkeypatch.setattr(deleterr, "load_config", MagicMock(return_value=config))
        monkeypatch.setattr(deleterr, "acquire_instance_lock", MagicMock(return_value=True))
        monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
        monkeypatch.setattr(sys, "argv", ["deleterr", "--config", str(config_path), "--apply", str(plan_path)])
        created = {}
        real_deleterr = deleterr.Deleterr

        def capture(cfg, report=None, plan=None):
            instance = real_deleterr(cfg, report=report, plan=plan)
            created["plan"] = instance.plan
            return instance

        monkeypatch.setattr(deleterr, "Deleterr", capture)
        with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
                patch("app.deleterr.PlexMediaServer"), patch("app.deleterr.StateManager"), \
                patch("app.deleterr.NotificationManager"), radarr_patch, sonarr_patch:
            try:
                deleterr.main()
                code = 0
            except SystemExit as exit_info:
                code = exit_info.code
        return code, plan_path, created.get("plan")

    def test_leaving_soon_delete_exception_keeps_the_plan(self, monkeypatch, tmp_path):
        library = movie_library(leaving_soon={"collection": {"name": "Leaving Soon"}})
        plan = {
            "plan_version": 1,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "delete",
                "would_delete": [{
                    "title": "Old Western", "year": 2001, "arr_id": 1,
                    "tmdb_id": 1, "imdb_id": "tt0000001",
                }],
                "would_move": [],
            }],
        }
        write_plan(tmp_path / "plan.json", plan)
        config, cleaner, radarr = build_movie(library=library, dry_run=False)
        radarr.del_movie.side_effect = RuntimeError("radarr refused the delete")
        on_row = plex_item(1, "Old Western", "movie")
        plex_library = cleaner.get_plex_library.return_value
        media_server = MagicMock()
        collection = MagicMock()
        collection.items.return_value = [on_row]
        media_server.get_library.return_value = plex_library
        media_server.get_collection.return_value = collection
        media_server.find_item.side_effect = lambda *args, **kwargs: (
            on_row if kwargs.get("tmdb_id") == 1 else None
        )
        media_server.get_guids.return_value = {"tmdb_id": 1, "imdb_id": "tt0000001", "tvdb_id": None}

        config_path = tmp_path / "settings.yaml"
        config_path.write_text(
            "plex:\n  url: http://plex.invalid\n  token: t\n"
            "radarr:\n  - name: Radarr Test\n    url: http://radarr.invalid\n    api_key: k\n"
            "libraries:\n  - name: Films\n    radarr: Radarr Test\n    action_mode: delete\n"
            "    last_watched_threshold: 180\n    added_at_threshold: 30\n"
            "    leaving_soon:\n      collection:\n        name: Leaving Soon\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(deleterr, "load_config", MagicMock(return_value=config))
        monkeypatch.setattr(deleterr, "acquire_instance_lock", MagicMock(return_value=True))
        monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
        monkeypatch.setattr(
            sys, "argv",
            ["deleterr", "--config", str(config_path), "--apply", str(tmp_path / "plan.json")],
        )
        created = {}
        real_deleterr = deleterr.Deleterr

        def capture(cfg, report=None, plan=None):
            instance = real_deleterr(cfg, report=report, plan=plan)
            created["plan"] = instance.plan
            return instance

        monkeypatch.setattr(deleterr, "Deleterr", capture)
        with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
                patch("app.deleterr.PlexMediaServer", return_value=media_server), \
                patch("app.deleterr.StateManager"), \
                patch("app.deleterr.NotificationManager"), \
                patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
            try:
                deleterr.main()
                code = 0
            except SystemExit as exit_info:
                code = exit_info.code

        assert code == 1
        assert (tmp_path / "plan.json").exists()
        assert created["plan"].failures
        assert created["plan"].failures[0]["reason"] == "the delete or move did not finish"
        assert all(
            item["reason"] != "no longer qualifies under the current rules"
            for item in created["plan"].skipped
        )

    def test_locked_sonarr_file_keeps_the_plan_and_exits_1(self, monkeypatch, tmp_path):
        from pyarr.exceptions import PyarrServerError

        plan = plan_from_show_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 11
        ]
        write_plan(tmp_path / "plan.json", plan)
        config, cleaner, sonarr = build_show(dry_run=False)
        sonarr.del_episode_file.side_effect = PyarrServerError("file is locked", {})

        code, plan_path, plan_result = self._run_main(
            monkeypatch, tmp_path, config, cleaner, sonarr, "show"
        )

        assert code == 1
        assert plan_path.exists()
        sonarr.del_series.assert_not_called()
        assert plan_result.failures
        assert plan_result.failures[0]["reason"] == "the delete or move did not finish"
        assert all(
            item["reason"] != "no longer qualifies under the current rules"
            for item in plan_result.skipped
        )

    def test_deferred_action_limit_keeps_the_plan_and_exits_1(self, monkeypatch, tmp_path):
        plan = plan_from_movie_run()
        write_plan(tmp_path / "plan.json", plan)
        config, cleaner, radarr = build_movie(
            library=movie_library(max_actions_per_run=1), dry_run=False
        )

        code, plan_path, plan_result = self._run_main(
            monkeypatch, tmp_path, config, cleaner, radarr, "movie"
        )

        assert code == 1
        assert plan_path.exists()
        assert [call.args[0] for call in radarr.del_movie.call_args_list] == [1]
        assert [item["arr_id"] for item in plan_result.deferred] == [2, 3]
        assert plan_result.skipped == []
        assert all(
            item["reason"] != "no longer qualifies under the current rules"
            for item in plan_result.skipped
        )

    def test_failed_archive_move_keeps_the_plan_and_exits_1(self, monkeypatch, tmp_path):
        library = movie_library(action_mode="move", move={"root_folder": "/data/archive/movies"})
        plan = plan_from_movie_run(library)
        plan["libraries"][0]["would_move"] = [
            item for item in plan["libraries"][0]["would_move"] if item["arr_id"] == 1
        ]
        write_plan(tmp_path / "plan.json", plan)
        config, cleaner, radarr = build_movie(library=library, dry_run=False)
        radarr.get_movie_by_id.return_value = {
            "id": 1, "title": "Old Western", "path": "/movies/Old Western",
        }
        radarr.get_commands.return_value = [{
            "id": 1,
            "name": "BulkMoveMovie",
            "status": "failed",
            "body": {"movies": [{"movieId": 1}]},
        }]
        state = MagicMock()
        state.get_archive_moves.return_value = {}
        cleaner.state_manager = state

        code, plan_path, plan_result = self._run_main(
            monkeypatch, tmp_path, config, cleaner, radarr, "movie"
        )

        assert code == 1
        assert plan_path.exists()
        assert plan_result.failures
        assert plan_result.failures[0]["reason"] == "the delete or move did not finish"
        assert all(
            item["reason"] != "no longer qualifies under the current rules"
            for item in plan_result.skipped
        )

    def test_series_type_skip_finishes_apply_and_deletes_the_plan(self, monkeypatch, tmp_path):
        plan = plan_from_show_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 11
        ]
        write_plan(tmp_path / "plan.json", plan)
        config, cleaner, sonarr = build_show(dry_run=False)
        shows = series()
        shows[0] = {**shows[0], "seriesType": "anime"}
        sonarr.get_series.return_value = shows

        code, plan_path, plan_result = self._run_main(
            monkeypatch, tmp_path, config, cleaner, sonarr, "show"
        )

        assert code == 0
        assert not plan_path.exists()
        sonarr.del_series.assert_not_called()
        assert plan_result.deferred == []
        assert plan_result.skipped[0]["reason"] == "series_type: anime"


class TestApplyLeavingSoonSafety:
    def test_unplanned_manual_removals_stay_in_state(self, tmp_path):
        from app.state import StateManager

        library = movie_library(
            leaving_soon={
                "collection": {"name": "Leaving Soon"},
                "respect_manual_removals": True,
            }
        )
        plan = plan_from_movie_run(library)
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 1
        ]
        config, cleaner, radarr = build_movie(library=library, dry_run=False)
        state_file = tmp_path / ".deleterr_state.json"
        state = StateManager(state_file=str(state_file))
        state.set_manual_removals("Films", {"2"})
        kept = plex_item(1, "Old Western", "movie")
        removed = plex_item(2, "Dusty Comedy", "movie")
        media_server = MagicMock()
        collection = MagicMock()
        collection.items.return_value = [kept]
        media_server.get_library.return_value = MagicMock(key=1, totalSize=3)
        media_server.get_collection.return_value = collection
        media_server.find_item.side_effect = lambda *args, **kwargs: {
            1: kept, 2: removed, 3: plex_item(3, "Another Old", "movie"),
        }.get(kwargs.get("tmdb_id"))
        media_server.get_guids.side_effect = lambda item: {
            "tmdb_id": item.ratingKey, "imdb_id": f"tt{item.ratingKey:07d}", "tvdb_id": None,
        }

        matched = match_plan(plan, config.settings)
        with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
                patch("app.deleterr.PlexMediaServer", return_value=media_server), \
                patch("app.deleterr.StateManager", return_value=state), \
                patch("app.deleterr.NotificationManager"), \
                patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
            Deleterr(config, plan=matched)

        saved = json.loads(state_file.read_text(encoding="utf-8"))
        removals = saved.get("manual_removals") or saved
        assert "2" in json.dumps(removals)

    def test_apply_does_not_refresh_archive_leaving_soon(self):
        library = movie_library(
            action_mode="move",
            move={
                "root_folder": "/data/archive/movies",
                "last_watched_threshold": 30,
            },
            leaving_soon={"collection": {"name": "Leaving Soon"}},
        )
        plan = {
            "plan_version": 1,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "move",
                "would_delete": [],
                "would_move": [],
            }],
        }
        config, cleaner, radarr = build_movie(library=library, dry_run=True)
        matched = match_plan(plan, config.settings)
        seen = {"leaving_soon": 0, "labels": 0}
        original_leaving = Deleterr._process_library_leaving_soon
        original_labels = Deleterr._refresh_waiting_days_left_labels

        def count_leaving(self, *args, **kwargs):
            seen["leaving_soon"] += 1
            return original_leaving(self, *args, **kwargs)

        def count_labels(self, *args, **kwargs):
            seen["labels"] += 1
            return original_labels(self, *args, **kwargs)

        with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
                patch("app.deleterr.PlexMediaServer"), patch("app.deleterr.StateManager"), \
                patch("app.deleterr.NotificationManager"), \
                patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"), \
                patch.object(Deleterr, "_process_library_leaving_soon", count_leaving), \
                patch.object(Deleterr, "_refresh_waiting_days_left_labels", count_labels):
            Deleterr(config, plan=matched)

        assert seen == {"leaving_soon": 0, "labels": 0}

    def test_unplanned_pending_move_keeps_its_outstanding_state(self, tmp_path):
        from app.state import StateManager

        library = movie_library(action_mode="move", move={"root_folder": "/data/archive/movies"})
        config, cleaner, radarr = build_movie(library=library, dry_run=False)
        plan = {
            "plan_version": 1,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "move",
                "would_delete": [],
                "would_move": [{"title": "Old Western", "arr_id": 1, "tmdb_id": 1}],
            }],
        }
        cleaner.plan = match_plan(plan, config.settings)
        cleaner.state_manager = StateManager(str(tmp_path / ".deleterr_state.json"))
        cleaner.state_manager.remember_archive_move(
            "Radarr Test:movie:2",
            {
                "root_folder": "/data/archive/movies",
                "media_type": "movie",
                "library": "Films",
            },
        )
        archived = {
            **movies()[1],
            "path": "/data/archive/movies/Dusty Comedy",
            "movieFile": {"path": "/data/archive/movies/Dusty Comedy/Dusty Comedy.mkv"},
        }
        radarr.get_movies.return_value = [movies()[0], archived, movies()[2]]
        radarr.get_movie_by_id.side_effect = lambda movie_id: archived if movie_id == 2 else movies()[0]
        radarr.get_commands.return_value = [{
            "id": 2,
            "name": "BulkMoveMovie",
            "status": "completed",
            "body": {"movies": [{"movieId": 2}]},
        }]

        space, moved = cleaner._reconcile_pending_moves(
            library, radarr, radarr.get_movies(), "movie"
        )

        assert moved == []
        assert space == 0
        assert cleaner.files_moved == set()
        assert "Radarr Test:movie:2" in cleaner.state_manager.get_archive_moves()

    def test_same_name_libraries_keep_separate_skip_and_failure_records(self):
        movies_4k = movie_library(name="Movies", id="movies-4k")
        movies_hd = movie_library(name="Movies", id="movies-hd", radarr="Radarr HD")
        document = {
            "plan_version": 1,
            "libraries": [
                {
                    "name": "Movies",
                    "id": "movies-4k",
                    "type": "movie",
                    "instance": "Radarr Test",
                    "action_mode": "delete",
                    "would_delete": [{"title": "Old Western", "arr_id": 1, "tmdb_id": 1}],
                    "would_move": [],
                },
                {
                    "name": "Movies",
                    "id": "movies-hd",
                    "type": "movie",
                    "instance": "Radarr HD",
                    "action_mode": "delete",
                    "would_delete": [{"title": "Old Western", "arr_id": 1, "tmdb_id": 1}],
                    "would_move": [],
                },
            ],
        }
        matched = match_plan(document, {"libraries": [movies_4k, movies_hd]})
        movie = {"id": 1, "title": "Old Western", "year": 2001, "tmdbId": 1}
        matched.note_skip(movies_4k, movie, "exclude.genre: western")
        matched.note_failure(movies_hd, movie, "the delete or move did not finish")

        radarr = MagicMock()
        radarr.get_movies.return_value = movies()
        instance = Deleterr.__new__(Deleterr)
        instance.plan = matched
        instance.library_failures = []
        instance.run_result = MagicMock()
        instance._record_plan_result(movies_4k, [], [], radarr, "movie")
        instance._record_plan_result(movies_hd, [], [], radarr, "movie")

        skipped = {(item["library"], item.get("reason")) for item in matched.skipped}
        assert ("Movies", "exclude.genre: western") in skipped
        assert not any(
            item.get("reason") == "the delete or move did not finish" for item in matched.skipped
        )
        assert instance.library_failures == [
            ("Movies", "planned delete of 'Old Western' did not finish: the delete or move did not finish")
        ]

    def test_unplanned_recovered_move_is_not_recorded(self):
        library = movie_library(action_mode="move", move={"root_folder": "/data/archive/movies"})
        config, cleaner, radarr = build_movie(library=library, dry_run=False)
        plan = {
            "plan_version": 1,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "move",
                "would_delete": [],
                "would_move": [{"title": "Old Western", "arr_id": 1, "tmdb_id": 1}],
            }],
        }
        cleaner.plan = match_plan(plan, config.settings)
        state = MagicMock()
        state.get_archive_moves.return_value = {
            "Radarr Test:movie:2": {
                "root_folder": "/data/archive/movies",
                "media_type": "movie",
                "library": "Films",
            }
        }
        cleaner.state_manager = state
        radarr.get_movies.return_value = movies()

        space, moved = cleaner.recover_outstanding_archive_moves(library, radarr, "movie")

        assert moved == []
        assert space == 0
        state.forget_archive_move.assert_not_called()
        assert cleaner.files_moved == set()
        assert cleaner.last_moved == []

    def test_unreadable_plex_library_fails_apply_even_after_a_recovered_move(self):
        library = movie_library(
            action_mode="move",
            move={"root_folder": "/data/archive/movies"},
            leaving_soon={"collection": {"name": "Leaving Soon"}},
        )
        plan = {
            "plan_version": 1,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "move",
                "would_delete": [],
                "would_move": [{"title": "Old Western", "arr_id": 1, "tmdb_id": 1}],
            }],
        }
        config, cleaner, radarr = build_movie(library=library, dry_run=False)
        matched = match_plan(plan, config.settings)
        media_server = MagicMock()
        media_server.get_library.side_effect = RuntimeError("plex unavailable")

        with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
                patch("app.deleterr.PlexMediaServer", return_value=media_server), \
                patch("app.deleterr.StateManager"), \
                patch("app.deleterr.NotificationManager"), \
                patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
            instance = Deleterr(config, plan=matched)
            instance._death_row_read_failed = False
            instance._leaving_soon_waiting_skip = False
            with pytest.raises(RuntimeError, match="could not be read"):
                instance._fail_apply_if_death_row_unread(
                    "Films", None, [{"id": 1, "title": "Old Western"}]
                )

        assert instance.library_failures

    def test_inventory_refresh_failure_keeps_the_plan(self):
        plan = plan_from_movie_run()
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 1
        ]
        calls = {"count": 0}

        def fail_refresh(config, cleaner, radarr):
            movies_now = movies()

            def get_movies():
                calls["count"] += 1
                if calls["count"] > 1:
                    raise RuntimeError("radarr inventory unavailable")
                return movies_now

            radarr.get_movies.side_effect = get_movies

        instance, radarr, _ = apply_movies(plan, setup=fail_refresh)

        assert instance.library_failures
        assert instance.plan.skipped == [] or all(
            item["reason"] != "missing from Radarr" for item in instance.plan.skipped
        )

    def test_timed_out_pending_move_is_a_plan_failure(self, monkeypatch):
        library = movie_library(action_mode="move", move={"root_folder": "/data/archive/movies"})
        plan = {
            "plan_version": 1,
            "libraries": [{
                "name": "Films",
                "type": "movie",
                "instance": "Radarr Test",
                "action_mode": "move",
                "would_delete": [],
                "would_move": [{"title": "Old Western", "arr_id": 1, "tmdb_id": 1}],
            }],
        }
        archived = {
            **movies()[0],
            "path": "/data/archive/movies/Old Western",
        }

        def pending_move(config, cleaner, radarr):
            radarr.get_movies.return_value = [archived, *movies()[1:]]
            radarr.get_movie_by_id.return_value = archived
            radarr.get_commands.return_value = [{
                "id": 1,
                "name": "BulkMoveMovie",
                "status": "started",
                "body": {
                    "movies": [{"movieId": 1}],
                    "destinationRootFolder": "/data/archive/movies",
                },
            }]
            state = MagicMock()
            state.get_archive_moves.return_value = {}
            cleaner.state_manager = state

        monkeypatch.setattr("app.media_cleaner.MOVE_TIMEOUT_SECONDS", 0)
        instance, radarr, _ = apply_movies(plan, library=library, setup=pending_move)

        assert instance.plan.failures
        assert instance.plan.failures[0]["reason"] == "the delete or move did not finish"
        assert instance.library_failures
        assert all(
            item["reason"] != "no longer qualifies under the current rules"
            for item in instance.plan.skipped
        )

    def test_collection_load_failure_records_the_real_skip_reason(self):
        from app.media_cleaner import COLLECTIONS_UNAVAILABLE

        library = movie_library(keep_collections_together=True)
        config, cleaner, radarr = build_movie(library=library, dry_run=False)
        plan = plan_from_movie_run(library)
        cleaner.plan = match_plan(plan, config.settings)
        cleaner.report = None
        cleaner._collection_membership = COLLECTIONS_UNAVAILABLE
        cleaner._report_library = "Films"
        movie = movies()[0]

        list(cleaner._keep_collections_together(library, [(movie, plex_item(1, "Old Western", "movie"))]))

        assert cleaner.plan.skip_notes[("Films", None, 1)].startswith("keep_collections_together")

    def test_blocked_collection_sibling_is_skipped_not_deferred(self):
        library = movie_library(keep_collections_together=True)
        plan = plan_from_movie_run(library)
        plan["libraries"][0]["would_delete"] = [
            item for item in plan["libraries"][0]["would_delete"] if item["arr_id"] == 1
        ]

        def blocked_collection(config, cleaner, radarr):
            items = [plex_item(key, title, "movie") for key, (title, *_rest) in FILMS.items()]
            plex_library = cleaner.get_plex_library.return_value
            plex_library.all.return_value = items
            collection = MagicMock(title="Westerns")
            collection.items.return_value = [items[0], items[1]]
            plex_library.collections.return_value = [collection]
            cleaner.watch_provider.get_activity.return_value["plex://movie/2"] = {
                "last_watched": NOW - timedelta(days=2), "title": "Dusty Comedy", "year": 2001,
            }

        instance, radarr, _ = apply_movies(plan, library=library, setup=blocked_collection)

        radarr.del_movie.assert_not_called()
        assert instance.plan.applied == []
        assert instance.plan.deferred == []
        assert instance.plan.skipped[0]["arr_id"] == 1
        assert instance.plan.skipped[0]["reason"].startswith("keep_collections_together")
        assert instance.library_failures == []
