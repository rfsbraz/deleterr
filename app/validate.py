# encoding: utf-8
"""deleterr --validate: check a config file and the services it points at.

Read only. It never builds a Deleterr run, so nothing can be deleted, tagged or
changed. Errors come back by field path so a person or an agent can fix them.
"""

import copy
import json
import logging
from dataclasses import asdict, dataclass

import yaml
from pydantic import ValidationError

from app import logger
from app.config import VALIDATION_REQUEST_TIMEOUT_SECONDS, Config, load_yaml
from app.modules.plex import PlexMediaServer
from app.modules.radarr import DRadarr
from app.modules.sonarr import DSonarr
from app.modules.tautulli import Tautulli
from app.schema import DeleterrConfig, find_unknown_keys


@dataclass
class Issue:
    stage: str  # file, schema, rules or connection
    path: str
    message: str


class _RuleFailure(Exception):
    pass


class _RuleChecker(Config):
    """The startup rules, raising instead of waiting forever on the first failure."""

    def log_and_exit(self, msg):
        raise _RuleFailure(msg)


GLOBAL_RULES = ("validate_notifications",)

# The per-library rules that need no network. Tag and profile names are checked by --inventory.
LIBRARY_RULES = (
    "validate_library_connections",
    "validate_disk_size_threshold",
    "validate_action_mode",
    "validate_watch_status",
    "validate_sort_configuration",
    "validate_settings_for_instance",
    "validate_justwatch_exclusions",
    "validate_seerr_exclusions",
    "validate_leaving_soon",
)

# These also look up tags and profiles on the instances. With no instances to loop over, only the offline checks run.
EXCLUSION_RULES = ("validate_radarr_exclusions", "validate_sonarr_exclusions")


def read_settings(path):
    """Return (settings, issues). Never hangs or exits, unlike load_config."""
    try:
        with open(path, "r", encoding="utf8") as stream:
            settings = load_yaml(stream).settings
    except FileNotFoundError:
        return None, [Issue("file", path, "Configuration file not found")]
    except yaml.YAMLError as err:
        return None, [Issue("file", path, f"YAML parsing error: {err}")]
    except OSError as err:
        return None, [Issue("file", path, f"Cannot read the configuration file: {err.strerror or type(err).__name__}")]
    except ValueError as err:
        return None, [Issue("file", path, str(err))]
    if not isinstance(settings, dict):
        return None, [Issue("file", path, "The file must contain a mapping of settings at the top level")]
    return settings, []


def _loc(parts):
    path = ""
    for part in parts:
        path += f"[{part}]" if isinstance(part, int) else (f".{part}" if path else str(part))
    return path


def _normalized(settings):
    """A copy with the legacy overseerr keys renamed, as startup does before checking keys."""
    checker = _RuleChecker(copy.deepcopy(settings))
    try:
        checker._normalize_seerr_config()
    except (AttributeError, TypeError):
        # 'libraries' is not a list of mappings. The schema check below reports that.
        return copy.deepcopy(settings)
    return checker.settings


# Startup never applies this model rule, and it accepts preview_next: 0 with leaving_soon.
STARTUP_ACCEPTS = "leaving_soon requires preview_next > 0"


def _errors(settings, strict):
    try:
        DeleterrConfig.model_validate(settings, strict=strict)
    except ValidationError as err:
        return [e for e in err.errors() if STARTUP_ACCEPTS not in e["msg"]]
    return []


def _read_as(error):
    """How startup uses a value of the wrong type. It never converts it, it uses the value as written."""
    value = error["input"]
    if error["type"] == "bool_type":
        return (
            f"{value!r} is not a boolean. Startup does not convert it, so it is read as "
            f"{str(bool(value)).lower()}. Write true or false"
        )
    if isinstance(value, str):
        used = f"read as the text {value!r}"
    else:
        used = "used as written"
    return (
        f"{value!r} is not the type the schema expects ({error['msg'].rstrip('.').lower()}). "
        f"Startup does not convert it, so it is {used}"
    )


def check_schema(settings):
    """Errors only. A wrong type that the lax schema would convert is a warning, see schema_warnings."""
    settings = _normalized(settings)
    broken = {tuple(e["loc"]) for e in _errors(settings, strict=False)}
    issues = [
        Issue("schema", _loc(e["loc"]) or "(root)", e["msg"])
        for e in _errors(settings, strict=True) if tuple(e["loc"]) in broken
    ]
    issues += [Issue("schema", key.path, key.message()) for key in find_unknown_keys(settings)]
    return issues


def schema_warnings(settings):
    """Values of the wrong type that startup accepts but reads differently from what was meant."""
    settings = _normalized(settings)
    broken = {tuple(e["loc"]) for e in _errors(settings, strict=False)}
    return [
        Issue("schema", _loc(e["loc"]), _read_as(e))
        for e in _errors(settings, strict=True) if tuple(e["loc"]) not in broken and "input" in e and e["loc"]
    ]


def check_rules(settings):
    checker = _RuleChecker(copy.deepcopy(settings))
    checker._normalize_seerr_config()
    offline = _RuleChecker({**checker.settings, "radarr": [], "sonarr": []})
    calls = [("", checker, name, ()) for name in GLOBAL_RULES]
    for index, library in enumerate(checker.settings.get("libraries", [])):
        calls += [(f"libraries[{index}]", checker, name, (library,)) for name in LIBRARY_RULES]
        calls += [(f"libraries[{index}]", offline, name, (library,)) for name in EXCLUSION_RULES]

    issues = []
    for path, target, name, args in calls:
        try:
            getattr(target, name)(*args)
        except _RuleFailure as err:
            issues.append(Issue("rules", path or name.removeprefix("validate_"), str(err)))
        except (KeyError, TypeError, AttributeError) as err:
            issues.append(Issue("rules", path, f"{name} could not read the config: {err!r}"))
    return issues


def _secrets(settings):
    return list(logger.configured_secrets(settings))


def _redact_issues(issues, settings):
    """Remove configured secrets from messages and paths. Some parsers echo a value lowercased, so match that too."""
    secrets = _secrets(settings)
    secrets += [s.lower() for s in secrets if isinstance(s, str)]
    for issue in issues:
        issue.message = logger.redact_secrets(issue.message, secrets)
        issue.path = logger.redact_secrets(issue.path, secrets)


def _probe(path, secrets, check):
    try:
        check()
    except Exception as err:
        return Issue("connection", path, logger.redact_secrets(f"{type(err).__name__}: {err}", secrets))
    return None


def check_connections(settings):
    """Return (checked paths, issues). Only reads from each service."""
    secrets = _secrets(settings)
    ssl_verify = settings.get("ssl_verify", False)
    probes = [("plex", lambda: PlexMediaServer(
        settings["plex"]["url"], settings["plex"]["token"],
        ssl_verify=ssl_verify, timeout=VALIDATION_REQUEST_TIMEOUT_SECONDS,
    ))]
    if settings.get("tautulli"):
        tautulli = settings["tautulli"]
        probes.append(("tautulli", lambda: Tautulli(tautulli["url"], tautulli["api_key"], ssl_verify=ssl_verify).test_connection()))
    for key, client in (("radarr", DRadarr), ("sonarr", DSonarr)):
        for index, item in enumerate(settings.get(key) or []):
            probes.append((
                f"{key}[{index}]",
                lambda client=client, item=item: client(item["name"], item["url"], item["api_key"]).instance.get_health(),
            ))

    issues = [issue for path, check in probes if (issue := _probe(path, secrets, check))]
    return [path for path, _ in probes], issues


def _check_statically(path):
    settings, issues = read_settings(path)
    warnings = []
    if settings is not None:
        issues += check_schema(settings)
        warnings = schema_warnings(settings) if not issues else []
        if not issues:
            issues += check_rules(settings)
        # A secret can sit in the wrong field, or be a key, and a rule message quotes the value it rejected.
        _redact_issues(issues + warnings, settings)
    return settings, issues, warnings


def static_issues(path):
    """File, schema and rule problems. No service is contacted, and nothing is logged."""
    logging.disable(logging.CRITICAL)
    try:
        return _check_statically(path)[1]
    finally:
        logging.disable(logging.NOTSET)


def validate(path):
    settings, issues, warnings = _check_statically(path)
    checked = []
    if settings is not None and not issues:
        checked, connection_issues = check_connections(settings)
        issues += connection_issues
    return {
        "ok": not issues, "config": path, "checked": checked,
        "errors": [asdict(i) for i in issues], "warnings": [asdict(w) for w in warnings],
    }


def run_validate(path, as_json=False):
    """Print the result and return the exit code: 0 when the config is valid, 1 otherwise."""
    result = validate(path)
    if as_json:
        print(json.dumps(result, indent=2))
    else:
        for error in result["errors"]:
            print(f"ERROR [{error['stage']}] {error['path']}: {error['message']}")
        for warning in result["warnings"]:
            print(f"WARNING [{warning['stage']}] {warning['path']}: {warning['message']}")
        for name in result["checked"]:
            if not any(e["path"] == name for e in result["errors"]):
                print(f"OK {name} is reachable")
        print("Configuration is valid" if result["ok"] else f"{len(result['errors'])} problem(s) found")
    return 0 if result["ok"] else 1
