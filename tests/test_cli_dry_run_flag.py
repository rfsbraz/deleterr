# encoding: utf-8
"""--dry-run on the command line must stop every delete and Plex write, whatever the config says (#442)."""

import logging
import sys
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app import deleterr
from app.config import Config
from app.deleterr import Deleterr
from app.media_cleaner import MediaCleaner

NOW = datetime.now()
TITLES = {1: "Old Western", 2: "Dusty Comedy", 3: "Another Old"}

PLEX_WRITES = {
    "get_or_create_collection", "set_collection_visibility", "set_collection_summary",
    "set_collection_items", "add_label", "remove_label",
}

MOVIES = {"name": "Films", "radarr": "Radarr Test", "action_mode": "delete",
          "added_at_threshold": 30, "max_actions_per_run": 2}
SHOWS = {"name": "Series", "sonarr": "Sonarr Test", "action_mode": "delete",
         "added_at_threshold": 30, "max_actions_per_run": 2}
LEAVING_SOON = {"collection": {"name": "Leaving Soon"}}
LIBRARIES = {
    "movies": MOVIES,
    "movies-leaving-soon": dict(MOVIES, leaving_soon=LEAVING_SOON),
    "shows": SHOWS,
    "shows-leaving-soon": dict(SHOWS, leaving_soon=LEAVING_SOON),
}


def plex_item(key, title, kind):
    return MagicMock(
        guid=f"plex://{kind}/{key}", guids=[MagicMock(id=f"{'tmdb' if kind == 'movie' else 'tvdb'}://{key}")],
        ratingKey=key, title=title, year=2001, collections=[], genres=[], labels=[], studio=None,
        addedAt=NOW - timedelta(days=900), isPartialObject=lambda: False,
    )


def arr_movies():
    return [
        {"id": k, "title": t, "year": 2001, "alternateTitles": [], "movieFileId": 1, "tmdbId": k,
         "sizeOnDisk": 1000 * k, "path": f"/movies/{t}"}
        for k, t in TITLES.items()
    ]


def arr_series():
    return [
        {"id": k, "title": t, "year": 2001, "alternateTitles": [], "tvdbId": k, "path": f"/tv/{t}",
         "statistics": {"sizeOnDisk": 1000 * k, "episodeFileCount": 1, "episodeCount": 1}, "seasons": [],
         "added": (NOW - timedelta(days=900)).isoformat() + "Z", "status": "ended", "ended": True, "seriesType": "standard"}
        for k, t in TITLES.items()
    ]


def build_config(library, dry_run, scheduler=False):
    settings = {
        "plex": {"url": "http://plex.invalid", "token": "t"},
        "radarr": [{"name": "Radarr Test", "url": "http://radarr.invalid", "api_key": "k"}],
        "sonarr": [{"name": "Sonarr Test", "url": "http://sonarr.invalid", "api_key": "k"}],
        "scheduler": {"enabled": scheduler},
        "libraries": [library],
    }
    if dry_run is not None:
        settings["dry_run"] = dry_run
    return MagicMock(settings=settings)


def build_fakes(config, kind):
    items = [plex_item(k, t, kind) for k, t in TITLES.items()]
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = items

    radarr = MagicMock()
    radarr.get_disk_space.return_value = []
    radarr.get_movies.return_value = arr_movies()
    sonarr = MagicMock()
    sonarr.get_disk_space.return_value = []
    sonarr.get_series.return_value = arr_series()
    sonarr.get_episode.return_value = [{"id": 10, "episodeFileId": 5}]

    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)
    cleaner.get_plex_library = MagicMock(return_value=plex_library)
    cleaner.watch_provider = MagicMock()
    cleaner.watch_provider.get_activity.return_value = {}

    plex = MagicMock()
    by_title = {i.title: i for i in items}
    plex.find_item.side_effect = lambda library, title, *a, **k: by_title.get(title)
    plex.get_library.return_value = plex_library
    plex.set_collection_items.return_value = (MagicMock(), None)
    # The first title was tagged on a previous run, so it is on death row. The others are untagged.
    plex.get_collection.return_value = MagicMock(items=MagicMock(return_value=items[:1]))
    cleaner.media_server = plex
    return cleaner, plex, radarr, sonarr


def plex_writes(plex):
    return [c[0] for c in plex.mock_calls if c[0] in PLEX_WRITES]


def run_main(monkeypatch, config, *flags, mode="--run-once"):
    monkeypatch.setattr(sys, "argv", ["deleterr", "--config", "unused.yaml", mode, *flags])
    monkeypatch.setattr(deleterr, "load_config", MagicMock(return_value=config))
    monkeypatch.setattr(deleterr, "acquire_instance_lock", MagicMock(return_value=True))
    monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
    deleterr.main()


def run_cli(monkeypatch, library_key, config_dry_run, flags):
    """main() as the container runs it: flags on the command line, dry_run only in the config."""
    library = LIBRARIES[library_key]
    kind = "movie" if library_key.startswith("movies") else "show"
    config = build_config(library, config_dry_run)
    cleaner, plex, radarr, sonarr = build_fakes(config, kind)
    real_deleterr = Deleterr

    def make_deleterr(cfg):
        with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
                patch("app.deleterr.PlexMediaServer", return_value=plex), \
                patch("app.deleterr.StateManager"), patch("app.deleterr.NotificationManager"), \
                patch("app.deleterr.DRadarr", return_value=radarr), \
                patch("app.deleterr.DSonarr", return_value=sonarr):
            return real_deleterr(cfg)

    monkeypatch.setattr(deleterr, "Deleterr", make_deleterr)
    run_main(monkeypatch, config, *flags)
    arr_deletes = radarr.del_movie.call_count + sonarr.del_series.call_count + sonarr.del_episode_file.call_count
    return arr_deletes, plex_writes(plex), config


@pytest.mark.parametrize("library_key", LIBRARIES)
@pytest.mark.parametrize("config_dry_run", [False, True, None], ids=["config-false", "config-true", "config-absent"])
def test_dry_run_flag_changes_nothing(monkeypatch, library_key, config_dry_run):
    arr_deletes, writes, config = run_cli(monkeypatch, library_key, config_dry_run, ["--dry-run"])

    assert arr_deletes == 0
    assert writes == []
    assert config.settings.get("dry_run") is True


@pytest.mark.parametrize("library_key", LIBRARIES)
@pytest.mark.parametrize("config_dry_run", [True, None], ids=["config-true", "config-absent"])
def test_no_flag_with_dry_run_true_or_absent_changes_nothing(monkeypatch, library_key, config_dry_run):
    arr_deletes, writes, _ = run_cli(monkeypatch, library_key, config_dry_run, [])

    assert arr_deletes == 0
    assert writes == []


@pytest.mark.parametrize("library_key", LIBRARIES)
def test_no_flag_with_dry_run_false_still_deletes(monkeypatch, library_key):
    """Control: the harness sees deletes, so the passes above mean something."""
    arr_deletes, writes, config = run_cli(monkeypatch, library_key, False, [])

    assert arr_deletes > 0
    assert config.settings["dry_run"] is False


@pytest.mark.parametrize("flags", [["--dry-run"], []], ids=["flag", "no-flag"])
@pytest.mark.parametrize("config_dry_run, expected", [(False, False), (True, True), (None, None)])
def test_scheduler_mode_gets_the_flag(monkeypatch, flags, config_dry_run, expected):
    config = build_config(MOVIES, config_dry_run, scheduler=True)
    seen = {}

    def scheduler_factory(cfg):
        seen["dry_run"] = cfg.settings.get("dry_run", "absent")
        return MagicMock()

    with patch("app.scheduler.DeleterrScheduler", side_effect=scheduler_factory):
        run_main(monkeypatch, config, *flags, mode="--scheduler")

    if flags:
        assert seen["dry_run"] is True
    else:
        assert seen["dry_run"] == ("absent" if expected is None else expected)


@pytest.mark.parametrize("flags", [["--dry-run"], []], ids=["flag", "no-flag"])
@pytest.mark.parametrize("config_dry_run", [False, True, None], ids=["config-false", "config-true", "config-absent"])
def test_free_up_gets_the_flag(monkeypatch, flags, config_dry_run):
    config = build_config(MOVIES, config_dry_run)
    seen = {}

    def cleaner_factory(cfg):
        seen["dry_run"] = cfg.settings.get("dry_run", "absent")
        return MagicMock()

    monkeypatch.setattr("app.on_demand.OnDemandCleaner", MagicMock(side_effect=cleaner_factory))
    run_main(monkeypatch, config, "--free-up", "1TB", *flags)

    if flags:
        assert seen["dry_run"] is True
    else:
        assert seen["dry_run"] == ("absent" if config_dry_run is None else config_dry_run)


BANNER = "Running in dry-run mode, no changes will be made."


def banner_lines(monkeypatch, caplog, config_dry_run, flags, mode):
    """Real Config.validate, so the startup banner comes from the code that prints it."""
    settings = {"scheduler": {"enabled": mode == "--scheduler"}}
    if config_dry_run is not None:
        settings["dry_run"] = config_dry_run
    # A real init_logger() elsewhere in the suite turns propagation off, which hides records from caplog.
    monkeypatch.setattr(logging.getLogger("deleterr"), "propagate", True)
    config = Config(settings)
    with patch.object(Config, "validate_config", return_value=True), \
            patch("app.scheduler.DeleterrScheduler"), \
            patch("app.deleterr.Deleterr", return_value=MagicMock(has_fatal_errors=lambda: False)), \
            caplog.at_level(logging.INFO, logger="deleterr"):
        run_main(monkeypatch, config, *flags, mode=mode)
    return [r.getMessage() for r in caplog.records if r.getMessage() == BANNER], config


@pytest.mark.parametrize("mode", ["--run-once", "--scheduler"])
@pytest.mark.parametrize("config_dry_run", [False, None], ids=["config-false", "config-absent"])
def test_dry_run_flag_alone_prints_the_dry_run_banner(monkeypatch, caplog, config_dry_run, mode):
    banners, config = banner_lines(monkeypatch, caplog, config_dry_run, ["--dry-run"], mode)

    assert banners == [BANNER]
    assert config.settings["dry_run"] is True


def test_banner_is_printed_once_when_config_and_flag_agree(monkeypatch, caplog):
    banners, _ = banner_lines(monkeypatch, caplog, True, ["--dry-run"], "--run-once")

    assert banners == [BANNER]


def test_no_banner_for_a_real_run(monkeypatch, caplog):
    banners, config = banner_lines(monkeypatch, caplog, False, [], "--run-once")

    assert banners == []
    assert config.settings["dry_run"] is False
