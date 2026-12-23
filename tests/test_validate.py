"""deleterr --validate (#431). Plex, Tautulli, Radarr and Sonarr are all faked."""

import copy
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

    READ_ONLY = {"test_connection", "get_root_folder"}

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

    @property
    def system(self):
        return _FakeSystem(self)

    def __getattr__(self, name):
        if name not in self.READ_ONLY:
            raise AssertionError(f"{self.kind}.{name} is not a read only call")

        def call():
            self.calls.append((self.kind, name))
            if self.error:
                raise self.error

        return call


class _FakeSystem:
    """pyarr 6 health checks live on the nested system client."""

    def __init__(self, service):
        self.service = service

    def get_health(self):
        self.service.calls.append((self.service.kind, "get_health"))
        if self.service.error:
            raise self.service.error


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


def test_startup_rules_are_reported_with_the_path_of_the_field(tmp_path, services):
    settings = valid_settings()
    settings["libraries"][1]["sonarr"] = "Sonarr Missing"
    settings["libraries"][0]["leaving_soon"] = {"duration": "soon"}

    result = validate.validate(write_config(tmp_path, settings))

    assert paths(result) == {"libraries[0].leaving_soon.duration", "libraries[1].sonarr"}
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

    assert paths(result) == {"libraries[1].exclude.sonarr.status", "libraries[1].exclude.radarr"}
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


def set_at(settings, path, value):
    """Set a dotted path. 'libraries.0.exclude.radarr.monitored' addresses a list item by position."""
    *parents, last = path.split(".")
    target = settings
    for part in parents:
        target = target[int(part)] if part.isdigit() else target.setdefault(part, {})
    target[last] = value


LEAVING_SOON = {"collection": {"name": "Leaving Soon"}}
EVERY_PATH = {
    "last_watched_threshold": ["libraries.0.last_watched_threshold"],
    "added_at_threshold": ["libraries.0.added_at_threshold"],
    "max_actions_per_run": ["libraries.0.max_actions_per_run"],
    "preview_next": ["libraries.0.preview_next"],
    "batch_size": ["libraries.0.leaving_soon.batch_size"],
    "release_years": ["libraries.0.exclude.release_years"],
    "mdblist.max_items_per_list": ["libraries.0.exclude.mdblist.max_items_per_list"],
    "webhook.timeout": ["notifications.webhook.timeout", "notifications.leaving_soon.webhook.timeout"],
    "radarr.monitored": ["libraries.0.exclude.radarr.monitored"],
    "sonarr.monitored": ["libraries.1.exclude.sonarr.monitored"],
    "ssl_verify": ["ssl_verify"],
    "action_delay": ["action_delay"],
    "email.smtp_port": ["notifications.email.smtp_port", "notifications.leaving_soon.email.smtp_port"],
}


def config_with(path, value, library=None):
    settings = valid_settings()
    settings["notifications"] = {"webhook": {"url": "http://hook.invalid"}, "leaving_soon": {"webhook": {"url": "http://hook.invalid"}}}
    if library:
        settings["libraries"][0].update(copy.deepcopy(library))
    set_at(settings, path, value)
    return settings


# One case per KNOWN_BREAKS entry: the value, and the library settings under which the consumer breaks.
BREAK_CASES = [
    ("last_watched_threshold", "text", "30", {}),
    ("added_at_threshold", "text", "30", {}),
    ("max_actions_per_run", "text", "5", {}),
    ("max_actions_per_run", "float", 5.0, {"leaving_soon": LEAVING_SOON}),
    ("preview_next", "text", "5", {}),
    ("preview_next", "float", 5.0, {"leaving_soon": LEAVING_SOON}),
    ("batch_size", "text", "5", {"leaving_soon": LEAVING_SOON}),
    ("batch_size", "float", 5.0, {"leaving_soon": LEAVING_SOON}),
    ("release_years", "text", "5", {}),
    ("mdblist.max_items_per_list", "text", "5", {}),
    ("mdblist.max_items_per_list", "float", 5.0, {}),
    ("webhook.timeout", "text", "30", {}),
    ("radarr.monitored", "text", "false", {}),
    ("radarr.monitored", "text", "true", {}),
    ("sonarr.monitored", "text", "false", {}),
    ("sonarr.monitored", "text", "true", {}),
    ("ssl_verify", "text", "false", {}),
    ("action_delay", "text", "5", {}),
    ("email.smtp_port", "text", "587 ", {}),
]
BREAK_PARAMS = [(f, k, v, lib, path) for f, k, v, lib in BREAK_CASES for path in EVERY_PATH[f]]


def test_the_break_cases_cover_every_known_break():
    assert {(b.field, b.kind) for b in validate.KNOWN_BREAKS} == {(f, k) for f, k, *_ in BREAK_CASES}


@pytest.mark.parametrize("field, kind, value, library, path", BREAK_PARAMS)
def test_a_known_break_is_an_error_that_exits_1_and_says_what_goes_wrong(tmp_path, services, capsys, field, kind, value, library, path):
    settings = config_with(path, value, library)
    if ".email." in path:
        section = settings["notifications"]["leaving_soon"] if "leaving_soon" in path else settings["notifications"]
        for key, setting in SMTP.items():
            section["email"].setdefault(key, setting)
    config = write_config(tmp_path, settings)
    shown = path.replace(".0.", "[0].").replace(".1.", "[1].")

    result = validate.validate(config)

    assert result["ok"] is False and result["warnings"] == []
    [error] = [e for e in result["errors"] if e["path"] == shown]
    effect = next(b.effect for b in validate.KNOWN_BREAKS if (b.field, b.kind) == (field, kind))
    assert effect in error["message"] and repr(value) in error["message"]
    assert "to be safe" not in error["message"] and "read as" not in error["message"]
    assert validate.run_validate(config) == 1
    assert services.calls == []


# What QA reported as false errors, and the same values for neighbouring fields. All of them run fine.
FINE = [
    ("libraries.0.last_watched_threshold", 30.0, {}),
    ("libraries.0.added_at_threshold", 30.0, {}),
    ("libraries.0.last_watched_threshold", True, {}),
    ("libraries.0.exclude.release_years", 5.0, {}),
    ("action_delay", 5.0, {}),
    ("notifications.webhook.timeout", 30.0, {}),
    ("notifications.leaving_soon.webhook.timeout", 30.0, {}),
    ("libraries.0.max_actions_per_run", 5.0, {}),
    ("libraries.0.preview_next", 5.0, {}),
    ("libraries.0.max_actions_per_run", 5.0, {"leaving_soon": LEAVING_SOON, "preview_next": 2}),
    ("libraries.0.preview_next", 5.0, {"leaving_soon": {**LEAVING_SOON, "batch_size": 2}}),
    ("libraries.0.leaving_soon.batch_size", 5.0, {"leaving_soon": LEAVING_SOON, "keep_collections_together": True}),
    ("notifications.email.smtp_port", "587", {}),
    ("notifications.leaving_soon.email.smtp_port", "587", {}),
    ("libraries.0.exclude.trakt.max_items_per_list", "100", {}),
    ("scheduler.enabled", 1, {}),
    ("scheduler.enabled", 0, {}),
    ("libraries.0.keep_collections_together", 1, {}),
    ("libraries.0.keep_collections_together", 0, {}),
    ("notifications.leaving_soon.email.use_tls", 1, {}),
    ("notifications.leaving_soon.email.use_ssl", "false", {}),
    ("libraries.0.exclude.radarr.monitored", 1, {}),
    ("ssl_verify", 1, {}),
]


@pytest.mark.parametrize("path, value, library", FINE, ids=lambda x: str(x)[:40])
def test_values_that_work_do_not_make_validate_fail(tmp_path, services, path, value, library):
    settings = config_with(path, value, library)
    if path.startswith("notifications.email") or path.startswith("notifications.leaving_soon.email"):
        section = settings["notifications"]["leaving_soon"] if "leaving_soon" in path else settings["notifications"]
        section.setdefault("email", {}).update(SMTP)
    if "trakt" in path:
        settings["trakt"] = {"client_id": "id", "client_secret": "secret"}
    path_on_disk = write_config(tmp_path, settings)

    result = validate.validate(path_on_disk)

    assert result["ok"] is True, result["errors"]
    assert all("crash" not in w["message"] and "break" not in w["message"] for w in result["warnings"])
    assert validate.run_validate(path_on_disk) == 0


def test_a_wrong_type_that_is_not_proven_either_way_is_a_warning_that_never_says_it_crashes(tmp_path, services, capsys):
    settings = valid_settings()
    settings["libraries"][0]["last_watched_threshold"] = 30.0
    path = write_config(tmp_path, settings)

    result = validate.validate(path)

    message = warnings_for(result)["libraries[0].last_watched_threshold"]
    assert message == "expected a whole number, got 30.0; write it as a whole number to be safe"
    assert validate.run_validate(path) == 0
    assert "crash" not in capsys.readouterr().out


def test_a_numeric_text_smtp_port_and_trakt_limit_get_no_finding_at_all(tmp_path, services):
    settings = config_with("notifications.email.smtp_port", "587")
    settings["notifications"]["email"].update(SMTP)
    set_at(settings, "libraries.0.exclude.trakt.max_items_per_list", "100")
    settings["trakt"] = {"client_id": "id", "client_secret": "secret"}

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is True and result["warnings"] == []


@pytest.mark.parametrize("path, value", [
    ("libraries.0.exclude.seerr.min_request_age_days", "30"),
    ("notifications.min_deletions_to_notify", "3"),
])
def test_a_value_startup_itself_rejects_is_an_error_from_the_startup_rules(tmp_path, services, path, value):
    settings = config_with(path, value)
    settings["seerr"] = {"url": "http://seerr.invalid:5055", "api_key": "seerr-key-fiction"}

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is False
    assert {e["stage"] for e in result["errors"]} == {"rules"}


# Fields whose consumer only tests the value for truthiness. The warning says how startup reads the value.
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


SMTP = {"smtp_server": "smtp.example.com", "smtp_port": 587, "from_address": "a@example.com", "to_addresses": ["b@example.com"]}


def _smtp_calls(value, key, leaving_soon):
    email = {**SMTP, "use_tls": False, "use_ssl": False, key: value}
    section = {"leaving_soon": {"email": email}} if leaving_soon else {"email": email}
    manager = NotificationManager(MagicMock(settings={"notifications": {"enabled": True, **section}}))
    provider = manager.leaving_soon_providers[0] if leaving_soon else manager.providers[0]
    with patch("app.modules.notifications.providers.email.smtplib.SMTP") as plain,             patch("app.modules.notifications.providers.email.smtplib.SMTP_SSL") as secure:
        provider._create_smtp_connection()
    return plain.return_value.starttls.called, secure.called


def _runs_for_real(value):
    from tests.test_cli_dry_run_flag import LIBRARIES, run_cli

    with pytest.MonkeyPatch.context() as patches:
        deletes, _, _ = run_cli(patches, "movies", value, [])
    return deletes == 0


def _groups_collections(value):
    from tests.test_cli_dry_run_flag import LIBRARIES, build_config, build_fakes

    library = dict(LIBRARIES["movies"], keep_collections_together=value)
    cleaner, _, radarr, _ = build_fakes(build_config(library, True), "movie")
    cleaner._keep_collections_together = MagicMock(return_value=iter(()))
    list(cleaner.process_library_rules(library, cleaner.get_plex_library(), radarr.get_movies(), {}, {}, radarr_instance=radarr))
    return cleaner._keep_collections_together.called


def _starts_the_scheduler(value):
    config = MagicMock(settings={"scheduler": {"enabled": value}})
    with patch.object(deleterr, "load_config", return_value=config), \
            patch.object(deleterr, "Deleterr", return_value=MagicMock(has_fatal_errors=MagicMock(return_value=False))), \
            patch.object(deleterr, "acquire_instance_lock", return_value=True), \
            patch.object(deleterr.logger, "init_logger"), patch("app.scheduler.DeleterrScheduler") as scheduler, \
            patch.object(sys, "argv", ["deleterr"]):
        deleterr.main()
    return scheduler.called


def _runs_on_startup(value):
    from app.scheduler import DeleterrScheduler

    scheduler = MagicMock(scheduler_config={"run_on_startup": value})
    scheduler._run_deleterr.return_value = True
    DeleterrScheduler.start(scheduler)
    return scheduler._run_deleterr.called


def _notifies_at_all(value):
    config = MagicMock(settings={"notifications": {"enabled": value, "webhook": {"url": "https://example.com"}}})
    return bool(NotificationManager(config).providers)


def _lists_saved_items(value):
    from app.deleterr import Deleterr

    instance = Deleterr.__new__(Deleterr)
    instance.config = MagicMock(settings={"notifications": {"leaving_soon": {"include_saved_items": value}}})
    instance.notifications = MagicMock()
    instance._send_leaving_soon_notification({"name": "Films", "radarr": "Radarr Test"}, [], "movie", saved_items=[MagicMock()])
    return instance.notifications.send_leaving_soon.call_args.kwargs["saved_items"] is not None


def _judges_by_collection(value):
    cleaner = MagicMock(watched_collections={"Saga"})
    cleaner.get_item_collections.return_value = {"Saga"}
    cleaner._rejected.return_value = False  # later branches hand a skipped title to a report helper
    return not MediaCleaner.check_collections(cleaner, value, {"title": "Old Western"}, MagicMock())


def _updates_seerr(value):
    cleaner = MagicMock()
    library = {"exclude": {"seerr": {"update_status": value}}}
    MediaCleaner._update_seerr_status(cleaner, library, {"title": "Old Western", "tmdbId": 1}, "movie")
    return cleaner.seerr.mark_as_deleted.called


def _protects_pending_requests(value):
    from app.modules.seerr import REQUEST_STATUS_PENDING, Seerr

    seerr = MagicMock()
    seerr.get_all_requests.return_value = {1: {"status": REQUEST_STATUS_PENDING}}
    return Seerr.is_requested(seerr, 1, value)


def _respects_manual_removals(value):
    from app.deleterr import Deleterr

    instance = Deleterr.__new__(Deleterr)
    return instance._respect_manual_removals(
        {"leaving_soon": {"respect_manual_removals": value}}
    )


def _checks_requesters(value):
    from app.media_cleaner import check_excluded_seerr_requester_watch

    seerr = MagicMock()
    exclude = {"seerr": {"protect_unwatched_requesters": {"enabled": value, "user_mapping": {}}}}
    check_excluded_seerr_requester_watch({"title": "Old Western", "tmdbId": 1}, MagicMock(), exclude, seerr, MagicMock(), 1)
    return seerr.get_request_data.called


def _checks_plex_watchlist(value):
    from app.media_cleaner import MediaCleaner

    cleaner = MediaCleaner.__new__(MediaCleaner)
    cleaner.plex_watchlist = MagicMock()
    cleaner.plex_watchlist.get_items.return_value = {"tmdb": {1: {"user": "owner"}}}
    cleaner.get_plex_watchlist_items("movie", {"exclude": {"plex_watchlist": value}})
    return cleaner.plex_watchlist.get_items.called


def _writes_days_left_labels(value):
    config = MagicMock(settings={
        "dry_run": False,
        "scheduler": {},
        "plex": {"url": "http://plex.invalid:32400", "token": "t"},
        "tautulli": {"url": "http://tautulli.invalid:8181", "api_key": "k"},
    })
    server = MagicMock()
    plex_item = MagicMock(ratingKey="1001", title="Old Western", labels=[])
    server.find_item.return_value = plex_item
    server.get_items_with_label.return_value = []
    plex_library = MagicMock()
    plex_library.listFilterChoices.return_value = []
    library = {
        "name": "Films",
        "leaving_soon": {
            "duration": "7d",
            "labels": {"name": "leaving-soon", "days_left": value},
        },
    }
    with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
        cleaner = MediaCleaner(config, media_server=server)
        cleaner.process_leaving_soon(
            library, plex_library, [{"title": "Old Western", "year": 2001}], "movie"
        )
    return any(
        isinstance(call.args[1], str) and call.args[1].startswith("leaving-") and call.args[1][8:-1].isdigit() and call.args[1].endswith("d")
        for call in server.add_label.call_args_list
        if len(call.args) > 1
    )


CONSUMERS = {
    "libraries.allow_empty_watch_history": _guard_allows,
    "notifications.notify_on_dry_run": _notifies_on_dry_run,
    "notifications.include_preview": _notifies_on_preview_only,
    "notifications.email.use_tls": lambda v: _smtp_calls(v, "use_tls", False)[0],
    "notifications.email.use_ssl": lambda v: _smtp_calls(v, "use_ssl", False)[1],
    "notifications.leaving_soon.email.use_tls": lambda v: _smtp_calls(v, "use_tls", True)[0],
    "notifications.leaving_soon.email.use_ssl": lambda v: _smtp_calls(v, "use_ssl", True)[1],
    "dry_run": _runs_for_real,
    "scheduler.enabled": _starts_the_scheduler,
    "scheduler.run_on_startup": _runs_on_startup,
    "notifications.enabled": _notifies_at_all,
    "notifications.leaving_soon.include_saved_items": _lists_saved_items,
    "libraries.keep_collections_together": _groups_collections,
    "libraries.apply_last_watch_threshold_to_collections": _judges_by_collection,
    "libraries.exclude.seerr.update_status": _updates_seerr,
    "libraries.exclude.seerr.include_pending": _protects_pending_requests,
    "libraries.exclude.seerr.protect_unwatched_requesters.enabled": _checks_requesters,
    "libraries.leaving_soon.respect_manual_removals": _respects_manual_removals,
    "libraries.exclude.plex_watchlist": _checks_plex_watchlist,
    "libraries.leaving_soon.labels.days_left": _writes_days_left_labels,
}

# Every other bool in the schema, and why it is not read by truthiness alone.
NOT_TRUTHINESS = {
    "libraries.exclude.radarr.monitored": "compared with == against a boolean, a known break",
    "libraries.exclude.sonarr.monitored": "compared with == against a boolean, a known break",
    "ssl_verify": "read as a CA bundle path when it is text, a known break",
    "libraries.add_list_exclusion_on_delete": "passed on to Radarr or Sonarr as written",
    "libraries.leaving_soon.collection.promote_home": "passed on to Plex, which calls int() on it",
    "libraries.leaving_soon.collection.promote_shared": "passed on to Plex, which calls int() on it",
    "plex_library_scan_after_actions": "not read by the app",
    "tautulli_library_scan_after_actions": "not read by the app",
}


def test_the_allowlist_is_exactly_the_fields_with_a_consumer_proof():
    assert set(validate.WARN_ONLY) == set(CONSUMERS)


def test_every_bool_in_the_schema_is_either_proven_truthiness_only_or_says_why_not():
    bools = {f for f, kind in LEAVES.items() if kind is bool}

    assert bools == set(CONSUMERS) | set(NOT_TRUTHINESS)
    assert not set(CONSUMERS) & set(NOT_TRUTHINESS)


@pytest.mark.parametrize("field", sorted(CONSUMERS))
@pytest.mark.parametrize("value, truthy", [("false", True), ("no", True), (1, True), (0, False)])
def test_an_allowlisted_field_is_read_by_its_consumer_exactly_as_the_warning_says(tmp_path, services, field, value, truthy):
    # The consumer only tests the value for truthiness, so "false" acts as true and 0 as false.
    assert bool(CONSUMERS[field](value)) is truthy

    settings = valid_settings()
    if ".email." in field:
        section = settings.setdefault("notifications", {})
        (section.setdefault("leaving_soon", {}) if "leaving_soon" in field else section)["email"] = dict(SMTP)
    if "seerr" in field:
        settings["seerr"] = {"url": "http://seerr.invalid:5055", "api_key": "seerr-key-fiction"}
    if "include_saved_items" in field:
        settings.setdefault("notifications", {}).setdefault("leaving_soon", {})["webhook"] = {"url": "https://example.com"}
    set_at(settings, field.replace("libraries.", "libraries.0."), value)
    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is True and result["errors"] == []
    message = warnings_for(result)[field.replace("libraries.", "libraries[0].")]
    effect = validate.WARN_ONLY[field][0 if truthy else 1]
    assert f"it is read as {str(truthy).lower()}, so {effect}. Write true or false" in message


def test_a_quoted_false_on_run_on_startup_says_deleterr_runs_on_every_restart(tmp_path, services):
    settings = valid_settings()
    settings["scheduler"] = {"run_on_startup": "false"}

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is True
    assert warnings_for(result)["scheduler.run_on_startup"] == (
        "'false' is not a boolean. Startup does not convert it: it is read as true, "
        "so deleterr runs on every restart. Write true or false"
    )


def test_a_quoted_false_is_never_an_error_for_a_truthiness_field(tmp_path, services):
    for field in CONSUMERS:
        settings = valid_settings()
        if "seerr" in field:
            settings["seerr"] = {"url": "http://seerr.invalid:5055", "api_key": "seerr-key-fiction"}
        set_at(settings, field.replace("libraries.", "libraries.0."), "false")
        if ".email." in field:
            section = settings.setdefault("notifications", {})
            (section.setdefault("leaving_soon", {}) if "leaving_soon" in field else section)["email"] = dict(SMTP)
        assert validate.check_schema(settings) == [], field


def _leaf_fields(model=DeleterrConfig, path=()):
    """Every bool and int setting in the schema, at every path it appears."""
    for name, info in model.model_fields.items():
        for kind in typing.get_args(info.annotation) or (info.annotation,):
            for inner in typing.get_args(kind) or (kind,):
                if isinstance(inner, type) and issubclass(inner, BaseModel):
                    yield from _leaf_fields(inner, path + (name,))
                elif inner in (bool, int):
                    yield ".".join(path + (name,)), inner


LEAVES = dict(_leaf_fields())
RULE_REJECTED = ("seerr.min_request_age_days", "min_deletions_to_notify")


def test_every_bool_and_number_setting_in_the_schema_was_swept():
    assert set(CONSUMERS) <= set(LEAVES) and len(LEAVES) >= 38


def _sweepable(field):
    """Not a known break, and not rejected by startup itself."""
    names = {b.field for b in validate.KNOWN_BREAKS}
    return not any(field.endswith(f) for f in RULE_REJECTED) and not any(field == f or field.endswith("." + f) for f in names)


@pytest.mark.parametrize("field", sorted(f for f in LEAVES if _sweepable(f)))
def test_a_field_that_is_not_a_known_break_never_makes_validate_exit_1_for_a_wrong_type(field):
    values = ["true", 1, 0] if LEAVES[field] is bool else [True, 5.0]
    for value in values:
        settings = valid_settings()
        settings["libraries"][0]["leaving_soon"] = dict(LEAVING_SOON)
        path = field.replace("libraries.", "libraries.0.", 1)
        set_at(settings, path, value)

        assert validate.check_schema(settings) == [], (field, value)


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


def test_shipped_example_passes_startup_validation():
    """Copying settings.yaml.example must pass the same file, schema, and rule checks as startup."""
    issues = validate.static_issues("config/settings.yaml.example")

    assert issues == [], issues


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


def _seerr(settings):
    settings["seerr"] = {"url": "http://seerr.invalid:5055", "api_key": "seerr-key-fiction"}


# What startup rejects, and the field it is about. Each case fails one rule.
RULE_PATHS = [
    ("unknown sonarr", lambda s: s["libraries"][1].update(sonarr="Sonarr Missing"), "libraries[1].sonarr"),
    ("unknown radarr", lambda s: s["libraries"][0].update(radarr="Radarr Missing"), "libraries[0].radarr"),
    ("duration", lambda s: s["libraries"][0].update(leaving_soon={"duration": "soon"}), "libraries[0].leaving_soon.duration"),
    ("disk threshold", lambda s: s["libraries"][0].update(disk_size_threshold=[{"path": "/m", "threshold": "lots"}]), "libraries[0].disk_size_threshold"),
    ("watch status with collections", lambda s: s["libraries"][0].update(watch_status="watched", apply_last_watch_threshold_to_collections=True),
     "libraries[0].apply_last_watch_threshold_to_collections"),
    ("setting for the other instance type", lambda s: s["libraries"][1].update(keep_collections_together=True), "libraries[1].keep_collections_together"),
    ("radarr exclusions on a sonarr library", lambda s: s["libraries"][1].update(exclude={"radarr": {"paths": ["/x"]}}), "libraries[1].exclude.radarr"),
    ("sonarr status", lambda s: s["libraries"][1].update(exclude={"sonarr": {"status": ["typo"]}}), "libraries[1].exclude.sonarr.status"),
    ("justwatch country", lambda s: s["libraries"][0].update(exclude={"justwatch": {"available_on": ["Netflix"]}}), "libraries[0].exclude.justwatch.country"),
    ("seerr is not configured", lambda s: s["libraries"][0].update(exclude={"seerr": {"users": ["a"]}}), "libraries[0].exclude.seerr"),
    ("seerr grace period", lambda s: (_seerr(s), s["libraries"][0].update(exclude={"seerr": {"protect_unwatched_requesters": {"min_request_age_days": 9, "max_protection_days": 3}}})),
     "libraries[0].exclude.seerr.protect_unwatched_requesters.min_request_age_days"),
    ("webhook method", lambda s: s.update(notifications={"webhook": {"url": "http://hook.invalid", "method": "GET"}}), "notifications.webhook.method"),
    (
        "leaving soon colliding keys",
        lambda s: (
            s["libraries"][0].update(leaving_soon={"duration": "7d"}),
            s["libraries"].insert(
                1,
                {
                    "name": "Films",
                    "radarr": "Radarr Test",
                    "action_mode": "delete",
                    "leaving_soon": {"duration": "3d"},
                },
            ),
        ),
        "id",
    ),
]


@pytest.mark.parametrize("change, expected", [(c, e) for _, c, e in RULE_PATHS], ids=[n for n, _, _ in RULE_PATHS])
def test_each_startup_rule_error_names_the_field_it_is_about(tmp_path, services, change, expected):
    settings = valid_settings()
    change(settings)

    result = validate.validate(write_config(tmp_path, settings))

    assert {e["stage"] for e in result["errors"]} == {"rules"}, result["errors"]
    assert expected in paths(result)


def test_a_duration_too_large_for_a_timedelta_is_a_rules_error_not_a_traceback(tmp_path, services, capsys):
    from app.config import Config

    library = {"name": "Films", "radarr": "Radarr Test", "leaving_soon": {"duration": "1000000000d"}}
    with pytest.raises(OverflowError):  # startup itself crashes on it
        Config({"libraries": [library]}).validate_leaving_soon(library)
    settings = valid_settings()
    settings["libraries"][0]["leaving_soon"] = {"duration": "1000000000d"}
    config = write_config(tmp_path, settings)

    result = validate.validate(config)

    [error] = result["errors"]
    assert (error["stage"], error["path"]) == ("rules", "libraries[0].leaving_soon.duration")
    assert "1000000000d" in error["message"]
    assert validate.run_validate(config, as_json=True) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


@pytest.mark.parametrize("scheduler, expected", [
    ({"schedule": "invalid"}, "scheduler.schedule"),
    ({"schedule": "0 3 * *"}, "scheduler.schedule"),
    ({"schedule": "daily", "timezone": "Mars/Olympus"}, "scheduler.timezone"),
])
def test_a_schedule_or_timezone_that_startup_rejects_is_a_rules_error(tmp_path, services, scheduler, expected):
    from types import SimpleNamespace

    from app.scheduler import DeleterrScheduler

    with pytest.raises(Exception):  # startup: _parse_schedule raises, and start() waits for a fix
        DeleterrScheduler._parse_schedule(SimpleNamespace(scheduler_config=scheduler), scheduler["schedule"])
    settings = valid_settings()
    settings["scheduler"] = scheduler

    result = validate.validate(write_config(tmp_path, settings))

    assert {(e["stage"], e["path"]) for e in result["errors"]} == {("rules", expected)}


@pytest.mark.parametrize("scheduler", [
    {"schedule": "daily"}, {"schedule": "0 3 * * 0", "timezone": "Europe/Lisbon"}, {},
    {"enabled": False, "schedule": "invalid"},
])
def test_a_schedule_startup_accepts_or_never_reads_gets_no_finding(tmp_path, services, scheduler):
    settings = valid_settings()
    settings["scheduler"] = scheduler

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is True and result["warnings"] == []


def test_an_empty_leaving_soon_is_off_so_a_float_count_is_not_a_slice_bound(tmp_path, services):
    # The dispatcher tests the mapping for truthiness, so leaving_soon: {} runs the normal flow, where 2.0 works.
    settings = config_with("libraries.0.preview_next", 2.0, {"leaving_soon": {}})

    assert validate.check_schema(settings) == []
    assert validate.validate(write_config(tmp_path, settings))["ok"] is True


def test_a_padded_text_trakt_limit_is_a_warning_not_a_free_pass(tmp_path, services):
    settings = config_with("libraries.0.exclude.trakt.max_items_per_list", "100 ")
    settings["trakt"] = {"client_id": "id", "client_secret": "secret"}

    result = validate.validate(write_config(tmp_path, settings))

    assert result["ok"] is True
    assert "expected a whole number" in warnings_for(result)["libraries[0].exclude.trakt.max_items_per_list"]


NULL_SECTIONS = ("scheduler", "notifications", "trakt", "mdblist", "seerr")


def _startup_with_an_empty(section):
    """What startup does with an explicit null section. Each consumer calls .get on it."""
    base = {"plex": {"url": "http://plex.invalid:32400", "token": "t"}, "libraries": []}
    settings = {**base, section: None}
    if section == "scheduler":
        config = MagicMock(settings=settings)
        with patch.object(deleterr, "load_config", return_value=config), patch.object(deleterr, "acquire_instance_lock", return_value=True), \
                patch.object(deleterr.logger, "init_logger"), patch.object(sys, "argv", ["deleterr"]):
            deleterr.main()
    elif section == "notifications":
        NotificationManager(MagicMock(settings=settings))
    else:
        with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
            MediaCleaner(MagicMock(settings=settings))


@pytest.mark.parametrize("section", NULL_SECTIONS)
def test_an_empty_section_crashes_startup_and_is_a_rules_error_in_validate(tmp_path, services, section):
    with pytest.raises(AttributeError):
        _startup_with_an_empty(section)
    settings = valid_settings()
    settings[section] = None

    result = validate.validate(write_config(tmp_path, settings))

    assert {(e["stage"], e["path"]) for e in result["errors"]} == {("rules", section)}
    assert services.calls == []
