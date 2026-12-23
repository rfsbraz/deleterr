import logging
import os
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest
import yaml

from app.config import Config, load_yaml
from app.constants import (
    SETTINGS_PER_ACTION,
    SETTINGS_PER_INSTANCE,
    VALID_ACTION_MODES,
    VALID_INSTANCE_TYPES,
    VALID_SORT_FIELDS,
    VALID_SORT_ORDERS,
)


@pytest.fixture(autouse=True)
def mock_hang_on_error():
    """Mock hang_on_error to raise SystemExit instead of hanging forever.

    This is needed because the production code hangs to prevent Docker
    restart loops, but tests need the old exit behavior.
    """
    def raise_exit(msg):
        raise SystemExit(1)

    with patch("app.config.hang_on_error", side_effect=raise_exit):
        yield


# Test case for validate_libraries
@pytest.mark.parametrize(
    "library_config",
    [
        {
            "name": "TV Shows",
            "action_mode": "delete",
            "sonarr": "test",
        }
    ],
)
def test_validate_valid_action_modes(library_config):
    sonarr_config = [
        {"name": "test", "url": "http://localhost:8989", "api_key": "API_KEY"}
    ]
    validator = Config({"libraries": [library_config], "sonarr": sonarr_config})

    assert validator.validate_libraries()


def test_validate_invalid_action_modes():
    sonarr_config = [
        {"name": "test", "url": "http://localhost:8989", "api_key": "API_KEY"}
    ]
    library_config = {
        "name": "TV Shows",
        "action_mode": "invalid_mode",
        "sonarr": "test",
    }
    validator = Config({"libraries": [library_config], "sonarr": sonarr_config})

    with pytest.raises(SystemExit):
        validator.validate_libraries()


# Test case for validate_libraries
@pytest.mark.parametrize(
    "library_config",
    [
        (
            {
                "name": "TV Shows",
                "action_mode": "delete",
                "sort": {"field": "invalid_field", "order": "asc"},
            }
        ),
        (
            {
                "name": "TV Shows",
                "action_mode": "delete",
                "sort": {"field": "title", "order": "invalid_order"},
            }
        ),
    ],
)
def test_invalid_sorting_options(library_config):
    validator = Config({"libraries": [library_config]})

    with pytest.raises(SystemExit):
        validator.validate_libraries()


@pytest.mark.parametrize("action_mode", VALID_ACTION_MODES)
@pytest.mark.parametrize("setting", SETTINGS_PER_ACTION.keys())
@pytest.mark.parametrize("instance", VALID_INSTANCE_TYPES)
def test_settings_per_instance_and_action_mode(action_mode, setting, instance):
    library_config = {
        "name": "TV Shows",
        "action_mode": action_mode,
        instance: "test",
        setting: {"root_folder": "/data/archive"} if setting == "move" else True,
    }

    instance_config = [
        {"name": "test", "url": "http://localhost:8989", "api_key": "API_KEY"}
    ]

    validator = Config({"libraries": [library_config], instance: instance_config})

    if (
        # If the setting is valid for the action mode or the action mode is not specified
        (setting in SETTINGS_PER_ACTION and action_mode in SETTINGS_PER_ACTION[setting])
        or (setting not in SETTINGS_PER_ACTION)
    ) and (
        (
            # And if the setting is valid for the instance
            setting in SETTINGS_PER_INSTANCE
            and instance in SETTINGS_PER_INSTANCE[setting]
        )
        # Or the instance is not specified
        or (setting not in SETTINGS_PER_INSTANCE)
    ):
        # Then the validation should pass
        assert validator.validate_libraries() == True
    else:
        # Otherwise, the validation should fail
        with pytest.raises(SystemExit):
            validator.validate_libraries()


# Test case for validate_libraries
@pytest.mark.parametrize("sort_field", VALID_SORT_FIELDS)
@pytest.mark.parametrize("sort_order", VALID_SORT_ORDERS)
def test_valid_sorting_options(sort_field, sort_order):
    library_config = {
        "name": "TV Shows",
        "action_mode": "delete",
        "sonarr": "test",
        "sort": {"field": sort_field, "order": sort_order},
    }

    sonarr_config = [
        {"name": "test", "url": "http://localhost:8989", "api_key": "API_KEY"}
    ]

    validator = Config({"libraries": [library_config], "sonarr": sonarr_config})
    assert validator.validate_libraries() == True


# Test cases for JustWatch validation
class TestJustWatchValidation:
    def test_valid_justwatch_available_on(self):
        library_config = {
            "name": "Movies",
            "action_mode": "delete",
            "radarr": "test",
            "exclude": {
                "justwatch": {
                    "country": "US",
                    "available_on": ["netflix", "amazon"],
                }
            },
        }
        radarr_config = [
            {"name": "test", "url": "http://localhost:7878", "api_key": "API_KEY"}
        ]
        validator = Config({"libraries": [library_config], "radarr": radarr_config})
        assert validator.validate_libraries() == True

    def test_valid_justwatch_not_available_on(self):
        library_config = {
            "name": "Movies",
            "action_mode": "delete",
            "radarr": "test",
            "exclude": {
                "justwatch": {
                    "country": "US",
                    "not_available_on": ["netflix"],
                }
            },
        }
        radarr_config = [
            {"name": "test", "url": "http://localhost:7878", "api_key": "API_KEY"}
        ]
        validator = Config({"libraries": [library_config], "radarr": radarr_config})
        assert validator.validate_libraries() == True

    def test_valid_justwatch_with_global_country(self):
        library_config = {
            "name": "Movies",
            "action_mode": "delete",
            "radarr": "test",
            "exclude": {
                "justwatch": {
                    "available_on": ["netflix"],
                }
            },
        }
        radarr_config = [
            {"name": "test", "url": "http://localhost:7878", "api_key": "API_KEY"}
        ]
        # Global JustWatch config provides the country
        validator = Config({
            "libraries": [library_config],
            "radarr": radarr_config,
            "justwatch": {"country": "US"},
        })
        assert validator.validate_libraries() == True

    def test_invalid_justwatch_mutually_exclusive_modes(self):
        library_config = {
            "name": "Movies",
            "action_mode": "delete",
            "radarr": "test",
            "exclude": {
                "justwatch": {
                    "country": "US",
                    "available_on": ["netflix"],
                    "not_available_on": ["amazon"],  # Both modes - invalid
                }
            },
        }
        radarr_config = [
            {"name": "test", "url": "http://localhost:7878", "api_key": "API_KEY"}
        ]
        validator = Config({"libraries": [library_config], "radarr": radarr_config})

        with pytest.raises(SystemExit):
            validator.validate_libraries()

    def test_invalid_justwatch_missing_country(self):
        library_config = {
            "name": "Movies",
            "action_mode": "delete",
            "radarr": "test",
            "exclude": {
                "justwatch": {
                    "available_on": ["netflix"],
                    # Missing country - invalid
                }
            },
        }
        radarr_config = [
            {"name": "test", "url": "http://localhost:7878", "api_key": "API_KEY"}
        ]
        # No global JustWatch config either
        validator = Config({"libraries": [library_config], "radarr": radarr_config})

        with pytest.raises(SystemExit):
            validator.validate_libraries()

    def test_invalid_justwatch_providers_not_list(self):
        library_config = {
            "name": "Movies",
            "action_mode": "delete",
            "radarr": "test",
            "exclude": {
                "justwatch": {
                    "country": "US",
                    "available_on": "netflix",  # Should be a list, not a string
                }
            },
        }
        radarr_config = [
            {"name": "test", "url": "http://localhost:7878", "api_key": "API_KEY"}
        ]
        validator = Config({"libraries": [library_config], "radarr": radarr_config})

        with pytest.raises(SystemExit):
            validator.validate_libraries()

    def test_no_justwatch_config_is_valid(self):
        """Libraries without JustWatch config should still be valid."""
        library_config = {
            "name": "Movies",
            "action_mode": "delete",
            "radarr": "test",
        }
        radarr_config = [
            {"name": "test", "url": "http://localhost:7878", "api_key": "API_KEY"}
        ]
        validator = Config({"libraries": [library_config], "radarr": radarr_config})
        assert validator.validate_libraries() == True


class TestQualityProfileExclusionValidation:
    """quality_profiles exclusions must be validated without requiring a tags
    exclusion, and against every configured instance."""

    def _radarr_library(self, exclude):
        return {
            "name": "Movies",
            "action_mode": "delete",
            "radarr": "test",
            "exclude": {"radarr": exclude},
        }

    def test_radarr_quality_profiles_without_tags_does_not_raise(self):
        library = self._radarr_library({"quality_profiles": ["HD-1080p"]})
        radarr_config = [
            {"name": "test", "url": "http://localhost:7878", "api_key": "API_KEY"}
        ]
        validator = Config({"libraries": [library], "radarr": radarr_config})

        mock_instance = MagicMock()
        mock_instance.get_quality_profiles.return_value = [{"name": "HD-1080p"}]

        with patch("app.config.DRadarr", return_value=mock_instance):
            assert validator.validate_radarr_exclusions(library) is True

        mock_instance.get_quality_profiles.assert_called_once()

    def test_radarr_quality_profiles_checked_against_all_instances(self, caplog):
        import logging

        library = self._radarr_library({"quality_profiles": ["HD-1080p"]})
        radarr_config = [
            {"name": "first", "url": "http://localhost:7878", "api_key": "API_KEY"},
            {"name": "second", "url": "http://localhost:7879", "api_key": "API_KEY"},
        ]
        validator = Config({"libraries": [library], "radarr": radarr_config})

        # Profile exists in the first instance but not in the second
        first = MagicMock()
        first.get_quality_profiles.return_value = [{"name": "HD-1080p"}]
        second = MagicMock()
        second.get_quality_profiles.return_value = [{"name": "SD"}]

        with patch("app.config.DRadarr", side_effect=[first, second]):
            with caplog.at_level(logging.WARNING):
                assert validator.validate_radarr_exclusions(library) is True

        warnings = [r.message for r in caplog.records]
        assert any(
            "HD-1080p" in message and "second" in message for message in warnings
        ), f"Expected warning for instance 'second', got: {warnings}"
        assert not any("first" in message for message in warnings)

    def test_sonarr_quality_profiles_without_tags_does_not_raise(self):
        library = {
            "name": "TV Shows",
            "action_mode": "delete",
            "sonarr": "test",
            "exclude": {"sonarr": {"quality_profiles": ["HD-1080p"]}},
        }
        sonarr_config = [
            {"name": "test", "url": "http://localhost:8989", "api_key": "API_KEY"}
        ]
        validator = Config({"libraries": [library], "sonarr": sonarr_config})

        mock_instance = MagicMock()
        mock_instance.get_quality_profiles.return_value = [{"name": "HD-1080p"}]

        with patch("app.config.DSonarr", return_value=mock_instance):
            assert validator.validate_sonarr_exclusions(library) is True

        mock_instance.get_quality_profiles.assert_called_once()


# Test cases for preview_next schema validation
class TestPreviewNextSchema:
    """Tests for preview_next configuration field."""

    def test_preview_next_default_is_none(self):
        """preview_next defaults to None (inherit from max_actions)."""
        from app.schema import LibraryConfig

        config = LibraryConfig(name="Test", action_mode="delete", radarr="test")
        assert config.preview_next is None

    def test_preview_next_accepts_positive_int(self):
        """preview_next accepts positive integers."""
        from app.schema import LibraryConfig

        config = LibraryConfig(name="Test", action_mode="delete", radarr="test", preview_next=10)
        assert config.preview_next == 10

    def test_preview_next_accepts_zero(self):
        """preview_next accepts 0 to disable preview."""
        from app.schema import LibraryConfig

        config = LibraryConfig(name="Test", action_mode="delete", radarr="test", preview_next=0)
        assert config.preview_next == 0

    def test_preview_next_rejects_negative(self):
        """preview_next rejects negative values."""
        from app.schema import LibraryConfig
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            LibraryConfig(name="Test", action_mode="delete", radarr="test", preview_next=-1)


# Test cases for env_constructor
def test_env_constructor_with_existing_variable():
    """Test that env_constructor returns the value when the environment variable exists."""
    test_env_var = "TEST_VAR_EXISTS"
    test_env_value = "test_value_123"
    os.environ[test_env_var] = test_env_value
    
    yaml_content = f"""
test_key: !env {test_env_var}
"""
    
    try:
        config = load_yaml(StringIO(yaml_content))
        
        assert config.settings['test_key'] == test_env_value
    finally:
        del os.environ[test_env_var]


def test_env_constructor_with_missing_variable():
    """Test that env_constructor raises ValueError when the environment variable doesn't exist."""
    test_env_var = "TEST_VAR_MISSING"

    if test_env_var in os.environ:
        del os.environ[test_env_var]

    yaml_content = f"""
test_key: !env {test_env_var}
"""

    with pytest.raises(ValueError):
        load_yaml(StringIO(yaml_content))


class TestTransientRetryBehavior:
    """Validation should retry transient connection errors so deleterr
    self-heals when dependencies come up after it during stack boot, but must
    fail fast on permanent errors and never restart-loop after exhausted retries.
    """

    def _build_config(self):
        return Config({
            "tautulli": {"url": "http://tautulli:8181", "api_key": "key"},
            "libraries": [
                {"name": "Movies", "action_mode": "delete", "radarr": "test"}
            ],
            "radarr": [
                {"name": "test", "url": "http://radarr:7878", "api_key": "key"}
            ],
        })

    def test_transient_failures_retry_then_succeed(self):
        config = self._build_config()
        config.VALIDATION_BASE_DELAY_SECONDS = 0
        config.VALIDATION_MAX_DELAY_SECONDS = 0

        # First two attempts fail transiently, third succeeds
        attempts = {"n": 0}

        def fake_validate_config():
            attempts["n"] += 1
            if attempts["n"] < 3:
                config._last_failure_transient = True
                return False
            return True

        with patch.object(Config, "validate_config", side_effect=fake_validate_config), \
             patch("app.config.time.sleep") as mock_sleep:
            config.validate()

        assert attempts["n"] == 3
        # Slept between attempts 1->2 and 2->3
        assert mock_sleep.call_count == 2

    def test_permanent_failure_does_not_retry(self):
        config = self._build_config()

        attempts = {"n": 0}

        def fake_validate_config():
            attempts["n"] += 1
            config._last_failure_transient = False
            return False

        with patch.object(Config, "validate_config", side_effect=fake_validate_config), \
             patch("app.config.time.sleep") as mock_sleep:
            with pytest.raises(SystemExit):
                config.validate()

        assert attempts["n"] == 1
        mock_sleep.assert_not_called()

    def test_exhausted_transient_retries_exit_nonzero(self):
        config = self._build_config()
        config.VALIDATION_BASE_DELAY_SECONDS = 0
        config.VALIDATION_MAX_DELAY_SECONDS = 0
        config.VALIDATION_MAX_WAIT_SECONDS = 0

        def fake_validate_config():
            config._last_failure_transient = True
            return False

        with patch.object(Config, "validate_config", side_effect=fake_validate_config), \
             patch("app.config.time.sleep"), \
             patch("app.config.hang_on_error") as hang:
            with pytest.raises(SystemExit) as exc:
                config.validate()
        assert exc.value.code == 1
        hang.assert_not_called()

    def test_tautulli_connection_refused_marks_transient(self):
        config = self._build_config()

        def raise_connection_refused():
            raise Exception(
                "HTTPConnectionPool(host='tautulli', port=8181): Max retries exceeded "
                "with url: /api/v2 (Caused by NewConnectionError('Connection refused'))"
            )

        mock_tautulli = MagicMock()
        mock_tautulli.test_connection.side_effect = raise_connection_refused

        with patch("app.config.Tautulli", return_value=mock_tautulli):
            assert config._validate_tautulli_watch_provider() is False

        assert config._last_failure_transient is True

    def test_tautulli_auth_failure_does_not_mark_transient(self):
        config = self._build_config()

        def raise_unauthorized():
            raise Exception("HTTP 401 Unauthorized: invalid API key")

        mock_tautulli = MagicMock()
        mock_tautulli.test_connection.side_effect = raise_unauthorized

        with patch("app.config.Tautulli", return_value=mock_tautulli):
            assert config._validate_tautulli_watch_provider() is False

        assert config._last_failure_transient is False

    def test_radarr_connection_refused_marks_transient(self):
        from app.config import test_radarr_connection
        import requests as req

        config = self._build_config()
        connection = {
            "name": "Radarr",
            "url": "http://radarr:7878",
            "api_key": "key",
        }

        with patch("app.config.requests.get", side_effect=req.exceptions.ConnectionError("refused")):
            assert test_radarr_connection(connection, config=config) is False

        assert config._last_failure_transient is True

    def test_radarr_401_does_not_mark_transient(self):
        from app.config import test_radarr_connection
        import requests as req

        config = self._build_config()
        connection = {
            "name": "Radarr",
            "url": "http://radarr:7878",
            "api_key": "key",
        }

        response = MagicMock()
        response.status_code = 401
        response.raise_for_status.side_effect = req.exceptions.HTTPError(response=response)

        with patch("app.config.requests.get", return_value=response):
            assert test_radarr_connection(connection, config=config) is False

        assert config._last_failure_transient is False

    def test_sonarr_connection_refused_marks_transient(self):
        import requests as req

        config = self._build_config()
        connection = {
            "name": "Sonarr",
            "url": "http://sonarr:8989",
            "api_key": "key",
        }

        with patch("app.config.requests.get", side_effect=req.exceptions.ConnectionError("refused")):
            assert config.test_api_connection(connection) is False

        assert config._last_failure_transient is True


class TestTraktListValidation:
    """Trakt list exclusions need top-level Trakt credentials to be fetched."""

    radarr_config = [{"name": "test", "url": "http://localhost:7878", "api_key": "API_KEY"}]

    def _settings(self, **overrides):
        library = {
            "name": "Movies",
            "action_mode": "delete",
            "radarr": "test",
            "exclude": {"trakt": {"lists": ["https://trakt.tv/movies/trending"]}},
        }
        return {"libraries": [library], "radarr": self.radarr_config, **overrides}

    def test_trakt_lists_without_trakt_config_warn(self, caplog):
        validator = Config(self._settings())
        with patch("app.config.hang_on_error", side_effect=SystemExit(1)), caplog.at_level(logging.WARNING):
            assert validator.validate_libraries()
        warning = " ".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
        assert "'Movies'" in warning
        assert "trakt section with client_id and client_secret" in warning
        assert "Lists that need the Trakt API will fail to fetch" in warning
        assert "do not stop deletion" in warning

    def test_trakt_lists_with_trakt_config_pass(self):
        validator = Config(self._settings(trakt={"client_id": "ID", "client_secret": "SECRET"}))
        assert validator.validate_libraries()

    @pytest.mark.parametrize("exclude", [{}, {"trakt": {"lists": []}}, {"trakt": None}])
    def test_no_trakt_lists_without_trakt_config_pass(self, exclude):
        settings = self._settings()
        settings["libraries"][0]["exclude"] = exclude
        assert Config(settings).validate_libraries()


class TestLeavingSoonStateKeyValidation:
    """Colliding Leaving Soon state keys must fail config validation."""

    def test_same_instance_rules_require_unique_ids(self):
        settings = {
            "libraries": [
                {
                    "name": "Movies",
                    "action_mode": "delete",
                    "radarr": "Radarr",
                    "leaving_soon": {"duration": "7d"},
                },
                {
                    "name": "Movies",
                    "action_mode": "delete",
                    "radarr": "Radarr",
                    "leaving_soon": {"duration": "3d"},
                },
            ],
            "radarr": [
                {"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}
            ],
        }
        validator = Config(settings)
        with pytest.raises(SystemExit):
            validator.validate_leaving_soon_state_keys()

    def test_unique_ids_on_same_instance_pass(self):
        settings = {
            "libraries": [
                {
                    "id": "movies-7d",
                    "name": "Movies",
                    "action_mode": "delete",
                    "radarr": "Radarr",
                    "leaving_soon": {"duration": "7d"},
                },
                {
                    "id": "movies-3d",
                    "name": "Movies",
                    "action_mode": "delete",
                    "radarr": "Radarr",
                    "leaving_soon": {"duration": "3d"},
                },
            ],
            "radarr": [
                {"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}
            ],
        }
        assert Config(settings).validate_leaving_soon_state_keys()

    def test_id_colliding_with_library_name_fails(self):
        settings = {
            "libraries": [
                {
                    "name": "TV",
                    "action_mode": "delete",
                    "radarr": "Radarr",
                    "leaving_soon": {"duration": "7d"},
                },
                {
                    "id": "TV",
                    "name": "Movies",
                    "action_mode": "delete",
                    "radarr": "Radarr",
                    "leaving_soon": {"duration": "7d"},
                },
            ],
            "radarr": [
                {"name": "Radarr", "url": "http://localhost:7878", "api_key": "KEY"}
            ],
        }
        with pytest.raises(SystemExit):
            Config(settings).validate_leaving_soon_state_keys()


class TestLeavingSoonDaysLeftValidation:
    def test_reserved_countdown_base_label_is_rejected_when_days_left_on(self):
        library = {
            "name": "Movies",
            "leaving_soon": {
                "labels": {"name": "leaving-7d", "days_left": True},
            },
        }
        with pytest.raises(SystemExit):
            Config({"libraries": [library]}).validate_leaving_soon(library)

    def test_reserved_countdown_base_label_allowed_when_days_left_off(self):
        library = {
            "name": "Movies",
            "leaving_soon": {
                "labels": {"name": "leaving-7d", "days_left": False},
            },
        }
        assert Config({"libraries": [library]}).validate_leaving_soon(library)

    def test_include_plex_labels_rejects_countdown_labels_when_days_left_on(self):
        library = {
            "name": "Movies",
            "include": {"plex_labels": ["leaving-0d"]},
            "leaving_soon": {
                "labels": {"name": "leaving-soon", "days_left": True},
            },
        }
        with pytest.raises(SystemExit):
            Config({"libraries": [library]}).validate_inclusions(library)

    def test_include_plex_labels_allows_countdown_shaped_label_when_days_left_off(self):
        library = {
            "name": "Movies",
            "include": {"plex_labels": ["leaving-0d"]},
            "leaving_soon": {
                "labels": {"name": "leaving-soon", "days_left": False},
            },
        }
        assert Config({"libraries": [library]}).validate_inclusions(library)

    def test_include_plex_labels_rejects_sibling_countdown_labels(self):
        tagging = {
            "id": "movies-soon",
            "name": "Movies",
            "leaving_soon": {
                "labels": {"name": "leaving-soon", "days_left": True},
            },
        }
        including = {
            "id": "movies-force",
            "name": "Movies",
            "include": {"plex_labels": ["Leaving-3d"]},
        }
        with pytest.raises(SystemExit):
            Config({"libraries": [tagging, including]}).validate_inclusions(including)
