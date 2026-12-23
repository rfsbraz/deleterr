"""deleterr --dry-run --report-json (#433). Plex, Radarr and Sonarr are faked, titles are made up."""

import io
import json
import logging
import os
import re
import stat
import struct
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app import deleterr, logger as app_logger
from app.deleterr import Deleterr
from app.media_cleaner import MediaCleaner
from app.modules.plex import PlexMediaServer
from app.report import DryRunReport, ReportTarget, prepare_target, target_problem

NOW = datetime.now()


def _needs_passwordless_sudo():
    """True when these permission tests can set up another user's files."""
    if os.geteuid() == 0:
        return False
    try:
        return subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0
    except OSError:
        return False


def _acl_bytes(nobody, group, other):
    """POSIX access ACL. nobody=None omits that named user."""
    undefined = 0xFFFFFFFF
    entries = [(0x01, 0o6, undefined)]
    if nobody is not None:
        entries.append((0x02, nobody, 65534))
    entries.extend([
        (0x04, group, undefined),
        (0x10, group, undefined),
        (0x20, other, undefined),
    ])
    buf = struct.pack("<I", 2)
    for tag, perm, eid in entries:
        buf += struct.pack("<HHI", tag, perm, eid)
    return buf


def _set_posix_acl(path, name, value):
    try:
        os.setxattr(path, name, value)
    except OSError:
        return False
    return True

# ratingKey: (title, genres, labels, added days ago, last watched days ago or None)
FILMS = {
    1: ("Old Western", [], [], 900, 400),
    2: ("Recent Drama", [], [], 900, 10),
    3: ("Scary Night", ["Horror"], [], 900, None),
    4: ("Family Favourite", [], ["keep"], 900, None),
    5: ("Pinned Film", [], [], 900, None),
    6: ("Dusty Comedy", [], [], 900, None),
    7: ("New Arrival", [], [], 1, None),
    8: ("Another Old", [], [], 900, None),
}

LIBRARY = {
    "name": "Films",
    "radarr": "Radarr Test",
    "action_mode": "delete",
    "last_watched_threshold": 180,
    "added_at_threshold": 30,
    "max_actions_per_run": 1,
    "preview_next": 2,
    "exclude": {"genres": ["horror"], "plex_labels": ["keep"], "titles": ["Pinned Film"]},
}


def plex_item(key, title, genres, labels, added):
    return MagicMock(
        guid=f"plex://movie/{key}", guids=[], ratingKey=key, title=title, year=2001,
        collections=[], genres=[MagicMock(tag=g) for g in genres], labels=[MagicMock(tag=l) for l in labels],
        studio=None, addedAt=NOW - timedelta(days=added), isPartialObject=lambda: False,
    )


def build(library=LIBRARY, films=FILMS, dry_run=True):
    """A Deleterr built the way main() builds it, with every service faked."""
    config = MagicMock(settings={
        "dry_run": dry_run,
        "plex": {"url": "http://plex.invalid", "token": "t"},
        "radarr": [{"name": "Radarr Test", "url": "http://radarr.invalid", "api_key": "k"}],
        "sonarr": [],
        "libraries": [library],
    })
    items = [plex_item(k, t, g, l, a) for k, (t, g, l, a, _) in films.items()]
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = items
    radarr = MagicMock()
    radarr.get_disk_space.return_value = []
    radarr.get_movies.return_value = [
        {"id": k, "title": t, "year": 2001, "alternateTitles": [], "movieFileId": 1,
         "sizeOnDisk": 1000 * k, "path": f"/movies/{t}"}
        for k, (t, *_rest) in films.items()
    ]
    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)
    cleaner.get_plex_library = MagicMock(return_value=plex_library)
    cleaner.watch_provider = MagicMock()
    cleaner.watch_provider.get_activity.return_value = {
        f"plex://movie/{k}": {"last_watched": NOW - timedelta(days=w), "title": films[k][0], "year": 2001}
        for k, (*_rest, w) in films.items() if w is not None
    }
    return config, cleaner, radarr


def run(report=None, setup=None, **build_kwargs):
    config, cleaner, radarr = build(**build_kwargs)
    if setup:
        setup(cleaner)
    kwargs = {"report": report} if report is not None else {}
    with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
            patch("app.deleterr.PlexMediaServer"), patch("app.deleterr.StateManager"), \
            patch("app.deleterr.NotificationManager") as notifications, \
            patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
        instance = Deleterr(config, **kwargs)
    return instance, radarr, notifications


def partial_dusty_comedy(on_reload):
    """Dusty Comedy is a partial Plex item. reload() runs on_reload to fill it in, or fail."""
    def setup(cleaner):
        item = next(i for i in cleaner.get_plex_library.return_value.all.return_value if i.ratingKey == 6)
        item.isPartialObject = lambda: True
        item.reload = lambda: on_reload(item)

    return setup


def titles(entries):
    return [e["title"] for e in entries]


def library_report(report, name="Films"):
    return next(l for l in report.to_dict()["libraries"] if l["name"] == name)


class TestReportContent:
    def test_lists_what_would_be_deleted_and_what_is_next(self):
        report = DryRunReport()

        run(report)

        films = library_report(report)
        assert films["instance"] == "Radarr Test"
        assert films["type"] == "movie"
        assert films["action_mode"] == "delete"
        assert titles(films["would_delete"]) == ["Old Western"]
        assert titles(films["next_up"]) == ["Dusty Comedy", "Another Old"]
        assert films["would_delete"][0]["size_bytes"] == 1000
        assert films["would_delete"][0]["arr_id"] == 1

    def test_each_title_says_which_conditions_caught_it(self):
        report = DryRunReport()

        run(report)

        films = library_report(report)
        western = {m["rule"]: m for m in films["would_delete"][0]["matched"]}
        assert western["last_watched_threshold"]["value"] == 180
        assert western["last_watched_threshold"]["detail"] == "last watched 400 days ago"
        assert western["added_at_threshold"]["detail"].startswith("added 900 days ago")
        dusty = {m["rule"]: m for m in films["next_up"][0]["matched"]}
        assert dusty["last_watched_threshold"]["detail"] == "no watch history"

    def test_kept_titles_name_the_exclusion_or_condition(self):
        report = DryRunReport()

        run(report)

        kept = {k["title"]: k for k in library_report(report)["kept"]}
        assert kept["Scary Night"]["rule"] == "exclude.genres"
        assert kept["Family Favourite"]["rule"] == "exclude.plex_labels"
        assert kept["Pinned Film"]["rule"] == "exclude.titles"
        assert {kept[t]["kind"] for t in ("Scary Night", "Family Favourite", "Pinned Film")} == {"exclusion"}
        assert (kept["Recent Drama"]["rule"], kept["Recent Drama"]["kind"]) == ("last_watched_threshold", "condition")
        assert kept["Recent Drama"]["detail"] == "watched 10 days ago"
        assert kept["New Arrival"]["rule"] == "added_at_threshold"
        assert set(kept) == {"Scary Night", "Family Favourite", "Pinned Film", "Recent Drama", "New Arrival"}

    def test_a_library_without_conditions_says_everything_qualifies(self):
        report = DryRunReport()
        library = {"name": "Films", "radarr": "Radarr Test", "action_mode": "delete", "max_actions_per_run": 1}

        run(report, library=library)

        matched = library_report(report)["would_delete"][0]["matched"]
        assert [m["rule"] for m in matched] == ["no_conditions"]

    def test_disk_threshold_skip_is_noted(self):
        report = DryRunReport()
        library = dict(LIBRARY, disk_size_threshold=[{"path": "/data", "threshold": "1TB"}])
        config, cleaner, radarr = build(library=library)
        radarr.get_disk_space.return_value = [{"path": "/data", "freeSpace": 5 * 1024**4}]

        with patch("app.deleterr.MediaCleaner", return_value=cleaner), patch("app.deleterr.PlexMediaServer"), \
                patch("app.deleterr.StateManager"), patch("app.deleterr.NotificationManager"), \
                patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
            Deleterr(config, report=report)

        films = library_report(report)
        assert films["would_delete"] == [] and films["next_up"] == []
        assert "disk_size_threshold" in films["notes"][0]

    def test_disk_threshold_skip_is_noted_for_leaving_soon_libraries_too(self):
        report = DryRunReport()
        library = dict(LIBRARY, leaving_soon={"collection": {"name": "Leaving Soon"}},
                       disk_size_threshold=[{"path": "/data", "threshold": "1TB"}])
        config, cleaner, radarr = build(library=library)
        radarr.get_disk_space.return_value = [{"path": "/data", "freeSpace": 5 * 1024**4}]

        with patch("app.deleterr.MediaCleaner", return_value=cleaner), patch("app.deleterr.PlexMediaServer"),                 patch("app.deleterr.StateManager"), patch("app.deleterr.NotificationManager"),                 patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"),                 patch.object(Deleterr, "_process_library_leaving_soon"):
            Deleterr(config, report=report)

        assert "disk_size_threshold" in library_report(report)["notes"][0]

    def test_stopping_at_the_limits_is_noted(self):
        report = DryRunReport()

        run(report, library=dict(LIBRARY, preview_next=0))

        assert any("stopped" in note for note in library_report(report)["notes"])

    def test_a_death_row_waiting_for_its_duration_says_so(self):
        report = DryRunReport()
        library = dict(LIBRARY, leaving_soon={"collection": {"name": "Leaving Soon"}})
        config, cleaner, radarr = build(library=library)

        with patch("app.deleterr.MediaCleaner", return_value=cleaner), patch("app.deleterr.PlexMediaServer"),                 patch("app.deleterr.StateManager"), patch("app.deleterr.NotificationManager"),                 patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"),                 patch.object(Deleterr, "_process_death_row", return_value=(0, [], None, [], [], [])),                 patch.object(Deleterr, "_process_library_leaving_soon"):
            Deleterr(config, report=report)

        assert "waiting for leaving_soon.duration" in library_report(report)["notes"][0]

    def test_titles_are_kept_and_explained_when_plex_collections_fail_to_load(self):
        report = DryRunReport()

        def collections_fail(cleaner):
            cleaner.get_plex_library.return_value.collections.side_effect = RuntimeError("plex is down")

        run(report, setup=collections_fail, library=dict(LIBRARY, keep_collections_together=True))

        films = library_report(report)
        assert films["would_delete"] == []
        assert {k["rule"] for k in films["kept"] if k["title"] == "Dusty Comedy"} == {"keep_collections_together"}
        assert "could not be loaded" in next(k for k in films["kept"] if k["title"] == "Dusty Comedy")["detail"]

    def test_an_unreadable_leaving_soon_library_is_a_failed_library(self):
        report = DryRunReport()
        library = dict(LIBRARY, leaving_soon={"collection": {"name": "Leaving Soon"}})
        config, cleaner, radarr = build(library=library)
        plex = MagicMock()
        plex.get_library.side_effect = RuntimeError("plex is down")

        with patch("app.deleterr.MediaCleaner", return_value=cleaner), patch("app.deleterr.PlexMediaServer", return_value=plex),                 patch("app.deleterr.StateManager"), patch("app.deleterr.NotificationManager"),                 patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
            instance = Deleterr(config, report=report)

        assert [name for name, _ in instance.library_failures] == ["Films"]

    @staticmethod
    def leaving_soon_run(report, plex):
        library = dict(LIBRARY, leaving_soon={"collection": {"name": "Leaving Soon"}})
        config, cleaner, radarr = build(library=library)
        with patch("app.deleterr.MediaCleaner", return_value=cleaner), patch("app.deleterr.PlexMediaServer", return_value=plex),                 patch("app.deleterr.StateManager"), patch("app.deleterr.NotificationManager"),                 patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
            return Deleterr(config, **({"report": report} if report is not None else {}))

    @staticmethod
    def plex_with_unreadable_collection():
        plex = MagicMock()
        plex.get_collection.return_value.items.side_effect = RuntimeError("plex is down")
        return plex

    def test_an_unreadable_leaving_soon_collection_is_a_failed_library(self):
        report = DryRunReport()

        instance = self.leaving_soon_run(report, self.plex_with_unreadable_collection())

        assert [name for name, _ in instance.library_failures] == ["Films"]
        assert report.to_dict()["libraries"] == []

    def test_an_unreadable_leaving_soon_collection_is_still_skipped_quietly_without_a_report(self):
        instance = self.leaving_soon_run(None, self.plex_with_unreadable_collection())

        assert instance.library_failures == []

    @staticmethod
    def sonarr_label_run(report):
        """A Sonarr Leaving Soon library whose Plex label search fails, through the real PlexMediaServer lookup."""
        library = {"name": "Series", "sonarr": "Sonarr Test", "action_mode": "delete",
                   "leaving_soon": {"labels": {"name": "leaving-soon"}}}
        config = MagicMock(settings={
            "dry_run": True, "plex": {"url": "http://plex.invalid", "token": "t"},
            "radarr": [], "sonarr": [{"name": "Sonarr Test", "url": "http://sonarr.invalid", "api_key": "k"}],
            "libraries": [library],
        })
        plex_library = MagicMock(title="Series")
        plex_library.search.side_effect = RuntimeError("plex is down")
        plex = MagicMock()
        plex.get_library.return_value = plex_library
        plex.get_items_with_label = lambda lib, label, **kwargs: PlexMediaServer.get_items_with_label(plex, lib, label, **kwargs)
        sonarr = MagicMock()
        sonarr.get_disk_space.return_value = []
        sonarr.get_series.return_value = [{"id": 1, "title": "Quiet Show", "statistics": {"sizeOnDisk": 1}}]
        with patch("app.deleterr.MediaCleaner"), patch("app.deleterr.PlexMediaServer", return_value=plex),                 patch("app.deleterr.StateManager"), patch("app.deleterr.NotificationManager"),                 patch("app.deleterr.DRadarr"), patch("app.deleterr.DSonarr", return_value=sonarr):
            return Deleterr(config, **({"report": report} if report is not None else {}))

    def test_a_failed_label_lookup_is_a_failed_library_for_a_sonarr_library(self):
        report = DryRunReport()

        instance = self.sonarr_label_run(report)

        assert [name for name, _ in instance.library_failures] == ["Series"]
        assert report.to_dict()["libraries"] == []

    def test_a_failed_label_lookup_is_still_logged_and_skipped_without_a_report(self):
        instance = self.sonarr_label_run(None)

        assert instance.library_failures == []

    def test_a_library_that_fails_while_tagging_is_not_left_in_the_report_as_finished(self):
        report = DryRunReport()
        plex = MagicMock()
        plex.get_collection.return_value = None

        with patch.object(Deleterr, "_process_library_leaving_soon", side_effect=RuntimeError("tagging failed")):
            instance = self.leaving_soon_run(report, plex)

        assert [name for name, _ in instance.library_failures] == ["Films"]
        assert report.to_dict()["libraries"] == []

    def test_a_tag_exclusion_that_matches_on_the_full_item_names_its_rule(self):
        report = DryRunReport()

        run(report, setup=partial_dusty_comedy(lambda item: setattr(item, "genres", [MagicMock(tag="Horror")])))

        kept = {k["title"]: k for k in library_report(report)["kept"]}
        assert kept["Dusty Comedy"]["rule"] == "exclude.genres"
        assert kept["Dusty Comedy"]["detail"] == "matched on the full Plex metadata"

    def test_a_failed_reload_is_not_reported_as_a_match(self):
        report = DryRunReport()

        def fail(item):
            raise RuntimeError("plex is down")

        run(report, setup=partial_dusty_comedy(fail))

        kept = {k["title"]: k for k in library_report(report)["kept"]}
        assert kept["Dusty Comedy"]["rule"] == "exclude.plex_tags"
        assert "could not be loaded" in kept["Dusty Comedy"]["detail"]

    def test_the_debug_log_is_the_same_with_a_full_item_match(self):
        scenario = partial_dusty_comedy(lambda item: setattr(item, "genres", [MagicMock(tag="Horror")]))

        without_report = capture_log(lambda: run(setup=scenario), at=logging.DEBUG)
        with_report = capture_log(lambda: run(DryRunReport(), setup=scenario), at=logging.DEBUG)

        assert with_report == without_report
        assert "Dusty Comedy has excluded genre" in with_report

    def test_a_failed_library_leaves_nothing_behind_for_the_next_run_of_that_name(self):
        report = DryRunReport()
        instance, _, _ = run(report)
        report.kept("Films", {"id": 99, "title": "Ghost", "year": 2001}, "exclude.titles")

        instance._handle_library_failure("Films", RuntimeError("boom"))
        report.add_library({"name": "Films"}, "movie", "Radarr Test", [], [])

        assert "Ghost" not in titles(report.to_dict()["libraries"][-1]["kept"])

    def test_to_dict_is_json_serialisable_and_marks_dry_run(self):
        report = DryRunReport()
        run(report)

        document = json.loads(json.dumps(report.to_dict()))

        assert document["plan_version"] == 1
        assert document["dry_run"] is True
        assert document["failed_libraries"] == []

    def test_leaving_soon_library_lists_tags_as_next_up(self):
        report = DryRunReport()
        library = dict(LIBRARY, leaving_soon={"collection": {"name": "Leaving Soon"}})
        config, cleaner, radarr = build(library=library)
        deleted = [{"id": 1, "title": "Old Western", "year": 2001, "sizeOnDisk": 1000}]
        preview = [{"id": 6, "title": "Dusty Comedy", "year": 2001, "sizeOnDisk": 6000}]

        with patch("app.deleterr.MediaCleaner", return_value=cleaner), patch("app.deleterr.PlexMediaServer"), \
                patch("app.deleterr.StateManager"), patch("app.deleterr.NotificationManager"), \
                patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"), \
                patch.object(Deleterr, "_process_death_row", return_value=(1000, deleted, preview, [], [], [])), \
                patch.object(Deleterr, "_process_library_leaving_soon"):
            Deleterr(config, report=report)

        films = library_report(report)
        assert films["leaving_soon"] is True
        assert titles(films["would_delete"]) == ["Old Western"]
        assert titles(films["next_up"]) == ["Dusty Comedy"]

    def test_collection_kept_because_a_member_does_not_qualify(self):
        report = DryRunReport()

        def western_collection(cleaner):
            items = cleaner.get_plex_library.return_value.all.return_value
            collection = MagicMock(title="Western Collection")
            collection.items.return_value = [i for i in items if i.ratingKey in (1, 2)]
            cleaner.get_plex_library.return_value.collections.return_value = [collection]

        run(report, setup=western_collection, library=dict(LIBRARY, keep_collections_together=True))

        films = library_report(report)
        assert titles(films["would_delete"]) == ["Dusty Comedy"]
        kept = {k["title"]: k for k in films["kept"]}
        assert (kept["Old Western"]["rule"], kept["Old Western"]["kind"]) == ("keep_collections_together", "condition")


class TestNothingChanges:
    def test_dry_run_deletes_and_notifies_nothing(self, assert_no_deletions):
        instance, radarr, notifications = run(DryRunReport())

        assert_no_deletions(radarr.del_movie)
        notifications.return_value.send_run_summary.assert_not_called()

    def test_report_does_not_change_the_dry_run_log(self):
        without_report = capture_log(run)
        with_report = capture_log(lambda: run(DryRunReport()))

        assert with_report == without_report

    def test_dry_run_log_is_exactly_what_main_prints(self):
        assert capture_log(run) == GOLDEN_LOG


def capture_log(scenario, at=logging.INFO):
    """Every message the deleterr logger emits during the scenario, with timings removed."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    app_logger.logger.addHandler(handler)
    level = app_logger.logger.level
    app_logger.logger.setLevel(at)
    try:
        scenario()
    finally:
        app_logger.logger.removeHandler(handler)
        app_logger.logger.setLevel(level)
    text = re.sub(r"completed in [0-9hms. ]+", "completed in <t>", stream.getvalue())
    return re.sub(r"Duration: [0-9hms. ]+", "Duration: <t>", text)


# Captured by running the same scenario on main, before the report existed.
GOLDEN_LOG = "\n".join([
    "INFO Processing radarr instance: 'Radarr Test'",
    "INFO [1/1] Processing library 'Films'",
    "INFO Plex library loaded (8 items)",
    "INFO [DRY-RUN] [0/1] Would have deleted movie 'Old Western' (1000 B)",
    "INFO Found 8 items, 0 unmatched",
    "INFO Library 'Films' completed in <t>",
    "INFO [DRY-RUN] Would have freed 1000 B of space by deleting movies",
    "INFO [DRY-RUN] Would be deleted (2 items, 13.67 KB):",
    "INFO [DRY-RUN]   1. Dusty Comedy (5.86 KB)",
    "INFO [DRY-RUN]   2. Another Old (7.81 KB)",
    "INFO ============================================================",
    "INFO RUN SUMMARY",
    "INFO ============================================================",
    "INFO [DRY-RUN MODE] No changes were made",
    "INFO Duration: <t>",
    "INFO Libraries processed: 1",
    "INFO Total items deleted: 1",
    "INFO Total space freed: 1000 B",
    "INFO ============================================================",
]) + "\n"


class TestRequesterProtectionReasons:
    """The seerr requester check keeps a title for three different reasons. The report names the real one."""

    LIB = dict(LIBRARY, exclude={"seerr": {"protect_unwatched_requesters": {
        "min_request_age_days": 30, "user_mapping": {"mia_seerr": "mia"}}}})

    def keep(self, request, watched=False):
        report = DryRunReport()
        config, cleaner, radarr = build(library=self.LIB)
        cleaner.report, cleaner._report_library = report, "Films"
        cleaner.seerr = MagicMock()
        cleaner.seerr.get_request_data.return_value = request
        cleaner.seerr.is_requested.return_value = False
        cleaner.watch_provider = MagicMock()
        cleaner.watch_provider.has_user_watched.return_value = watched
        media = {"id": 1, "title": "Old Western", "year": 2001, "tmdbId": 11}
        item = plex_item(1, "Old Western", [], [], 900)

        kept = not cleaner.check_exclusions(self.LIB, media, item, plex_library_key=1)

        report.add_library(self.LIB, "movie", "Radarr Test", [], [])
        return kept, report.to_dict()["libraries"][0]["kept"]

    def request(self, days, requester):
        created = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return {"created_at": created, "requested_by": requester}

    def test_a_request_inside_the_grace_period(self):
        kept, entries = self.keep(self.request(2, {"username": "mia_seerr"}))

        assert kept
        assert entries[0]["rule"] == "exclude.seerr"
        assert "min_request_age_days" in entries[0]["detail"]

    def test_a_requester_who_cannot_be_mapped(self):
        kept, entries = self.keep(self.request(90, {}))

        assert kept
        assert "no Tautulli user" in entries[0]["detail"]

    def test_a_requester_who_has_not_watched_it(self):
        kept, entries = self.keep(self.request(90, {"username": "mia_seerr"}), watched=False)

        assert kept
        assert "has not watched" in entries[0]["detail"]

    def test_a_requester_who_has_watched_it_keeps_nothing(self):
        kept, entries = self.keep(self.request(90, {"username": "mia_seerr"}), watched=True)

        assert not kept
        assert entries == []


class TestReportWithDryRunOnALiveConfig:
    """--dry-run --report-json with dry_run: false in the file. The real Deleterr runs over faked services."""

    def test_writes_the_report_and_changes_nothing(self, monkeypatch, tmp_path, assert_no_deletions):
        config, cleaner, radarr = build(dry_run=False)
        target = tmp_path / "report.json"
        monkeypatch.setattr(deleterr, "load_config", MagicMock(return_value=config))
        monkeypatch.setattr(deleterr, "acquire_instance_lock", MagicMock(side_effect=AssertionError("no lock for a dry run")))
        monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
        monkeypatch.setattr("app.validate.static_issues", MagicMock(return_value=[]))
        monkeypatch.setattr(sys, "argv", ["deleterr", "--dry-run", "--report-json", str(target)])

        with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
                patch("app.deleterr.PlexMediaServer") as plex, patch("app.deleterr.StateManager"), \
                patch("app.deleterr.NotificationManager") as notifications, \
                patch("app.deleterr.DRadarr", return_value=radarr), patch("app.deleterr.DSonarr"):
            with pytest.raises(SystemExit) as exit_info:
                deleterr.main()

        assert exit_info.value.code == 0
        films = json.loads(target.read_text())["libraries"][0]
        assert titles(films["would_delete"]) == ["Old Western"]
        assert config.settings["dry_run"] is True
        assert_no_deletions(radarr.del_movie)
        notifications.return_value.send_run_summary.assert_not_called()
        written = {"get_or_create_collection", "set_collection_visibility", "set_collection_summary",
                   "set_collection_items", "add_label", "remove_label"}
        assert not written & {call[0] for call in plex.return_value.method_calls}


class TestCommand:
    """main() with --report-json. The run itself is faked, so these check the wiring."""

    @pytest.fixture
    def cli(self, monkeypatch, tmp_path):
        config = MagicMock()
        config.settings = {"dry_run": False}
        created = {}

        def fake_deleterr(cfg, report=None):
            created["report"], created["dry_run"] = report, cfg.settings.get("dry_run")
            if report is not None:
                report.add_library(
                    {"name": "Films", "radarr": "Radarr Test"}, "movie", "Radarr Test",
                    [{"id": 1, "title": "Old Western", "year": 2001, "sizeOnDisk": 5}], [],
                )
            return MagicMock(has_fatal_errors=MagicMock(return_value=False), library_failures=[])

        monkeypatch.setattr(deleterr, "load_config", MagicMock(return_value=config))
        monkeypatch.setattr(deleterr, "Deleterr", MagicMock(side_effect=fake_deleterr))
        monkeypatch.setattr(deleterr, "acquire_instance_lock", MagicMock(side_effect=AssertionError("no lock for a dry run")))
        monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
        monkeypatch.setattr(deleterr.logger, "route_console_to_stderr", MagicMock())
        monkeypatch.setattr("app.validate.static_issues", MagicMock(return_value=[]))

        def invoke(*argv):
            monkeypatch.setattr(sys, "argv", ["deleterr", *argv])
            try:
                deleterr.main()
                return 0
            except SystemExit as exit_info:
                return exit_info.code

        invoke.created, invoke.config, invoke.tmp = created, config, tmp_path
        return invoke

    def test_writes_the_report_to_a_file_and_forces_dry_run(self, cli):
        target = cli.tmp / "report.json"

        assert cli("--dry-run", "--report-json", str(target)) == 0

        assert json.loads(target.read_text())["libraries"][0]["would_delete"][0]["title"] == "Old Western"
        assert cli.created["dry_run"] is True
        cli.config.validate.assert_called_once()

    def test_a_dash_prints_the_report_on_stdout_and_logs_go_to_stderr(self, cli, capsys):
        assert cli("--dry-run", "--report-json", "-") == 0

        assert json.loads(capsys.readouterr().out)["libraries"][0]["name"] == "Films"
        deleterr.logger.route_console_to_stderr.assert_called_once()

    def test_a_file_target_keeps_console_logging(self, cli):
        cli("--dry-run", "--report-json", str(cli.tmp / "r.json"))

        deleterr.logger.route_console_to_stderr.assert_not_called()

    def test_report_json_needs_dry_run(self, cli, capsys):
        assert cli("--report-json", "-") == 2

        assert "--dry-run" in capsys.readouterr().err
        deleterr.Deleterr.assert_not_called()

    def test_config_problems_stop_before_any_run(self, cli, monkeypatch, capsys):
        from app.validate import Issue

        monkeypatch.setattr("app.validate.static_issues", MagicMock(return_value=[Issue("schema", "plex.url", "Field required")]))

        assert cli("--dry-run", "--report-json", "-") == 1

        deleterr.Deleterr.assert_not_called()

    def test_an_empty_report_target_is_rejected(self, cli, capsys):
        assert cli("--dry-run", "--report-json", "") == 2

        assert "--report-json" in capsys.readouterr().err
        deleterr.Deleterr.assert_not_called()

    def test_a_permanent_config_error_exits_instead_of_waiting(self, cli):
        cli("--dry-run", "--report-json", str(cli.tmp / "r.json"))

        with pytest.raises(SystemExit) as exit_info:
            cli.config.log_and_exit("Radarr returned 401")
        assert exit_info.value.code == 1
        assert cli.config.VALIDATION_MAX_WAIT_SECONDS == 0

    def test_the_report_path_cannot_be_the_config_or_inside_its_folder(self, cli, capsys):
        config_dir = cli.tmp / "config"
        config_dir.mkdir()
        config_file = config_dir / "settings.yaml"
        config_file.write_text("plex: {}\n", encoding="utf-8")
        link = cli.tmp / "link.json"
        link.symlink_to(config_file)

        for target in (config_file, config_dir / "report.json", link, config_dir / "logs" / ".." / "r.json"):
            assert cli("--config", str(config_file), "--dry-run", "--report-json", str(target)) == 2
            assert "config" in capsys.readouterr().err

        assert config_file.read_text(encoding="utf-8") == "plex: {}\n"
        deleterr.Deleterr.assert_not_called()

    def test_an_unwritable_report_path_fails_before_the_scan(self, cli, capsys):
        for target in (cli.tmp / "missing" / "r.json", cli.tmp):
            assert cli("--dry-run", "--report-json", str(target)) == 2
            assert "--report-json" in capsys.readouterr().err

        deleterr.Deleterr.assert_not_called()
        deleterr.load_config.assert_not_called()

    def test_a_hard_link_to_the_config_is_refused(self, cli, capsys):
        config_file = cli.tmp / "config" / "settings.yaml"
        config_file.parent.mkdir()
        config_file.write_text("plex: {}\n", encoding="utf-8")
        other = cli.tmp / "elsewhere"
        other.mkdir()
        (other / "r.json").hardlink_to(config_file)

        assert cli("--config", str(config_file), "--dry-run", "--report-json", str(other / "r.json")) == 2

        assert config_file.read_text(encoding="utf-8") == "plex: {}\n"

    def test_a_read_only_existing_report_file_is_refused_before_the_scan(self, cli):
        target = cli.tmp / "r.json"
        target.write_text("old", encoding="utf-8")
        target.chmod(0o444)

        assert cli("--dry-run", "--report-json", str(target)) == 2

        deleterr.Deleterr.assert_not_called()
        assert target.read_text(encoding="utf-8") == "old"

    def test_a_path_with_dots_through_a_missing_folder_is_written_where_it_was_checked(self, cli):
        target = cli.tmp / "missing" / ".." / "r.json"

        assert cli("--dry-run", "--report-json", str(target)) == 0

        assert json.loads((cli.tmp / "r.json").read_text())["libraries"][0]["name"] == "Films"

    def test_the_writable_check_leaves_no_file_behind(self, cli):
        target = cli.tmp / "r.json"

        cli("--dry-run", "--report-json", str(target))

        assert target.exists()  # written by the report, not by the check
        assert [p.name for p in cli.tmp.iterdir()] == ["r.json"]

    def test_failed_libraries_make_the_exit_code_nonzero(self, cli, monkeypatch):
        failing = MagicMock(has_fatal_errors=MagicMock(return_value=False), library_failures=[("Films", "boom")])
        monkeypatch.setattr(deleterr, "Deleterr", MagicMock(return_value=failing))

        assert cli("--dry-run", "--report-json", str(cli.tmp / "r.json")) == 1

        assert json.loads((cli.tmp / "r.json").read_text())["failed_libraries"] == [{"name": "Films", "message": "boom"}]

    def test_swap_to_the_config_during_preparation_is_refused(self, cli, monkeypatch, capsys):
        import app.report as report_mod

        config = cli.tmp / "config" / "settings.yaml"
        config.parent.mkdir()
        config.write_text("keep: me\n", encoding="utf-8")
        target = cli.tmp / "report.json"
        target.write_text("old report\n", encoding="utf-8")
        real_problem = report_mod.target_problem

        def swap_after_check(path, config_path):
            problem = real_problem(path, config_path)
            target.unlink()
            target.symlink_to(config)
            return problem

        monkeypatch.setattr(report_mod, "target_problem", swap_after_check)

        assert cli("--config", str(config), "--dry-run", "--report-json", str(target)) == 2

        assert "config" in capsys.readouterr().err
        assert config.read_text(encoding="utf-8") == "keep: me\n"
        deleterr.Deleterr.assert_not_called()

    def test_parent_swap_to_the_config_folder_during_preparation_is_refused(self, cli, monkeypatch, capsys):
        import app.report as report_mod

        config_dir = cli.tmp / "config"
        config_dir.mkdir()
        config = config_dir / "settings.yaml"
        config.write_text("keep: me\n", encoding="utf-8")
        outdir = cli.tmp / "outdir"
        outdir.mkdir()
        target = outdir / "report.json"
        real_problem = report_mod.target_problem

        def swap_parent_after_check(path, config_path):
            problem = real_problem(path, config_path)
            real_outdir = cli.tmp / "outdir_real"
            outdir.rename(real_outdir)
            outdir.symlink_to(config_dir)
            return problem

        monkeypatch.setattr(report_mod, "target_problem", swap_parent_after_check)

        assert cli("--config", str(config), "--dry-run", "--report-json", str(target)) == 2

        assert "--report-json" in capsys.readouterr().err
        assert config.read_text(encoding="utf-8") == "keep: me\n"
        assert not (config_dir / "report.json").exists()
        deleterr.Deleterr.assert_not_called()

    def test_a_writable_report_in_a_read_only_folder_fails_before_the_scan(self, cli, capsys):
        folder = cli.tmp / "locked"
        folder.mkdir()
        target = folder / "r.json"
        target.write_text("old report\n", encoding="utf-8")
        target.chmod(0o666)
        folder.chmod(0o555)
        try:
            assert cli("--dry-run", "--report-json", str(target)) == 2
            assert "cannot be written" in capsys.readouterr().err
            assert target.read_text(encoding="utf-8") == "old report\n"
            deleterr.Deleterr.assert_not_called()
            deleterr.load_config.assert_not_called()
        finally:
            folder.chmod(0o755)

    def test_a_report_in_a_writable_unreadable_folder_is_accepted(self, cli):
        folder = cli.tmp / "writeonly"
        folder.mkdir()
        target = folder / "r.json"
        target.write_text("old report\n", encoding="utf-8")
        folder.chmod(0o333)
        try:
            assert cli("--dry-run", "--report-json", str(target)) == 0
            assert json.loads(target.read_text())["libraries"][0]["name"] == "Films"
        finally:
            folder.chmod(0o755)

    def test_replacing_a_report_keeps_its_group(self, cli):
        other_groups = [g for g in os.getgroups() if g != os.getegid()]
        if not other_groups:
            pytest.skip("need a supplementary group to own the report")
        target = cli.tmp / "r.json"
        target.write_text("old report\n", encoding="utf-8")
        target.chmod(0o640)
        os.chown(target, -1, other_groups[0])
        before = target.stat()

        assert cli("--dry-run", "--report-json", str(target)) == 0

        after = target.stat()
        assert after.st_uid == before.st_uid
        assert after.st_gid == before.st_gid
        assert after.st_gid != os.getegid()
        assert stat.S_IMODE(after.st_mode) == 0o640
        assert json.loads(target.read_text())["libraries"][0]["name"] == "Films"

    def test_a_report_whose_group_cannot_be_restored_fails_before_the_scan(self, cli, monkeypatch):
        other_groups = [g for g in os.getgroups() if g != os.getegid()]
        if not other_groups:
            pytest.skip("need a supplementary group to own the report")
        target = cli.tmp / "r.json"
        target.write_text("old report\n", encoding="utf-8")
        target.chmod(0o640)
        os.chown(target, -1, other_groups[0])

        def refuse_owner(fd, uid, gid):
            raise OSError(1, "Operation not permitted")

        monkeypatch.setattr("app.report.os.fchown", refuse_owner)

        assert cli("--dry-run", "--report-json", str(target)) == 2
        assert target.read_text(encoding="utf-8") == "old report\n"
        assert target.stat().st_gid == other_groups[0]

    def test_replacing_a_report_keeps_its_access_acl(self, cli):
        folder = cli.tmp / "acl"
        folder.mkdir()
        target = folder / "r.json"
        target.write_text("old report\n", encoding="utf-8")
        target.chmod(0o640)
        if not _set_posix_acl(folder, "system.posix_acl_default", _acl_bytes(nobody=0o4, group=0o5, other=0o5)):
            pytest.skip("filesystem does not support POSIX ACLs")
        if not _set_posix_acl(target, "system.posix_acl_access", _acl_bytes(nobody=None, group=0o4, other=0o0)):
            pytest.skip("filesystem does not support POSIX ACLs")
        before = os.getxattr(target, "system.posix_acl_access")

        assert cli("--dry-run", "--report-json", str(target)) == 0

        assert os.getxattr(target, "system.posix_acl_access") == before
        assert stat.S_IMODE(target.stat().st_mode) == 0o640
        assert json.loads(target.read_text())["libraries"][0]["name"] == "Films"

    def test_a_report_acl_that_cannot_be_restored_leaves_the_old_file(self, cli, monkeypatch):
        import app.report as report_mod

        target = cli.tmp / "r.json"
        target.write_text("old report\n", encoding="utf-8")
        target.chmod(0o640)
        if not _set_posix_acl(target, "system.posix_acl_access", _acl_bytes(nobody=None, group=0o4, other=0o0)):
            pytest.skip("filesystem does not support POSIX ACLs")

        def refuse_acl(*_args, **_kwargs):
            raise OSError(1, "Operation not permitted")

        monkeypatch.setattr(report_mod.os, "setxattr", refuse_acl)

        with pytest.raises(OSError):
            cli("--dry-run", "--report-json", str(target))

        assert target.read_text(encoding="utf-8") == "old report\n"

    @pytest.mark.skipif(not _needs_passwordless_sudo(),
                        reason="needs an unprivileged user and passwordless sudo")
    def test_a_report_under_a_searchable_unreadable_folder_is_accepted(self, cli, tmp_path):
        config = cli.tmp / "config" / "settings.yaml"
        config.parent.mkdir()
        config.write_text("plex: {}\n", encoding="utf-8")
        locked = tmp_path / "locked"
        out = locked / "out"
        subprocess.run(["sudo", "-n", "mkdir", "-p", str(out)], check=True)
        subprocess.run(["sudo", "-n", "chown", "root:root", str(locked)], check=True)
        subprocess.run(["sudo", "-n", "chmod", "0711", str(locked)], check=True)
        subprocess.run(["sudo", "-n", "chown", f"{os.getuid()}:{os.getgid()}", str(out)], check=True)
        target = out / "report.json"
        try:
            assert cli("--config", str(config), "--dry-run", "--report-json", str(target)) == 0
            assert json.loads(target.read_text())["libraries"][0]["name"] == "Films"
        finally:
            subprocess.run(["sudo", "-n", "chmod", "0755", str(locked)], check=False)
            subprocess.run(["sudo", "-n", "rm", "-rf", str(locked)], check=False)

    @pytest.mark.skipif(not _needs_passwordless_sudo(),
                        reason="needs an unprivileged user and passwordless sudo")
    def test_a_foreign_report_in_a_sticky_folder_fails_before_the_scan(self, cli, tmp_path, capsys):
        config = cli.tmp / "config" / "settings.yaml"
        config.parent.mkdir()
        config.write_text("plex: {}\n", encoding="utf-8")
        # Keep the root-owned file inside pytest's private temp dir. A
        # predictable name in shared /tmp can be pre-created as a symlink,
        # and sudo touch/chmod would then follow it.
        sticky = tmp_path / "sticky"
        target = sticky / "report.json"
        subprocess.run(["sudo", "-n", "mkdir", str(sticky)], check=True)
        subprocess.run(["sudo", "-n", "chown", "root:root", str(sticky)], check=True)
        subprocess.run(["sudo", "-n", "chmod", "1777", str(sticky)], check=True)
        subprocess.run(
            [
                "sudo",
                "-n",
                sys.executable,
                "-c",
                "import os, sys; "
                "fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666); "
                "os.fchmod(fd, 0o666); "
                "os.close(fd)",
                str(target),
            ],
            check=True,
        )
        try:
            assert cli("--config", str(config), "--dry-run", "--report-json", str(target)) == 2
            assert "cannot be written" in capsys.readouterr().err
            assert target.read_text(encoding="utf-8") == ""
            deleterr.Deleterr.assert_not_called()
        finally:
            subprocess.run(["sudo", "-n", "rm", "-rf", str(sticky)], check=False)


def test_the_static_preflight_logs_nothing(tmp_path):
    from app.validate import static_issues
    import yaml

    settings = {
        "plex": {"url": "http://plex.invalid", "token": "t"},
        "overseerr": {"url": "http://seerr.invalid", "api_key": "k"},
        "libraries": [{"name": "Films", "radarr": "Radarr Test", "action_mode": "delete"}],
    }
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")

    assert capture_log(lambda: static_issues(str(path)), at=logging.DEBUG) == ""


def test_doc_examples_do_not_write_the_report_next_to_the_config():
    # target_problem refuses a path inside the config folder, so a bare report.json would fail.
    for doc in ("docs/cli.md", "README.md"):
        text = open(doc, encoding="utf-8").read()
        assert "--report-json report.json" not in text, doc


class TestReportTargetBinding:
    """The write stays on the path checked before the scan (#445)."""

    def _report(self):
        report = DryRunReport()
        report.add_library(
            {"name": "Films", "radarr": "Radarr Test"}, "movie", "Radarr Test",
            [{"id": 1, "title": "Old Western", "year": 2001, "sizeOnDisk": 5}], [],
        )
        return report

    def test_prepare_target_rejects_the_same_paths_as_before(self, tmp_path):
        config = tmp_path / "config" / "settings.yaml"
        config.parent.mkdir()
        config.write_text("plex: {}\n", encoding="utf-8")

        for target in (str(config), str(config.parent / "report.json"), str(tmp_path)):
            sink, problem = prepare_target(target, str(config))
            assert sink is None
            assert problem is not None
            assert target_problem(target, str(config)) == problem

    def test_a_plain_path_write_still_produces_valid_json(self, tmp_path):
        target = tmp_path / "report.json"

        self._report().write(str(target))

        assert json.loads(target.read_text())["libraries"][0]["name"] == "Films"
        assert list(tmp_path.iterdir()) == [target]

    def test_stdout_target_still_prints_json(self, capsys):
        self._report().write("-")

        assert json.loads(capsys.readouterr().out)["dry_run"] is True

    def test_symlink_swapped_in_after_bind_does_not_overwrite_the_config(self, tmp_path):
        config = tmp_path / "config" / "settings.yaml"
        config.parent.mkdir()
        config.write_text("keep: me\n", encoding="utf-8")
        target = tmp_path / "report.json"

        sink, problem = prepare_target(str(target), str(config))
        assert problem is None

        target.symlink_to(config)
        self._report().write(sink)
        sink.close()

        assert config.read_text(encoding="utf-8") == "keep: me\n"
        assert not target.is_symlink()
        assert json.loads(target.read_text())["libraries"][0]["would_delete"][0]["title"] == "Old Western"

    def test_swapped_acl_is_not_copied_onto_the_published_report(self, tmp_path):
        target = tmp_path / "report.json"
        target.write_text("old report\n", encoding="utf-8")
        target.chmod(0o600)
        if not _set_posix_acl(target, "system.posix_acl_access", _acl_bytes(nobody=None, group=0o0, other=0o0)):
            pytest.skip("filesystem does not support POSIX ACLs")
        original_acl = os.getxattr(target, "system.posix_acl_access")
        original_mode = stat.S_IMODE(target.stat().st_mode)

        with ReportTarget(str(target)) as sink:
            target.unlink()
            target.write_text("attacker\n", encoding="utf-8")
            target.chmod(0o644)
            swapped = _acl_bytes(nobody=0o4, group=0o4, other=0o4)
            assert _set_posix_acl(target, "system.posix_acl_access", swapped)
            self._report().write(sink)

        assert stat.S_IMODE(target.stat().st_mode) == original_mode
        assert os.getxattr(target, "system.posix_acl_access") == original_acl
        assert os.getxattr(target, "system.posix_acl_access") != swapped
        assert json.loads(target.read_text())["libraries"][0]["name"] == "Films"

    def test_symlink_swap_keeps_the_prepared_report_acl(self, tmp_path):
        target = tmp_path / "report.json"
        target.write_text("old report\n", encoding="utf-8")
        target.chmod(0o640)
        if not _set_posix_acl(target, "system.posix_acl_access", _acl_bytes(nobody=None, group=0o4, other=0o0)):
            pytest.skip("filesystem does not support POSIX ACLs")
        original = os.getxattr(target, "system.posix_acl_access")
        original_mode = stat.S_IMODE(target.stat().st_mode)
        other = tmp_path / "other.json"
        other.write_text("other\n", encoding="utf-8")
        other.chmod(0o666)

        with ReportTarget(str(target)) as sink:
            target.unlink()
            target.symlink_to(other)
            self._report().write(sink)

        assert not target.is_symlink()
        assert stat.S_IMODE(target.stat().st_mode) == original_mode
        assert os.getxattr(target, "system.posix_acl_access") == original
        assert other.read_text(encoding="utf-8") == "other\n"

    def test_acl_is_kept_when_proc_self_fd_is_unavailable(self, tmp_path, monkeypatch):
        import app.report as report_mod

        target = tmp_path / "report.json"
        target.write_text("old report\n", encoding="utf-8")
        target.chmod(0o640)
        if not _set_posix_acl(target, "system.posix_acl_access", _acl_bytes(nobody=0o4, group=0o4, other=0o0)):
            pytest.skip("filesystem does not support POSIX ACLs")
        original = os.getxattr(target, "system.posix_acl_access")
        real_isdir = os.path.isdir

        def no_proc(path):
            if os.fspath(path) == "/proc/self/fd":
                return False
            return real_isdir(path)

        monkeypatch.setattr(report_mod.os.path, "isdir", no_proc)
        config = tmp_path / "config" / "settings.yaml"
        config.parent.mkdir()
        config.write_text("plex: {}\n", encoding="utf-8")

        sink, problem = prepare_target(str(target), str(config))
        assert problem is None
        self._report().write(sink)
        sink.close()

        assert os.getxattr(target, "system.posix_acl_access") == original

    def test_fifo_prepare_does_not_wait_for_a_writer(self, tmp_path, monkeypatch):
        import app.report as report_mod

        monkeypatch.setattr(
            report_mod,
            "_entry_open_flags",
            lambda: os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
        )
        target = tmp_path / "report.json"
        os.mkfifo(target)
        config = tmp_path / "config" / "settings.yaml"
        config.parent.mkdir()
        config.write_text("plex: {}\n", encoding="utf-8")

        sink, problem = prepare_target(str(target), str(config))
        assert problem is None
        self._report().write(sink)
        sink.close()

        assert stat.S_ISREG(target.stat().st_mode)
        assert json.loads(target.read_text())["libraries"][0]["name"] == "Films"

    def test_existing_report_swapped_for_a_symlink_after_bind_is_replaced_not_followed(self, tmp_path):
        config = tmp_path / "config" / "settings.yaml"
        config.parent.mkdir()
        config.write_text("keep: me\n", encoding="utf-8")
        target = tmp_path / "report.json"
        target.write_text("old report\n", encoding="utf-8")

        with ReportTarget(str(target)) as sink:
            target.unlink()
            target.symlink_to(config)
            self._report().write(sink)

        assert config.read_text(encoding="utf-8") == "keep: me\n"
        assert json.loads(target.read_text())["dry_run"] is True

    def test_parent_directory_swapped_after_bind_cannot_redirect_the_write(self, tmp_path):
        outdir = tmp_path / "outdir"
        outdir.mkdir()
        target = outdir / "report.json"
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        config = config_dir / "settings.yaml"
        config.write_text("keep: me\n", encoding="utf-8")

        with ReportTarget(str(target)) as sink:
            real_outdir = tmp_path / "outdir_real"
            outdir.rename(real_outdir)
            outdir.symlink_to(config_dir)
            self._report().write(sink)

        assert config.read_text(encoding="utf-8") == "keep: me\n"
        assert not (config_dir / "report.json").exists()
        assert json.loads((real_outdir / "report.json").read_text())["libraries"][0]["name"] == "Films"

    def test_cli_survives_a_symlink_swap_during_the_scan(self, cli_with_swap, tmp_path):
        config = tmp_path / "config" / "settings.yaml"
        config.parent.mkdir()
        config.write_text("plex: {}\n", encoding="utf-8")
        target = tmp_path / "report.json"

        assert cli_with_swap(str(target), str(config), swap_to=config) == 0

        assert config.read_text(encoding="utf-8") == "plex: {}\n"
        assert json.loads(target.read_text())["libraries"][0]["name"] == "Films"


@pytest.fixture
def cli_with_swap(monkeypatch):
    """Like TestCommand.cli, but the fake Deleterr can swap the report path mid-run."""
    config = MagicMock()
    config.settings = {"dry_run": False}

    def fake_deleterr(cfg, report=None, swap=None):
        if swap is not None:
            path, link_to = swap
            Path(path).unlink(missing_ok=True)
            Path(path).symlink_to(link_to)
        if report is not None:
            report.add_library(
                {"name": "Films", "radarr": "Radarr Test"}, "movie", "Radarr Test",
                [{"id": 1, "title": "Old Western", "year": 2001, "sizeOnDisk": 5}], [],
            )
        return MagicMock(has_fatal_errors=MagicMock(return_value=False), library_failures=[])

    monkeypatch.setattr(deleterr, "load_config", MagicMock(return_value=config))
    monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
    monkeypatch.setattr(deleterr.logger, "route_console_to_stderr", MagicMock())
    monkeypatch.setattr("app.validate.static_issues", MagicMock(return_value=[]))

    def invoke(report_path, config_path, swap_to=None):
        def side_effect(cfg, report=None):
            return fake_deleterr(
                cfg, report=report,
                swap=(report_path, swap_to) if swap_to is not None else None,
            )

        monkeypatch.setattr(deleterr, "Deleterr", MagicMock(side_effect=side_effect))
        monkeypatch.setattr(sys, "argv", [
            "deleterr", "--config", config_path, "--dry-run", "--report-json", report_path,
        ])
        try:
            deleterr.main()
            return 0
        except SystemExit as exit_info:
            return exit_info.code

    return invoke
