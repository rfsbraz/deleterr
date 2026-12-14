import logging
import os
from unittest.mock import patch

from app.config import Config, load_config
from app.modules import seerr, tautulli, tracearr, trakt

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE_CONFIG = os.path.join(REPO_ROOT, "config", "settings.yaml.example")


def test_shipped_example_passes_startup_validation(caplog):
    """The shipped settings.yaml.example must pass validation as-is (#419)."""
    config = load_config(EXAMPLE_CONFIG)
    assert config.settings.get("libraries"), "example config should define libraries"

    with patch("app.config.hang_on_error", side_effect=SystemExit(1)) as hang, \
         patch("app.config.test_radarr_connection", return_value=True), \
         patch.object(Config, "test_api_connection", return_value=True), \
         patch.object(Config, "validate_watch_status", autospec=True,
                      side_effect=Config.validate_watch_status) as validate_watch_status, \
         patch.object(trakt.Trakt, "test_connection"), \
         patch.object(tautulli.Tautulli, "test_connection"), \
         patch.object(seerr.Seerr, "test_connection", return_value=True), \
         patch.object(tracearr.Tracearr, "test_connection"), \
         patch("app.modules.tautulli.RawAPI"), \
         patch("app.modules.plex_watch_provider.PlexServer"), \
         caplog.at_level(logging.ERROR, logger="deleterr"):
        try:
            config.validate()
            exited = False
        except SystemExit:
            exited = True

    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    exit_messages = [call.args[0] for call in hang.call_args_list]
    assert not exited, exit_messages or errors
    assert not errors, errors
    hang.assert_not_called()

    validated_libraries = [call.args[1]["name"] for call in validate_watch_status.call_args_list]
    assert validated_libraries == [library["name"] for library in config.settings["libraries"]]
