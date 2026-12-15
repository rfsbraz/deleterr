"""The CLI before --validate (#431): same flags, same flow. These pass on main too."""

import sys
from unittest.mock import MagicMock

import pytest

from app import deleterr


@pytest.fixture
def cli(monkeypatch):
    config = MagicMock()
    config.settings = {"scheduler": {"enabled": False}}
    fakes = {
        "load_config": MagicMock(return_value=config),
        "Deleterr": MagicMock(return_value=MagicMock(has_fatal_errors=MagicMock(return_value=False))),
        "acquire_instance_lock": MagicMock(return_value=True),
        "DeleterrScheduler": MagicMock(),
        "OnDemandCleaner": MagicMock(),
    }
    monkeypatch.setattr(deleterr, "load_config", fakes["load_config"])
    monkeypatch.setattr(deleterr, "Deleterr", fakes["Deleterr"])
    monkeypatch.setattr(deleterr, "acquire_instance_lock", fakes["acquire_instance_lock"])
    monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
    monkeypatch.setattr("app.scheduler.DeleterrScheduler", fakes["DeleterrScheduler"])
    monkeypatch.setattr("app.on_demand.OnDemandCleaner", fakes["OnDemandCleaner"])
    fakes["config"] = config

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["deleterr", *argv])
        deleterr.main()

    run.fakes = fakes
    return run


def test_default_run_loads_validates_and_runs_once(cli):
    cli("--config", "/tmp/example.yaml")

    cli.fakes["load_config"].assert_called_once_with("/tmp/example.yaml")
    cli.fakes["config"].validate.assert_called_once()
    cli.fakes["Deleterr"].assert_called_once_with(cli.fakes["config"])


def test_scheduler_flag_still_overrides_the_config(cli):
    cli("--scheduler")

    cli.fakes["DeleterrScheduler"].assert_called_once_with(cli.fakes["config"])
    cli.fakes["Deleterr"].assert_not_called()


def test_run_once_flag_still_overrides_the_config(cli):
    cli.fakes["config"].settings = {"scheduler": {"enabled": True}}

    cli("--run-once")

    cli.fakes["Deleterr"].assert_called_once()
    cli.fakes["DeleterrScheduler"].assert_not_called()


def test_free_up_still_runs_the_on_demand_cleaner(cli):
    cli("--free-up", "1TB", "--free-up-path", "/data/media", "--dry-run")

    cli.fakes["OnDemandCleaner"].assert_called_once_with(cli.fakes["config"])
    run = cli.fakes["OnDemandCleaner"].return_value.run
    run.assert_called_once()
    assert run.call_args.kwargs == {"free_up_path": "/data/media"}
    assert cli.fakes["config"].settings["dry_run"] is True
    cli.fakes["Deleterr"].assert_not_called()


def test_dry_run_alone_forces_dry_run_in_a_normal_run(cli):
    cli("--dry-run")

    cli.fakes["Deleterr"].assert_called_once()
    assert cli.fakes["config"].settings["dry_run"] is True


def test_json_flag_alone_changes_nothing(cli):
    cli("--json")

    cli.fakes["Deleterr"].assert_called_once()
    deleterr.logger.init_logger.assert_called_once()
