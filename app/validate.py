# encoding: utf-8
"""deleterr --validate: check a config file and the services it points at.

Read only. It never builds a Deleterr run, so nothing can be deleted, tagged or
changed. Errors come back by field path so a person or an agent can fix them.
"""

import copy
import json
import logging
import re
from dataclasses import asdict, dataclass
from typing import Callable

import yaml
from pydantic import ValidationError

from app import logger
from app.config import VALIDATION_REQUEST_TIMEOUT_SECONDS, Config, load_yaml
from app.modules.plex import PlexMediaServer
from app.modules.radarr import DRadarr
from app.modules.sonarr import DSonarr
from app.modules.tautulli import Tautulli
from app.schema import DeleterrConfig, find_unknown_keys
from app.utils import normalize_path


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


GLOBAL_RULES = ("validate_notifications", "validate_leaving_soon_state_keys")

# The per-library rules that need no network. Tag and profile names are checked by --inventory.
LIBRARY_RULES = (
    "validate_library_connections",
    "validate_disk_size_threshold",
    "validate_action_mode",
    "validate_library_root_folder",
    "validate_watch_status",
    "validate_sort_configuration",
    "validate_settings_for_instance",
    "validate_justwatch_exclusions",
    "validate_inclusions",
    "validate_quality_rules",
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


def _read_as(error, path=None):
    """How startup uses a value of the wrong type. It never converts it, it uses the value as written."""
    value = error["input"]
    if error["type"] == "bool_type":
        truth = bool(value)
        effect = WARN_ONLY.get(path, ("", ""))[0 if truth else 1]
        return (
            f"{value!r} is not a boolean. Startup does not convert it: it is read as "
            f"{str(truth).lower()}, so {effect}. Write true or false"
        )
    if isinstance(value, str):
        used = f"read as the text {value!r}"
    else:
        used = "used as written"
    return (
        f"{value!r} is not the type the schema expects ({error['msg'].rstrip('.').lower()}). "
        f"Startup does not convert it, so it is {used}"
    )


# Startup never converts a wrong type, it uses the value as written. What that does depends on the consumer,
# so a wrong-typed value is only an error when it is known to break (KNOWN_BREAKS), or when startup itself
# rejects it (the rules stage). Otherwise it is a warning, or no finding when the consumer is proven to cope.
# tests/test_validate_consumers.py and tests/test_validate.py prove every entry below against its real consumer.


@dataclass(frozen=True)
class Break:
    field: str  # the setting, by the end of its path: "batch_size" or "webhook.timeout"
    kind: str  # text (a string) or float
    effect: str
    applies: Callable = lambda library, value: True  # whether the consumer is reached with this library


def _leaving_soon(library):
    leaving_soon = library.get("leaving_soon")
    return leaving_soon if isinstance(leaving_soon, dict) and leaving_soon else None


def _batch_size_set(library):
    return (_leaving_soon(library) or {}).get("batch_size") is not None


def _sliced(library, *earlier):
    """The Leaving Soon batch is cut with new_candidates[:limit]. keep_collections_together groups it without a slice."""
    return _leaving_soon(library) is not None and not library.get("keep_collections_together") and not any(
        (_batch_size_set(library) if name == "batch_size" else library.get(name) is not None) for name in earlier
    )


def _plain_digits(value):
    return isinstance(value, str) and value.isascii() and value.isdigit()


SLICE = "it is used as a slice bound, which raises a TypeError"
KNOWN_BREAKS = (
    Break("last_watched_threshold", "text", "the run raises a TypeError when it compares it with days, on the first watched title"),
    Break("added_at_threshold", "text", "the run raises a TypeError when it compares it with days, on the first title it checks"),
    Break("max_actions_per_run", "text", "the run raises a TypeError when it counts actions",
          lambda lib, v: not (_leaving_soon(lib) and (_batch_size_set(lib) or lib.get("preview_next") is not None))),
    Break("max_actions_per_run", "float", f"with Leaving Soon and no batch_size or preview_next, {SLICE}",
          lambda lib, v: _sliced(lib, "batch_size", "preview_next")),
    Break("preview_next", "text", "the run raises a TypeError when it compares it with a count",
          lambda lib, v: not (_leaving_soon(lib) and _batch_size_set(lib))),
    Break("preview_next", "float", f"with Leaving Soon and no batch_size, {SLICE}",
          lambda lib, v: _sliced(lib, "batch_size")),
    Break("batch_size", "text", "the run raises a TypeError when it cuts the Leaving Soon batch"),
    Break("batch_size", "float", SLICE, lambda lib, v: not lib.get("keep_collections_together")),
    Break("release_years", "text", "the run raises a TypeError when it subtracts it from the current year"),
    Break("mdblist.max_items_per_list", "text", "the list fetch fails with an MdblistError, so the library is skipped on every run"),
    Break("mdblist.max_items_per_list", "float", f"in the list fetch {SLICE}"),
    Break("webhook.timeout", "text", "requests raises a ValueError, so the notification is never sent"),
    Break("radarr.monitored", "text", "the exclusion compares it with == against a boolean, so text never matches and nothing is protected"),
    Break("sonarr.monitored", "text", "the exclusion compares it with == against a boolean, so text never matches and nothing is protected"),
    Break("ssl_verify", "text", "requests reads it as a CA bundle path, so every https call fails with an invalid path",
          lambda lib, v: bool(v)),
    Break("action_delay", "text", "the run raises a TypeError when it waits between actions"),
    Break("email.smtp_port", "text", "smtplib cannot resolve the padded text as a port, so no email is sent",
          lambda lib, v: not _plain_digits(v)),
)

# Fields whose consumer only tests the value for truthiness, so "false" acts as true and 0 as false.
# Each maps to what deleterr does when the value is read as true and as false. Each has a proof in tests/test_validate.py.
WARN_ONLY = {
    "dry_run": ("nothing is deleted", "deleterr deletes for real"),
    "scheduler.enabled": ("deleterr keeps running and cleans up on its schedule", "deleterr runs once and exits"),
    "scheduler.run_on_startup": ("deleterr runs on every restart", "deleterr waits for the first scheduled run"),
    "notifications.enabled": ("notifications are sent", "no notification is sent"),
    "notifications.notify_on_dry_run": ("dry runs send notifications", "dry runs send none"),
    "notifications.include_preview": ("a run that only has a preview still sends a notification", "a run that only has a preview sends none"),
    "notifications.leaving_soon.include_saved_items": ("the Leaving Soon message lists the titles that were saved", "the message leaves them out"),
    "notifications.email.use_tls": ("the email connection starts TLS", "the email connection stays unencrypted"),
    "notifications.email.use_ssl": ("the email connection uses SSL", "the email connection does not use SSL"),
    "notifications.leaving_soon.email.use_tls": ("the Leaving Soon email connection starts TLS", "the Leaving Soon email connection stays unencrypted"),
    "notifications.leaving_soon.email.use_ssl": ("the Leaving Soon email connection uses SSL", "the Leaving Soon email connection does not use SSL"),
    "libraries.allow_empty_watch_history": ("a library whose watch history comes back empty is still processed", "a library whose watch history comes back empty is skipped"),
    "libraries.keep_collections_together": ("a collection is only deleted whole", "collection members are deleted one by one"),
    "libraries.leaving_soon.labels.days_left": ("Leaving Soon items also get a leaving-<N>d countdown label", "Leaving Soon items keep only the configured Leaving Soon label"),
    "libraries.apply_last_watch_threshold_to_collections": ("a title is kept when any title of its collection was watched recently", "each title is judged on its own"),
    "libraries.exclude.seerr.update_status": ("deleted titles are marked as deleted in Seerr", "Seerr is not updated"),
    "libraries.exclude.seerr.include_pending": ("titles with a pending request are protected", "only approved requests protect a title"),
    "libraries.exclude.seerr.protect_unwatched_requesters.enabled": ("titles their requester has not watched are protected", "requesters are not checked"),
    "libraries.leaving_soon.respect_manual_removals": ("a title removed from Leaving Soon in Plex is kept while it still matches", "a removed title can be tagged again later"),
    "libraries.exclude.plex_watchlist": ("titles on a readable Plex watchlist are protected", "Plex watchlists are not checked"),
}

# Numbers the consumer passes on to a library that takes text just as well, such as a port or a query parameter.
TEXT_IS_FINE = ("email.smtp_port", "trakt.max_items_per_list")

EXPECTED = {"bool_type": "true or false", "int_type": "a whole number"}


def _field(loc):
    """The schema path of a field, without list positions: libraries[0].exclude.radarr.monitored becomes libraries.exclude.radarr.monitored."""
    return ".".join(str(part) for part in loc if not isinstance(part, int))


def _ends_with(path, field):
    return path == field or path.endswith("." + field)


def _kind(value):
    if isinstance(value, str):
        return "text"
    return "float" if isinstance(value, float) else None


def _library(settings, loc):
    if len(loc) > 1 and loc[0] == "libraries" and isinstance(loc[1], int):
        library = (settings.get("libraries") or [None] * (loc[1] + 1))[loc[1]]
        return library if isinstance(library, dict) else {}
    return {}


def _known_break(settings, error):
    path, value = _field(error["loc"]), error.get("input")
    return next((
        b for b in KNOWN_BREAKS
        if _ends_with(path, b.field) and b.kind == _kind(value) and b.applies(_library(settings, error["loc"]), value)
    ), None)


def _not_the_type(error, effect):
    return f"expected {EXPECTED.get(error['type'], 'the type the schema expects')}, got {error['input']!r}; {effect}"


def _findings(settings):
    """Split the schema findings into (errors, warnings).

    Every lax error is an error. A strict-only finding, a wrong type the lax schema would convert, is an error
    only when it is a KNOWN_BREAK. It is no finding when the consumer is proven to cope, and a warning otherwise.
    Warnings only exist when nothing else is wrong.
    """
    settings = _normalized(settings)
    lax = _errors(settings, strict=False)
    errors = [Issue("schema", _loc(e["loc"]) or "(root)", e["msg"]) for e in lax]
    errors += [Issue("schema", key.path, key.message()) for key in find_unknown_keys(settings)]
    warnings = []
    lax_locs = {tuple(e["loc"]) for e in lax}
    for e in _errors(settings, strict=True):
        if tuple(e["loc"]) in lax_locs or "input" not in e or not e["loc"]:
            if tuple(e["loc"]) not in lax_locs:
                errors.append(Issue("schema", _loc(e["loc"]) or "(root)", e["msg"]))
            continue
        path, where = _field(e["loc"]), _loc(e["loc"])
        if broken := _known_break(settings, e):
            errors.append(Issue("schema", where, _not_the_type(e, f"{broken.effect}. Write it as {EXPECTED.get(e['type'], 'the right type')} without quotes")))
        elif _plain_digits(e["input"]) and any(_ends_with(path, f) for f in TEXT_IS_FINE):
            continue
        elif path in WARN_ONLY:
            warnings.append(Issue("schema", where, _read_as(e, path)))
        else:
            kind = EXPECTED.get(e["type"], "the type the schema expects")
            warnings.append(Issue("schema", where, f"{_not_the_type(e, f'write it as {kind} to be safe')}"))
    return errors, [] if errors else warnings


def check_schema(settings):
    """Errors only, see _findings."""
    return _findings(settings)[0]


def schema_warnings(settings):
    """Values of the wrong type that startup accepts but reads differently from what was meant."""
    return _findings(settings)[1]


# The field each startup rule is about, by a phrase in its message. {q} is the quoted setting the message names.
RULE_FIELDS = {
    "validate_notifications": [("min_deletions_to_notify", "notifications.min_deletions_to_notify"), ("webhook method", "notifications.webhook.method")],
    "validate_library_connections": [("Sonarr '", "sonarr"), ("Radarr '", "radarr")],
    "validate_disk_size_threshold": [("", "disk_size_threshold")],
    "validate_action_mode": [
        ("Invalid action_mode", "action_mode"),
        ("can only be set", "{q}"),
        ("move.root_folder", "move.root_folder"),
    ],
    "validate_library_root_folder": [("root_folder", "root_folder")],
    "validate_watch_status": [("Invalid watch_status", "watch_status"), ("", "apply_last_watch_threshold_to_collections")],
    "validate_sort_configuration": [("sort field", "sort.field"), ("sort order", "sort.order")],
    "validate_settings_for_instance": [("", "{q}")],
    "validate_justwatch_exclusions": [("mutually exclusive", "exclude.justwatch"), ("'country'", "exclude.justwatch.country"), ("must be a list", "exclude.justwatch.{q}")],
    "validate_inclusions": [
        ("include.radarr.tags", "include.radarr.tags"),
        ("include.sonarr.tags", "include.sonarr.tags"),
        ("Radarr inclusions", "include.radarr"),
        ("Sonarr inclusions", "include.sonarr"),
        ("include.radarr", "include.radarr"),
        ("include.sonarr", "include.sonarr"),
        ("include.plex_labels", "include.plex_labels"),
        ("mapping of rules", "include"),
        ("", "include.plex_labels"),
    ],
    "validate_quality_rules": [
        ("exclude.quality.min_bitrate", "exclude.quality.min_bitrate"),
        ("exclude.quality.max_bitrate", "exclude.quality.max_bitrate"),
        ("exclude.quality.resolutions", "exclude.quality.resolutions"),
        ("exclude.quality.video_codecs", "exclude.quality.video_codecs"),
        ("exclude.quality", "exclude.quality"),
        ("quality.min_bitrate", "quality.min_bitrate"),
        ("quality.max_bitrate", "quality.max_bitrate"),
        ("quality.resolutions", "quality.resolutions"),
        ("quality.video_codecs", "quality.video_codecs"),
        ("min_bitrate cannot be greater", "quality.min_bitrate"),
        ("", "quality"),
    ],
    "validate_seerr_exclusions": [
        ("require a global", "exclude.seerr"), ("Invalid Seerr exclusion mode", "exclude.seerr.mode"),
        ("Invalid Seerr request_status", "exclude.seerr.request_status"), ("must be", "exclude.seerr.{q}"),
    ],
    "validate_leaving_soon": [("", "leaving_soon.duration")],
    "validate_leaving_soon_state_keys": [
        ("need unique 'id'", "id"),
        ("reuse the same 'id'", "id"),
        ("state key", "id"),
        ("would be adopted", "id"),
        ("", "id"),
    ],
    "validate_radarr_exclusions": [("", "exclude.radarr")],
    "validate_sonarr_exclusions": [("Invalid Sonarr status", "exclude.sonarr.status"), ("", "exclude.sonarr")],
}


def _rule_path(base, name, message):
    """The path of the field a rule is about, or the library when the message does not say."""
    for phrase, field in RULE_FIELDS.get(name, ()):
        if phrase in message:
            quoted = re.search(r"'([^']+)'(?= (?:must|can only))", message)
            field = field.replace("{q}", quoted.group(1) if quoted else "")
            return f"{base}.{field}" if base else field
    return base or name.removeprefix("validate_")


# Startup calls .get on these without a null check, so an explicit "section:" with nothing under it crashes it.
NULL_SECTIONS = ("scheduler", "notifications", "trakt", "mdblist", "seerr")


def _null_section_issues(settings):
    return [
        Issue("rules", key, f"{key} is empty, and startup fails on an empty section. Remove it or add its settings")
        for key in NULL_SECTIONS if key in settings and settings[key] is None
    ]


def _scheduler_issues(settings):
    """A schedule or timezone that startup rejects. It uses the scheduler's own parser, without building a scheduler."""
    section = settings.get("scheduler")
    if not isinstance(section, dict) or not section.get("enabled", True):
        return []
    from types import SimpleNamespace
    from unittest.mock import patch

    from app import scheduler

    def parse(timezone):
        config = {**section, "timezone": timezone}
        with patch.object(scheduler.logger, "info"):
            scheduler.DeleterrScheduler._parse_schedule(SimpleNamespace(scheduler_config=config), section.get("schedule", "weekly"))

    try:
        parse("UTC")
    except Exception as err:
        return [Issue("rules", "scheduler.schedule", f"Invalid schedule {section.get('schedule')!r}: {err}")]
    try:
        parse(section.get("timezone", "UTC"))
    except Exception as err:
        return [Issue("rules", "scheduler.timezone", f"Invalid timezone {section.get('timezone')!r}: {err}")]
    return []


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
            issues.append(Issue("rules", _rule_path(path, name, str(err)), str(err)))
        except OverflowError as err:
            duration = (args[0].get("leaving_soon") or {}).get("duration") if args else None
            issues.append(Issue("rules", _rule_path(path, name, ""), f"Invalid leaving_soon duration {duration!r}: too large ({err})"))
        except (KeyError, TypeError, AttributeError) as err:
            issues.append(Issue("rules", path, f"{name} could not read the config: {err!r}"))
    return issues + _null_section_issues(settings) + _scheduler_issues(settings)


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
                lambda client=client, item=item: client(item["name"], item["url"], item["api_key"]).instance.system.get_health(),
            ))

    issues = [issue for path, check in probes if (issue := _probe(path, secrets, check))]
    checked = [path for path, _ in probes]
    if not issues:
        issues += _move_root_folder_issues(settings, secrets)
    return checked, issues


def _move_root_folder_issues(settings, secrets):
    """A move library's root folder must already exist on its Radarr or Sonarr instance."""
    issues = []
    instances = {
        "radarr": {item["name"]: item for item in settings.get("radarr") or []},
        "sonarr": {item["name"]: item for item in settings.get("sonarr") or []},
    }
    clients = {"radarr": DRadarr, "sonarr": DSonarr}
    for index, library in enumerate(settings.get("libraries") or []):
        if library.get("action_mode") != "move":
            continue
        kind = "radarr" if library.get("radarr") else "sonarr"
        name = library.get(kind)
        connection = instances[kind].get(name)
        root = ((library.get("move") or {}).get("root_folder") or "").strip()
        path = f"libraries[{index}].move.root_folder"
        if connection is None or not root:
            continue

        def check(connection=connection, kind=kind, root=root, name=name, library=library):
            folders = clients[kind](connection["name"], connection["url"], connection["api_key"]).get_root_folder() or []
            known = {
                normalize_path(folder.get("path"))
                for folder in folders
                if isinstance(folder, dict) and folder.get("path")
            }
            if normalize_path(root) not in known:
                listed = ", ".join(sorted(known)) or "none"
                raise ValueError(
                    f"move.root_folder '{root}' does not exist in '{name}'. Existing root folders: {listed}."
                )

        if issue := _probe(path, secrets, check):
            issues.append(issue)
    return issues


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
