"""deleterr --validate (#431). Plex, Tautulli, Radarr and Sonarr are all faked."""

import glob
import json
import sys
import typing
from unittest.mock import MagicMock, patch

import pytest
import yaml
from pydantic import BaseModel

from app import deleterr, validate
from app.media_cleaner import MediaCleaner, WatchDataError
from app.modules.notifications.manager import NotificationManager
from app.modules.notifications.models import DeletedItem, RunResult
from app.modules.notifications.providers.email import EmailProvider
from app.schema import DeleterrConfig

PLEX_TOKEN = "plex-token-fiction"
RADARR_KEY = "radarr-key-fiction"


def valid_settings():
    return {
        "plex": {"url": "http://plex.invalid:32400", "token": PLEX_TOKEN},
        "tautulli": {"url": "http://tautulli.invalid:8181", "api_key": "tautulli-key-fiction"},
        "radarr": [{"name": "Radarr Test", "url": "http://radarr.invalid:7878", "api_key": RADARR_KEY}],
        "sonarr": [{"name": "Sonarr Test", "url": "http://sonarr.invalid:8989", "api_key": "sonarr-key-fiction"}],
        "libraries": [
            {
                "name": "Films",
                "radarr": "Radarr Test",
                "action_mode": "delete",
                "last_watched_threshold": 365,
                "added_at_threshold": 90,
            },
            {"name": "Series", "sonarr": "Sonarr Test", "action_mode": "delete", "last_watched_threshold": 200},
        ],
    }


def write_config(tmp_path, settings):
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    return str(path)


class FakeService:
    """Stands in for one service. Only read-only calls are allowed, anything else fails the test."""

    READ_ONLY = {"get_health", "test_connection"}

    def __init__(self, kind, calls, error=None):
        self.kind, self.calls, self.error = kind, calls, error

    def __call__(self, *args, **kwargs):
        self.calls.append((self.kind, "connect"))
        if self.error and self.kind == "plex":
            raise self.error
        return self

    @property
    def instance(self):
        return self

    def __getattr__(self, name):
        if name not in self.READ_ONLY:
            raise AssertionError(f"{self.kind}.{name} is not a read only call")

        def call():
            self.calls.append((self.kind, name))
            if self.error:
                raise self.error

        return call


@pytest.fixture
def services(monkeypatch):
    calls = []

    def install(**errors):
        for attr, kind in (("PlexMediaServer", "plex"), ("Tautulli", "tautulli"), ("DRadarr", "radarr"), ("DSonarr", "sonarr")):
            monkeypatch.setattr(validate, attr, FakeService(kind, calls, errors.get(kind)))

    install()
    install.calls = calls
    return install


def paths(result):
    return {e["path"] for e in result["errors"]}


def test_valid_config_passes_and_checks_every_service(tmp_path, services):
    result = validate.validate(write_config(tmp_path, valid_settings()))

    assert result["ok"] is True
    assert result["errors"] == []
    assert result["checked"] == ["plex", "tautulli", "radarr[0]", "sonarr[0]"]


def test_schema_errors_are_reported_by_field_path(tmp_path, services):
    settings = valid_settings()
    del settings["plex"]["url"]
    settings["libraries"][1]["last_watched_threshold"] = "a year"

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is False
    assert {"plex.url", "libraries[1].last_watched_threshold"} <= paths(result)
    assert {e["stage"] for e in result["errors"]} == {"schema"}


def test_services_are_not_contacted_when_the_config_is_invalid(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][0]["last_watched_threshold"] = "a year"

    validate.validate(write_config(tmp_path, settings))

    assert services.calls == []


def test_unknown_key_is_reported_with_a_suggestion(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][0]["last_watched_treshold"] = 100

    result = validate.validate(write_config(tmp_path, settings))

    [error] = result["errors"]
    assert error["path"] == "libraries[0].last_watched_treshold"
    assert "last_watched_threshold" in error["message"]


def test_startup_rules_are_reported_with_the_library_path(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][1]["sonarr"] = "Sonarr Missing"
    settings["libraries"][0]["leaving_soon"] = {"duration": "soon"}

    result = validate.validate(write_config(tmp_path, settings))

    assert paths(result) == {"libraries[0]", "libraries[1]"}
    assert any("Sonarr Missing" in e["message"] for e in result["errors"])


@pytest.mark.parametrize(
    "failing, path",
    [("plex", "plex"), ("tautulli", "tautulli"), ("radarr", "radarr[0]"), ("sonarr", "sonarr[0]")],
)
def test_unreachable_service_is_reported_by_path(tmp_path, services, failing, path):
    services(**{failing: ConnectionError("connection refused")})

    result = validate.validate(write_config(tmp_path, valid_settings()))

    assert result["ok"] is False
    [error] = result["errors"]
    assert (error["stage"], error["path"]) == ("connection", path)
    assert "connection refused" in error["message"]


def test_connection_errors_never_contain_secrets(tmp_path, services):
    services(plex=ConnectionError(f"GET http://plex.invalid:32400/?X-Plex-Token={PLEX_TOKEN} failed, key {RADARR_KEY}"))

    result = validate.validate(write_config(tmp_path, valid_settings()))

    assert PLEX_TOKEN not in json.dumps(result)
    assert RADARR_KEY not in json.dumps(result)


def test_file_problems_are_errors_not_hangs(tmp_path, monkeypatch):
    monkeypatch.delenv("DELETERR_TEST_MISSING", raising=False)
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("plex: [unclosed", encoding="utf-8")
    missing_env = tmp_path / "env.yaml"
    missing_env.write_text("plex:\n  token: !env DELETERR_TEST_MISSING\n", encoding="utf-8")
    not_a_mapping = tmp_path / "list.yaml"
    not_a_mapping.write_text("- one\n", encoding="utf-8")

    for path in (str(tmp_path / "nope.yaml"), str(bad_yaml), str(missing_env), str(not_a_mapping)):
        result = validate.validate(path)
        assert result["ok"] is False
        assert result["errors"][0]["stage"] == "file"


def test_json_output_is_one_document_and_exit_code_follows_result(tmp_path, services, capsys):
    good = write_config(tmp_path, valid_settings())

    assert validate.run_validate(good, as_json=True) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    services(radarr=ConnectionError("down"))
    assert validate.run_validate(good, as_json=True) == 1
    assert json.loads(capsys.readouterr().out)["errors"][0]["path"] == "radarr[0]"


def test_text_output_lists_path_and_message(tmp_path, services, capsys):
    services(sonarr=ConnectionError("down"))

    assert validate.run_validate(write_config(tmp_path, valid_settings())) == 1

    out = capsys.readouterr().out
    assert "ERROR [connection] sonarr[0]: ConnectionError: down" in out
    assert "OK plex is reachable" in out


def test_yaml_errors_do_not_echo_the_source_line(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text('plex:\n  token: "actual-plex-token" trailing\n', encoding="utf-8")

    result = validate.validate(str(path))

    assert result["errors"][0]["stage"] == "file"
    assert "line 2" in result["errors"][0]["message"]
    assert "actual-plex-token" not in json.dumps(result)


def test_unreadable_config_path_is_a_file_error(tmp_path):
    result = validate.validate(str(tmp_path))

    assert result["ok"] is False
    assert result["errors"][0]["stage"] == "file"


def test_exclusion_rules_that_need_no_network_are_checked(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][1]["exclude"] = {"sonarr": {"status": ["typo"]}}
    settings["libraries"][0]["exclude"] = {"radarr": {"tags": ["keep"]}}
    settings["libraries"][1]["exclude"]["radarr"] = {"paths": ["/x"]}

    result = validate.validate(write_config(tmp_path, settings))

    assert paths(result) == {"libraries[1]"}
    assert services.calls == []


def test_exclusion_tags_and_profiles_are_not_looked_up_by_validate(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][0]["exclude"] = {"radarr": {"tags": ["keep"], "quality_profiles": ["HD"]}}

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is True
    assert ("radarr", "get_tags") not in services.calls


def test_legacy_overseerr_keys_are_accepted(tmp_path, services):
    settings = valid_settings()
    settings["overseerr"] = {"url": "http://seerr.invalid:5055", "api_key": "seerr-key-fiction"}
    settings["libraries"][0]["exclude"] = {"overseerr": {"request_status": ["pending"]}}

    result = validate.validate(write_config(tmp_path, settings))

    assert not [e for e in result["errors"] if e["stage"] == "schema"], result["errors"]


@pytest.mark.parametrize("libraries", [None, ["Movies"], "Movies", [None]])
def test_malformed_libraries_is_a_json_error_not_a_traceback(tmp_path, services, capsys, libraries):
    settings = valid_settings()
    settings["libraries"] = libraries

    assert validate.run_validate(write_config(tmp_path, settings), as_json=True) == 1

    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False
    assert {e["stage"] for e in result["errors"]} == {"schema"}
    assert services.calls == []


def test_a_secret_reused_in_another_field_is_never_echoed(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][0]["leaving_soon"] = {"duration": PLEX_TOKEN}

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is False
    assert PLEX_TOKEN not in json.dumps(result)


def test_a_secret_used_as_a_top_level_key_is_redacted_in_the_path(tmp_path, services, capsys):
    settings = valid_settings()
    settings[PLEX_TOKEN] = 1
    path = write_config(tmp_path, settings)

    result = validate.validate(path)

    assert result["ok"] is False
    assert PLEX_TOKEN not in json.dumps(result)
    assert validate.run_validate(path) == 1
    assert PLEX_TOKEN not in capsys.readouterr().out


def test_a_secret_the_duration_parser_lowercases_is_still_redacted(tmp_path, services):
    # The parser echoes the value lowercased, so an exact match on the secret misses it.
    secret = "Mixed-Case-Token-FICTION"
    settings = valid_settings()
    settings["plex"]["token"] = secret
    settings["libraries"][0]["leaving_soon"] = {"duration": secret}

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is False
    assert any("Invalid duration" in e["message"] for e in result["errors"])
    assert secret.lower() not in json.dumps(result).lower()


def test_preview_next_zero_is_accepted_with_leaving_soon_like_startup_does(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][0].update({"preview_next": 0, "leaving_soon": {"collection": {"name": "Leaving Soon"}}})

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is True, result["errors"]


def warnings_for(result):
    return {w["path"]: w["message"] for w in result["warnings"]}


def test_a_string_bool_is_a_warning_that_says_how_startup_reads_it(tmp_path, services, capsys):
    # Startup does not convert "false": any non-empty string is truthy there.
    settings = valid_settings()
    settings["libraries"][0]["allow_empty_watch_history"] = "false"
    path = write_config(tmp_path, settings)

    result = validate.validate(path)

    assert result["ok"] is True and result["errors"] == []
    message = warnings_for(result)["libraries[0].allow_empty_watch_history"]
    assert "'false'" in message and "read as true" in message
    assert validate.run_validate(path) == 0
    assert "WARNING [schema] libraries[0].allow_empty_watch_history" in capsys.readouterr().out
    assert validate.run_validate(path, as_json=True) == 0
    assert json.loads(capsys.readouterr().out)["warnings"]


def test_a_falsy_value_that_is_not_a_bool_is_read_as_false(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][0]["allow_empty_watch_history"] = 0

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is True
    assert "0 is not a boolean" in warnings_for(result)["libraries[0].allow_empty_watch_history"]
    assert "read as false" in warnings_for(result)["libraries[0].allow_empty_watch_history"]


def test_a_secret_inside_a_warning_is_redacted(tmp_path, services, capsys, monkeypatch):
    # No field that startup runs fine with takes a string that is also a secret, so feed the warning in.
    leaky = validate.Issue("schema", f"libraries[0].{PLEX_TOKEN}", f"'{PLEX_TOKEN}' is not a boolean. Echoed {PLEX_TOKEN.lower()}")
    monkeypatch.setattr(validate, "schema_warnings", lambda settings: [leaky])
    path = write_config(tmp_path, valid_settings())

    result = validate.validate(path)

    assert result["ok"] is True and len(result["warnings"]) == 1
    assert PLEX_TOKEN.lower() not in json.dumps(result).lower()
    assert validate.run_validate(path) == 0
    assert PLEX_TOKEN.lower() not in capsys.readouterr().out.lower()


@pytest.mark.parametrize(
    "where, key",
    [
        ("library", "last_watched_threshold"),
        ("library", "added_at_threshold"),
        ("library", "max_actions_per_run"),
        ("library", "preview_next"),
        ("global", "action_delay"),
    ],
)
def test_a_number_written_as_text_is_an_error_because_the_run_would_crash(tmp_path, services, where, key):
    settings = valid_settings()
    target = settings["libraries"][0] if where == "library" else settings
    target[key] = "5"

    result = validate.validate(write_config(tmp_path, settings))

    path = f"libraries[0].{key}" if where == "library" else key
    assert result["ok"] is False and result["warnings"] == []
    [error] = [e for e in result["errors"] if e["path"] == path]
    assert "would crash" in error["message"] and "'5'" in error["message"]


def test_ssl_verify_written_as_text_is_an_error_because_every_https_call_fails(tmp_path, services):
    settings = valid_settings()
    settings["ssl_verify"] = "false"

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is False
    [error] = result["errors"]
    assert error["path"] == "ssl_verify"
    assert "CA bundle" in error["message"] and "false" in error["message"]


def test_a_falsy_ssl_verify_that_is_not_a_bool_is_an_error_too(tmp_path, services):
    # ssl_verify is not on the allowlist, so any value that is not a bool is an error.
    settings = valid_settings()
    settings["ssl_verify"] = 0

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is False and paths(result) == {"ssl_verify"}


def set_at(settings, path, value):
    """Set a dotted path. 'libraries.0.exclude.radarr.monitored' addresses a list item by position."""
    *parents, last = path.split(".")
    target = settings
    for part in parents:
        target = target[int(part)] if part.isdigit() else target.setdefault(part, {})
    target[last] = value


# What QA reproduced on 14d2b498, plus a float where a count is used as a slice bound.
REPRODUCTIONS = [
    ("libraries.0.exclude.radarr.monitored", "false", "nothing is protected"),
    ("libraries.0.exclude.radarr.monitored", "true", "nothing is protected"),
    ("libraries.1.exclude.sonarr.monitored", "false", "nothing is protected"),
    ("libraries.1.exclude.sonarr.monitored", "true", "nothing is protected"),
    ("libraries.0.leaving_soon.batch_size", "5", "would crash"),
    ("libraries.0.leaving_soon.batch_size", 5.0, "would crash"),
    ("libraries.0.preview_next", 5.0, "would crash"),
    ("libraries.0.max_actions_per_run", 5.0, "would crash"),
    ("libraries.0.exclude.release_years", "5", "would crash"),
    ("libraries.0.exclude.mdblist.max_items_per_list", "5", "skipped on every run"),
    ("notifications.webhook.timeout", "30", "never sent"),
]


@pytest.mark.parametrize("path, value, effect", REPRODUCTIONS)
def test_a_wrong_type_that_breaks_its_consumer_is_an_error_that_exits_1(tmp_path, services, capsys, path, value, effect):
    settings = valid_settings()
    settings["notifications"] = {"webhook": {"url": "http://hook.invalid"}}
    set_at(settings, "libraries.0.leaving_soon", {"collection": {"name": "Leaving Soon"}}) if "leaving_soon" in path else None
    set_at(settings, path, value)
    config = write_config(tmp_path, settings)

    result = validate.validate(config)

    assert result["ok"] is False and result["warnings"] == []
    [error] = [e for e in result["errors"] if e["path"] == path.replace(".0.", "[0].").replace(".1.", "[1].")]
    assert effect in error["message"] and "read as" not in error["message"]
    assert validate.run_validate(config) == 1
    assert services.calls == []


# Fields on the allowlist, each with the real consumer. A truthy value must act as true, a falsy one as false.
def _guard_allows(value):
    library = {"name": "Films", "allow_empty_watch_history": value}
    cleaner = MagicMock()
    try:
        MediaCleaner.guard_empty_watch_activity(cleaner, library, {}, 10)
    except WatchDataError:
        return False
    return True


def _notifies_on_dry_run(value):
    config = MagicMock(settings={"notifications": {"enabled": True, "notify_on_dry_run": value, "webhook": {"url": "https://example.com"}}})
    result = RunResult(is_dry_run=True)
    result.add_deleted(DeletedItem("Movie", 2020, "movie", 1, "Movies", "Radarr"))
    return NotificationManager(config).should_notify(result)


def _notifies_on_preview_only(value):
    config = MagicMock(settings={"notifications": {"enabled": True, "include_preview": value, "webhook": {"url": "https://example.com"}}})
    result = RunResult(is_dry_run=False)
    result.add_preview(DeletedItem("Movie", 2020, "movie", 1, "Movies", "Radarr"))
    return NotificationManager(config).should_notify(result)


def _smtp_calls(value, key):
    base = {"smtp_server": "smtp.example.com", "smtp_port": 587, "from_address": "a@example.com", "to_addresses": ["b@example.com"]}
    base.update({"use_tls": False, "use_ssl": False}, **{key: value})
    with patch("app.modules.notifications.providers.email.smtplib.SMTP") as plain,             patch("app.modules.notifications.providers.email.smtplib.SMTP_SSL") as secure:
        EmailProvider(base)._create_smtp_connection()
    return plain.return_value.starttls.called, secure.called


CONSUMERS = {
    "libraries.allow_empty_watch_history": _guard_allows,
    "notifications.notify_on_dry_run": _notifies_on_dry_run,
    "notifications.include_preview": _notifies_on_preview_only,
    "notifications.email.use_tls": lambda v: _smtp_calls(v, "use_tls")[0],
    "notifications.email.use_ssl": lambda v: _smtp_calls(v, "use_ssl")[1],
}
SMTP = {"smtp_server": "smtp.example.com", "from_address": "a@example.com", "to_addresses": ["b@example.com"]}


def test_the_allowlist_is_exactly_the_fields_with_a_consumer_proof():
    assert validate.WARN_ONLY == set(CONSUMERS)


@pytest.mark.parametrize("field", sorted(CONSUMERS))
@pytest.mark.parametrize("value, truthy", [("false", True), ("no", True), (1, True), (0, False)])
def test_an_allowlisted_field_is_read_by_its_consumer_exactly_as_the_warning_says(tmp_path, services, field, value, truthy):
    # The consumer only tests the value for truthiness, so "false" acts as true and 0 as false.
    assert bool(CONSUMERS[field](value)) is truthy

    settings = valid_settings()
    if field.startswith("notifications.email"):
        settings["notifications"] = {"email": dict(SMTP)}
    set_at(settings, field.replace("libraries.", "libraries.0."), value)
    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is True and result["errors"] == []
    message = warnings_for(result)[field.replace("libraries.", "libraries[0].")]
    assert f"read as {str(truthy).lower()}" in message


def _leaf_fields(model=DeleterrConfig, path=(), seen=None):
    """Every bool and int setting in the schema, as dotted paths."""
    seen = set() if seen is None else seen
    for name, info in model.model_fields.items():
        for kind in typing.get_args(info.annotation) or (info.annotation,):
            for inner in typing.get_args(kind) or (kind,):
                if isinstance(inner, type) and issubclass(inner, BaseModel) and inner not in seen:
                    seen.add(inner)
                    yield from _leaf_fields(inner, path + (name,), seen)
                elif inner in (bool, int):
                    yield ".".join(path + (name,)), inner


LEAVES = dict(_leaf_fields())


def test_every_bool_and_number_setting_in_the_schema_was_decided():
    assert set(CONSUMERS) <= set(LEAVES) and len(LEAVES) >= 38


@pytest.mark.parametrize("field", sorted(set(LEAVES) - set(CONSUMERS)))
def test_every_field_off_the_allowlist_is_an_error_when_it_has_the_wrong_type(field):
    right, wrong = (True, "true") if LEAVES[field] is bool else (5, "5")
    settings = valid_settings()
    settings["libraries"][0]["leaving_soon"] = {"collection": {"name": "Leaving Soon"}}
    path = field.replace("libraries.", "libraries.0.", 1)

    set_at(settings, path, right)
    assert validate.check_schema(settings) == [], field
    set_at(settings, path, wrong)

    assert validate.check_schema(settings), field
    assert validate.schema_warnings(settings) == [], field


def test_a_lax_error_is_never_dropped_because_of_a_strict_only_finding(tmp_path, services):
    # A library with neither radarr nor sonarr fails the lax schema. b831d201 rejected this config too.
    settings = valid_settings()
    del settings["libraries"][0]["radarr"]
    settings["libraries"][0]["last_watched_threshold"] = "30"
    settings["libraries"][0]["allow_empty_watch_history"] = "false"
    path = write_config(tmp_path, settings)

    result = validate.validate(path)

    assert result["ok"] is False
    assert any("radarr" in e["message"] and "sonarr" in e["message"] for e in result["errors"])
    assert validate.run_validate(path) == 1
    assert services.calls == []


def test_check_schema_keeps_every_lax_error():
    settings = valid_settings()
    del settings["libraries"][0]["radarr"]
    settings["libraries"][0]["last_watched_threshold"] = "30"

    assert any(i.path == "libraries[0]" for i in validate.check_schema(settings))


def test_a_value_startup_rejects_is_still_an_error(tmp_path, services):
    # Startup checks this one itself and refuses a string.
    settings = valid_settings()
    settings["libraries"][1]["exclude"] = {"seerr": {"min_request_age_days": "30"}}
    settings["seerr"] = {"url": "http://seerr.invalid:5055", "api_key": "seerr-key-fiction"}

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is False
    assert paths(result) == {"libraries[1].exclude.seerr.min_request_age_days"}


def test_a_value_that_cannot_be_converted_is_an_error_not_a_warning(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][0]["last_watched_threshold"] = "a year"

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is False and result["warnings"] == []
    assert paths(result) == {"libraries[0].last_watched_threshold"}


def test_a_clean_config_has_no_warnings(tmp_path, services):
    assert validate.validate(write_config(tmp_path, valid_settings()))["warnings"] == []


BUNDLED = sorted(glob.glob("tests/configs/*.y*ml") + glob.glob("tests/integration/configs/*.y*ml") + ["config/settings.yaml.example"])


@pytest.mark.parametrize("path", BUNDLED)
def test_bundled_configs_still_pass_the_strict_schema_check(path):
    settings, issues = validate.read_settings(path)

    assert issues == []
    assert validate.check_schema(settings) == []


class TestNeverDeletes:
    """--validate only reads. The fakes fail on any other call, and no run object is ever built."""

    def run_main(self, monkeypatch, tmp_path, *flags):
        monkeypatch.setattr(sys, "argv", ["deleterr", "--config", write_config(tmp_path, valid_settings()), *flags])
        monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
        monkeypatch.setattr(deleterr.logger, "route_console_to_stderr", MagicMock())
        for name in ("Deleterr", "DeleterrScheduler", "acquire_instance_lock", "load_config"):
            monkeypatch.setattr(deleterr, name, MagicMock(side_effect=AssertionError(f"{name} must not run")), raising=False)
        monkeypatch.setattr("app.on_demand.OnDemandCleaner", MagicMock(side_effect=AssertionError("free-up must not run")))
        with pytest.raises(SystemExit) as exit_info:
            deleterr.main()
        return exit_info.value.code

    def test_validate_makes_only_read_only_calls(self, monkeypatch, tmp_path, services):
        assert self.run_main(monkeypatch, tmp_path, "--validate") == 0

        names = {name for _, name in services.calls}
        assert names <= {"connect", "get_health", "test_connection"}
        assert not any(word in name for _, name in services.calls for word in ("del", "upd", "add", "set"))

    def test_validate_with_dry_run_off_and_free_up_still_only_validates(self, monkeypatch, tmp_path, services):
        assert self.run_main(monkeypatch, tmp_path, "--validate", "--free-up", "1TB", "--run-once") == 0

    def test_validate_json_routes_logs_to_stderr(self, monkeypatch, tmp_path, services):
        self.run_main(monkeypatch, tmp_path, "--validate", "--json")

        deleterr.logger.route_console_to_stderr.assert_called_once()

    def test_validate_without_json_keeps_console_logging(self, monkeypatch, tmp_path, services):
        self.run_main(monkeypatch, tmp_path, "--validate")

        deleterr.logger.route_console_to_stderr.assert_not_called()

    def test_validate_does_not_write_a_log_file(self, monkeypatch, tmp_path, services):
        self.run_main(monkeypatch, tmp_path, "--validate")

        assert not deleterr.logger.init_logger.call_args.kwargs["log_dir"]
