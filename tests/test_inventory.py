"""deleterr --inventory (#432). Plex, Tautulli, Radarr and Sonarr are all faked."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

from app import deleterr, inventory

PLEX_TOKEN = "plex-token-fiction"


def settings_with_references():
    return {
        "plex": {"url": "http://plex.invalid:32400", "token": PLEX_TOKEN},
        "tautulli": {"url": "http://tautulli.invalid:8181", "api_key": "tautulli-key-fiction"},
        "radarr": [{"name": "Radarr Test", "url": "http://radarr.invalid:7878", "api_key": "radarr-key-fiction"}],
        "sonarr": [{"name": "Sonarr Test", "url": "http://sonarr.invalid:8989", "api_key": "sonarr-key-fiction"}],
        "libraries": [
            {
                "name": "Films",
                "radarr": "Radarr Test",
                "action_mode": "delete",
                "exclude": {"radarr": {"tags": ["Keep", "Favourite"], "quality_profiles": ["Ultra HD", "Nope HD"]}},
            },
            {
                "name": "Cartoons",
                "sonarr": "Sonarr Missing",
                "action_mode": "delete",
                "exclude": {
                    "sonarr": {"tags": ["keep"], "quality_profiles": ["Standard"]},
                    "seerr": {"protect_unwatched_requesters": {"user_mapping": {"mia_seerr": "mia", "ben_seerr": "nobody"}}},
                },
            },
        ],
    }


def write_config(tmp_path, settings):
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    return str(path)


class FakeService:
    """One fake service with fixed data. Only read-only calls are allowed."""

    READ_ONLY = {"get_tags", "get_quality_profiles", "get_users", "library"}

    def __init__(self, kind, calls, data, error=None):
        self.kind, self.calls, self.data, self.error = kind, calls, data, error

    def __call__(self, *args, **kwargs):
        self.calls.append((self.kind, "connect"))
        return self

    @property
    def server(self):
        return self

    @property
    def library(self):
        self.calls.append((self.kind, "library"))
        if self.error:
            raise self.error
        return SimpleNamespace(sections=lambda: self.data)

    def __getattr__(self, name):
        if name not in self.READ_ONLY:
            raise AssertionError(f"{self.kind}.{name} is not a read only call")

        def call(*args, **kwargs):
            self.calls.append((self.kind, name))
            if self.error:
                raise self.error
            return self.data

        return call


@pytest.fixture
def services(monkeypatch):
    calls = []
    data = {
        "plex": [SimpleNamespace(title="Films", type="movie"), SimpleNamespace(title="Shows", type="show")],
        "radarr_tags": [{"id": 1, "label": "keep"}, {"id": 2, "label": "4k"}],
        "radarr_profiles": [{"id": 1, "name": "Ultra HD"}, {"id": 2, "name": "HD-1080p"}],
        "sonarr_tags": [{"id": 1, "label": "keep"}],
        "sonarr_profiles": [{"id": 1, "name": "Standard"}],
        "users": [
            {"username": "mia", "friendly_name": "Mia"},
            {"username": "ben", "friendly_name": "Ben"},
        ],
    }

    class Arr(FakeService):
        def __init__(self, kind, tags, profiles, error=None):
            super().__init__(kind, calls, None, error)
            self.tags, self.profiles = tags, profiles

        def get_tags(self):
            self.calls.append((self.kind, "get_tags"))
            if self.error:
                raise self.error
            return self.tags

        def get_quality_profiles(self):
            self.calls.append((self.kind, "get_quality_profiles"))
            return self.profiles

    def install(**errors):
        monkeypatch.setattr(inventory, "PlexMediaServer", FakeService("plex", calls, data["plex"], errors.get("plex")))
        monkeypatch.setattr(inventory, "Tautulli", FakeService("tautulli", calls, data["users"], errors.get("tautulli")))
        monkeypatch.setattr(inventory, "DRadarr", Arr("radarr", data["radarr_tags"], data["radarr_profiles"], errors.get("radarr")))
        monkeypatch.setattr(inventory, "DSonarr", Arr("sonarr", data["sonarr_tags"], data["sonarr_profiles"], errors.get("sonarr")))

    install()
    install.calls = calls
    return install


def missing(result):
    return {(m["path"], m["name"]) for m in result["missing"]}


def test_lists_what_exists(tmp_path, services):
    result = inventory.collect(write_config(tmp_path, settings_with_references()))

    assert result["plex"]["libraries"] == [{"name": "Films", "type": "movie"}, {"name": "Shows", "type": "show"}]
    assert result["radarr"] == [{"name": "Radarr Test", "tags": ["keep", "4k"], "quality_profiles": ["Ultra HD", "HD-1080p"]}]
    assert result["sonarr"] == [{"name": "Sonarr Test", "tags": ["keep"], "quality_profiles": ["Standard"]}]
    assert result["tautulli"]["users"] == [
        {"username": "mia", "friendly_name": "Mia"},
        {"username": "ben", "friendly_name": "Ben"},
    ]
    assert result["errors"] == []


def test_flags_referenced_names_that_do_not_exist(tmp_path, services):
    result = inventory.collect(write_config(tmp_path, settings_with_references()))

    assert missing(result) == {
        ("libraries[0].exclude.radarr.tags[1]", "Favourite"),
        ("libraries[0].exclude.radarr.quality_profiles[1]", "Nope HD"),
        ("libraries[1].name", "Cartoons"),
        ("libraries[1].sonarr", "Sonarr Missing"),
        ("libraries[1].exclude.seerr.protect_unwatched_requesters.user_mapping.ben_seerr", "nobody"),
    }


def test_existing_names_are_listed_as_found_with_their_kind(tmp_path, services):
    result = inventory.collect(write_config(tmp_path, settings_with_references()))

    found = {(r["path"], r["kind"]) for r in result["referenced"] if r["exists"]}
    assert ("libraries[0].name", "plex_library") in found
    assert ("libraries[0].exclude.radarr.tags[0]", "radarr_tag") in found
    assert ("libraries[0].exclude.radarr.quality_profiles[0]", "radarr_quality_profile") in found
    assert ("libraries[1].exclude.seerr.protect_unwatched_requesters.user_mapping.mia_seerr", "tautulli_user") in found


def test_a_misspelled_include_tag_is_missing_and_a_real_one_matches_without_case(tmp_path, services):
    settings = settings_with_references()
    settings["libraries"][0]["include"] = {"radarr": {"tags": ["remvoe", "KEEP"]}}
    settings["libraries"].append({
        "name": "Shows", "sonarr": "Sonarr Test", "action_mode": "delete",
        "include": {"sonarr": {"tags": ["gone"]}},
    })

    result = inventory.collect(write_config(tmp_path, settings))

    assert ("libraries[0].include.radarr.tags[0]", "remvoe") in missing(result)
    assert ("libraries[0].include.radarr.tags[1]", "KEEP") not in missing(result)
    assert ("libraries[2].include.sonarr.tags[0]", "gone") in missing(result)
    found = {(r["path"], r["kind"], r["exists"]) for r in result["referenced"]}
    assert ("libraries[0].include.radarr.tags[1]", "radarr_tag", True) in found
    assert ("libraries[2].include.sonarr.tags[0]", "sonarr_tag", False) in found


def test_an_unreadable_service_leaves_include_tags_unchecked(tmp_path, services):
    services(radarr=ConnectionError("down"))
    settings = settings_with_references()
    settings["libraries"][0]["include"] = {"radarr": {"tags": ["remvoe"]}}

    result = inventory.collect(write_config(tmp_path, settings))

    unchecked = [r for r in result["referenced"] if r["path"] == "libraries[0].include.radarr.tags[0]"]
    assert unchecked == [{"path": "libraries[0].include.radarr.tags[0]", "kind": "radarr_tag", "name": "remvoe", "exists": None}]
    assert ("libraries[0].include.radarr.tags[0]", "remvoe") not in missing(result)


def test_tag_match_ignores_case_like_the_cleaner_does(tmp_path, services):
    settings = settings_with_references()
    settings["libraries"][0]["exclude"]["radarr"] = {"tags": ["KEEP"]}

    result = inventory.collect(write_config(tmp_path, settings))

    assert missing(result) == {
        ("libraries[1].name", "Cartoons"),
        ("libraries[1].sonarr", "Sonarr Missing"),
        ("libraries[1].exclude.seerr.protect_unwatched_requesters.user_mapping.ben_seerr", "nobody"),
    }


def test_unreadable_service_is_an_error_and_its_names_are_not_flagged(tmp_path, services):
    services(radarr=ConnectionError("down"))

    result = inventory.collect(write_config(tmp_path, settings_with_references()))

    assert [(e["path"]) for e in result["errors"]] == ["radarr[0]"]
    assert result["radarr"] == [{"name": "Radarr Test", "tags": None, "quality_profiles": None}]
    assert not any(path.startswith("libraries[0].exclude.radarr") for path, _ in missing(result))


def test_works_with_only_the_connection_sections(tmp_path, services):
    settings = settings_with_references()
    del settings["libraries"], settings["tautulli"]

    result = inventory.collect(write_config(tmp_path, settings))

    assert result["referenced"] == []
    assert result["tautulli"] is None
    assert result["plex"]["libraries"]


def test_missing_plex_section_is_reported(tmp_path, services):
    settings = settings_with_references()
    del settings["plex"]

    result = inventory.collect(write_config(tmp_path, settings))

    assert result["plex"] is None
    assert result["errors"][0]["path"] == "plex"


def test_secrets_are_removed_from_errors(tmp_path, services):
    services(plex=ConnectionError(f"GET /?X-Plex-Token={PLEX_TOKEN} failed"))

    result = inventory.collect(write_config(tmp_path, settings_with_references()))

    assert PLEX_TOKEN not in json.dumps(result)


def test_file_problem_is_an_error(tmp_path, services):
    result = inventory.collect(str(tmp_path / "nope.yaml"))

    assert result["errors"][0]["path"].endswith("nope.yaml")


def test_json_output_and_exit_code(tmp_path, services, capsys):
    path = write_config(tmp_path, settings_with_references())

    assert inventory.run_inventory(path, as_json=True) == 0
    assert json.loads(capsys.readouterr().out)["plex"]["libraries"][0]["name"] == "Films"

    services(sonarr=ConnectionError("down"))
    assert inventory.run_inventory(path, as_json=True) == 1
    assert json.loads(capsys.readouterr().out)["errors"][0]["path"] == "sonarr[0]"


def test_text_output_marks_missing_names(tmp_path, services, capsys):
    inventory.run_inventory(write_config(tmp_path, settings_with_references()))

    out = capsys.readouterr().out
    assert "Films (movie)" in out
    assert "MISSING libraries[1].sonarr: arr_instance 'Sonarr Missing'" in out
    assert "OK libraries[0].name" in out


def test_incomplete_tautulli_section_is_reported(tmp_path, services):
    settings = settings_with_references()
    settings["tautulli"] = {"url": "http://tautulli.invalid:8181"}

    result = inventory.collect(write_config(tmp_path, settings))

    assert "tautulli" in [e["path"] for e in result["errors"]]


def test_malformed_arr_entries_are_errors_and_the_rest_is_still_listed(tmp_path, services):
    settings = settings_with_references()
    settings["radarr"] = [None]
    settings["sonarr"] = {"name": "Sonarr Test"}

    result = inventory.collect(write_config(tmp_path, settings))

    assert {"radarr[0]", "sonarr"} <= {e["path"] for e in result["errors"]}
    assert result["plex"]["libraries"]
    assert result["tautulli"]["users"]


def test_an_empty_user_list_means_mapped_users_are_missing(tmp_path, services, monkeypatch):
    monkeypatch.setattr(inventory, "Tautulli", FakeService("tautulli", [], []))

    result = inventory.collect(write_config(tmp_path, settings_with_references()))

    assert ("libraries[1].exclude.seerr.protect_unwatched_requesters.user_mapping.mia_seerr", "mia") in missing(result)


def test_names_under_an_unknown_instance_are_listed_as_unchecked(tmp_path, services):
    result = inventory.collect(write_config(tmp_path, settings_with_references()))

    unchecked = {r["path"] for r in result["referenced"] if r["exists"] is None}
    assert "libraries[1].exclude.sonarr.tags[0]" in unchecked
    assert "libraries[1].exclude.sonarr.quality_profiles[0]" in unchecked


def test_legacy_overseerr_user_mapping_is_checked_with_its_original_path(tmp_path, services):
    settings = settings_with_references()
    exclude = settings["libraries"][1]["exclude"]
    exclude["overseerr"] = exclude.pop("seerr")

    result = inventory.collect(write_config(tmp_path, settings))

    assert ("libraries[1].exclude.overseerr.protect_unwatched_requesters.user_mapping.ben_seerr", "nobody") in missing(result)


def test_mapped_users_must_match_the_tautulli_username_exactly(tmp_path, services):
    # The cleaner hands the mapped value to Tautulli unchanged, and Tautulli matches usernames, not display names.
    settings = settings_with_references()
    settings["libraries"][1]["exclude"]["seerr"]["protect_unwatched_requesters"]["user_mapping"] = {
        "a": "mia", "b": "Mia", "c": "MIA", "d": "ben",
    }

    result = inventory.collect(write_config(tmp_path, settings))

    prefix = "libraries[1].exclude.seerr.protect_unwatched_requesters.user_mapping."
    assert {p[len(prefix):] for p, _ in missing(result) if p.startswith(prefix)} == {"b", "c"}


def test_exclusions_without_an_instance_are_listed_as_unchecked(tmp_path, services):
    settings = settings_with_references()
    del settings["libraries"][0]["radarr"]

    result = inventory.collect(write_config(tmp_path, settings))

    unchecked = {r["path"] for r in result["referenced"] if r["exists"] is None}
    assert "libraries[0].exclude.radarr.tags[0]" in unchecked
    assert "libraries[0].exclude.radarr.quality_profiles[1]" in unchecked


def test_paths_keep_their_position_when_a_list_has_blank_entries(tmp_path, services):
    settings = settings_with_references()
    settings["libraries"][0]["exclude"]["radarr"]["tags"] = [None, "keep", "Favourite"]

    result = inventory.collect(write_config(tmp_path, settings))

    paths = {r["path"]: r["exists"] for r in result["referenced"] if "radarr.tags" in r["path"]}
    assert paths == {"libraries[0].exclude.radarr.tags[1]": True, "libraries[0].exclude.radarr.tags[2]": False}


def test_a_malformed_instance_value_leaves_its_exclusions_unchecked(tmp_path, services):
    settings = settings_with_references()
    settings["libraries"][0]["radarr"] = ["Radarr Test"]
    settings["libraries"][1]["sonarr"] = {"name": "Sonarr Test"}

    result = inventory.collect(write_config(tmp_path, settings))

    unchecked = {r["path"] for r in result["referenced"] if r["exists"] is None}
    assert "libraries[0].exclude.radarr.tags[0]" in unchecked
    assert "libraries[1].exclude.sonarr.tags[0]" in unchecked


def test_a_broken_yaml_file_never_puts_a_secret_in_the_output(tmp_path, services):
    path = tmp_path / "settings.yaml"
    path.write_text('plex:\n  token: "secret-token-fiction\n  url: x\n', encoding="utf-8")

    result = inventory.collect(str(path))

    assert result["errors"]
    assert "secret-token-fiction" not in json.dumps(result)


def test_library_names_are_matched_like_plex_does(tmp_path, services):
    # Plex looks a library up ignoring case and surrounding spaces, so the cleaner accepts these.
    settings = settings_with_references()
    settings["libraries"][0]["name"] = " films "

    result = inventory.collect(write_config(tmp_path, settings))

    assert ("libraries[0].name", " films ") not in missing(result)


class TestReadOnly:
    """--inventory only reads. The fakes fail on any other call, and no run object is built."""

    def run_main(self, monkeypatch, tmp_path, *flags):
        monkeypatch.setattr(sys, "argv", ["deleterr", "--config", write_config(tmp_path, settings_with_references()), *flags])
        monkeypatch.setattr(deleterr.logger, "init_logger", MagicMock())
        monkeypatch.setattr(deleterr.logger, "route_console_to_stderr", MagicMock())
        for name in ("Deleterr", "DeleterrScheduler", "acquire_instance_lock", "load_config"):
            monkeypatch.setattr(deleterr, name, MagicMock(side_effect=AssertionError(f"{name} must not run")), raising=False)
        monkeypatch.setattr("app.on_demand.OnDemandCleaner", MagicMock(side_effect=AssertionError("free-up must not run")))
        with pytest.raises(SystemExit) as exit_info:
            deleterr.main()
        return exit_info.value.code

    def test_inventory_makes_only_read_only_calls(self, monkeypatch, tmp_path, services):
        assert self.run_main(monkeypatch, tmp_path, "--inventory") == 0

        names = {name for _, name in services.calls}
        assert names <= {"connect", "library", "get_tags", "get_quality_profiles", "get_users"}

    def test_inventory_with_free_up_still_only_reads(self, monkeypatch, tmp_path, services):
        assert self.run_main(monkeypatch, tmp_path, "--inventory", "--free-up", "1TB", "--run-once") == 0

    def test_inventory_does_not_write_a_log_file(self, monkeypatch, tmp_path, services):
        self.run_main(monkeypatch, tmp_path, "--inventory")

        assert not deleterr.logger.init_logger.call_args.kwargs["log_dir"]

    def test_json_routes_logs_to_stderr(self, monkeypatch, tmp_path, services):
        self.run_main(monkeypatch, tmp_path, "--inventory", "--json")

        deleterr.logger.route_console_to_stderr.assert_called_once()


def test_tautulli_get_users_pages_through_the_users_table():
    from app.modules.tautulli import USERS_PAGE_SIZE, Tautulli

    full = [{"username": f"user{i}", "friendly_name": f"User {i}", "user_id": i} for i in range(USERS_PAGE_SIZE)]
    last = [{"username": "last", "friendly_name": None, "user_id": 999}]
    tautulli = Tautulli.__new__(Tautulli)
    tautulli.api = MagicMock()
    tautulli.api.get_users_table.side_effect = [{"data": full}, {"data": last}]

    users = tautulli.get_users()

    assert len(users) == USERS_PAGE_SIZE + 1
    assert users[-1] == {"username": "last", "friendly_name": None}
    assert [c.kwargs["start"] for c in tautulli.api.get_users_table.call_args_list] == [0, USERS_PAGE_SIZE]


def test_tautulli_get_users_rejects_an_unexpected_response():
    from app.modules.tautulli import Tautulli, TautulliApiError

    tautulli = Tautulli.__new__(Tautulli)
    tautulli.api = MagicMock()
    tautulli.api.get_users_table.return_value = ["not", "a", "dict"]

    with pytest.raises(TautulliApiError):
        tautulli.get_users()


def test_an_instance_with_a_name_but_no_credentials_is_reported_not_missing(tmp_path, services):
    settings = settings_with_references()
    del settings["radarr"][0]["api_key"]

    result = inventory.collect(write_config(tmp_path, settings))

    [error] = [e for e in result["errors"] if e["path"] == "radarr[0]"]
    assert "api_key" in error["message"] and "url" not in error["message"]
    assert ("libraries[0].radarr", "Radarr Test") not in missing(result)
    assert {"name": "Radarr Test", "tags": None, "quality_profiles": None} in result["radarr"]
    unchecked = {r["path"] for r in result["referenced"] if r["exists"] is None}
    assert "libraries[0].exclude.radarr.tags[0]" in unchecked
    assert services.calls.count(("radarr", "connect")) == 0


@pytest.mark.parametrize("empty", [{}, "", 0, False])
def test_an_empty_instance_section_of_the_wrong_type_is_a_warning_not_a_silent_empty_list(tmp_path, services, empty):
    settings = settings_with_references()
    settings["radarr"] = empty

    result = inventory.collect(write_config(tmp_path, settings))

    assert result["warnings"] == [{"path": "radarr", "message": "radarr is empty, so no instances are configured"}]
    assert not [e for e in result["errors"] if e["path"] == "radarr"]
    assert result["radarr"] == []


@pytest.mark.parametrize("quiet", ["missing", None, []])
def test_an_absent_null_or_empty_list_instance_section_has_no_warning(tmp_path, services, quiet):
    settings = settings_with_references()
    if quiet == "missing":
        del settings["radarr"]
    else:
        settings["radarr"] = quiet

    assert inventory.collect(write_config(tmp_path, settings))["warnings"] == []


def test_the_empty_section_warning_is_printed_and_keeps_the_exit_code(tmp_path, services, capsys):
    settings = settings_with_references()
    settings["sonarr"] = {}
    path = write_config(tmp_path, settings)

    assert inventory.run_inventory(path) == 0
    assert "WARNING sonarr: sonarr is empty, so no instances are configured" in capsys.readouterr().out
    assert inventory.run_inventory(path, as_json=True) == 0
    assert json.loads(capsys.readouterr().out)["warnings"][0]["path"] == "sonarr"
