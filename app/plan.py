# encoding: utf-8
"""Load and check a dry-run plan before --apply touches anything.

A plan is the JSON written by `deleterr --dry-run --report-json`. Apply matches
each library and title against the current config, then the cleaner re-evaluates
every planned item. Nothing outside the plan is deleted or moved.
"""

import json
from pathlib import Path

from app.report import PLAN_VERSION

_ID_FIELDS = (("tmdb_id", "tmdbId"), ("tvdb_id", "tvdbId"), ("imdb_id", "imdbId"))


class PlanError(Exception):
    """The plan cannot be applied. The caller must delete nothing."""


def load_plan(path):
    """Read a plan file. Raises PlanError when it is missing, unreadable or not JSON."""
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError as err:
        raise PlanError(f"--apply {path} does not exist") from err
    except OSError as err:
        raise PlanError(f"--apply {path} cannot be read: {err.strerror}") from err
    try:
        data = json.loads(text)
    except json.JSONDecodeError as err:
        raise PlanError(f"--apply {path} is not valid JSON") from err
    if not isinstance(data, dict):
        raise PlanError(f"--apply {path} is not a plan object")
    version = data.get("plan_version")
    if version != PLAN_VERSION:
        raise PlanError(
            f"--apply {path} has unsupported or missing plan_version {version!r}, expected {PLAN_VERSION}"
        )
    if not isinstance(data.get("libraries"), list):
        raise PlanError(f"--apply {path} is missing a libraries list")
    return data


def _library_type(library):
    return "movie" if library.get("radarr") else "show"


def _library_instance(library):
    return library.get("radarr") or library.get("sonarr")


def _library_action_mode(library):
    return library.get("action_mode") or "delete"


def _plan_items(entry, key):
    items = entry.get(key) or []
    if not isinstance(items, list):
        raise PlanError(f"plan library '{entry.get('name')}' has a malformed {key} list")
    checked = []
    for item in items:
        if not isinstance(item, dict):
            raise PlanError(f"plan library '{entry.get('name')}' has a malformed {key} entry")
        arr_id = item.get("arr_id")
        if isinstance(arr_id, bool) or not isinstance(arr_id, int) or arr_id <= 0:
            raise PlanError(
                f"plan library '{entry.get('name')}' has a {key} entry with an invalid arr_id"
            )
        checked.append(item)
    return checked


def match_plan(plan, settings):
    """Bind each plan library to the current config. Raises PlanError on any mismatch."""
    config_libraries = settings.get("libraries") or []
    matched = []
    seen = set()
    for entry in plan.get("libraries") or []:
        if not isinstance(entry, dict) or not entry.get("name"):
            raise PlanError("plan library is missing a name")
        name = entry["name"]
        candidates = [lib for lib in config_libraries if lib.get("name") == name]
        if entry.get("id"):
            candidates = [lib for lib in candidates if lib.get("id") == entry["id"]]
        if not candidates:
            label = f"{name} (id {entry['id']})" if entry.get("id") else name
            raise PlanError(f"plan library '{label}' is not in the current config")
        if len(candidates) > 1:
            raise PlanError(
                f"plan library '{name}' matches more than one config library, set a unique library id"
            )
        library = candidates[0]
        key = (library.get("name"), library.get("id"))
        if key in seen:
            raise PlanError(f"plan lists library '{name}' more than once")
        seen.add(key)

        expected_type = _library_type(library)
        expected_instance = _library_instance(library)
        expected_mode = _library_action_mode(library)
        if entry.get("type") != expected_type:
            raise PlanError(
                f"plan library '{name}' has type {entry.get('type')!r}, config has {expected_type!r}"
            )
        if entry.get("instance") != expected_instance:
            raise PlanError(
                f"plan library '{name}' has instance {entry.get('instance')!r}, "
                f"config has {expected_instance!r}"
            )
        if entry.get("action_mode") != expected_mode:
            raise PlanError(
                f"plan library '{name}' has action_mode {entry.get('action_mode')!r}, "
                f"config has {expected_mode!r}"
            )

        would_delete = _plan_items(entry, "would_delete")
        would_move = _plan_items(entry, "would_move")
        if expected_mode != "move" and would_move:
            raise PlanError(
                f"plan library '{name}' lists moves, but action_mode is {expected_mode!r}"
            )
        if expected_mode == "move" and would_delete:
            move = library.get("move") or {}
            if move.get("last_watched_threshold") is None and move.get("added_at_threshold") is None:
                raise PlanError(
                    f"plan library '{name}' lists deletions, but action_mode is 'move' "
                    "and no archive delete stage is configured"
                )
        matched.append((entry, library, would_delete, would_move))
    return ApplyPlan(plan, matched)


def ids_match(planned, media):
    """True when arr_id matches and any shared external id agrees."""
    if planned.get("arr_id") != media.get("id"):
        return False
    for plan_key, media_key in _ID_FIELDS:
        planned_id = planned.get(plan_key)
        media_id = media.get(media_key)
        if planned_id is not None and media_id is not None and str(planned_id) != str(media_id):
            return False
    return True


class ApplyPlan:
    """The planned actions for one --apply run, plus skip reasons found while evaluating."""

    def __init__(self, document, matched):
        self.document = document
        self.matched = matched
        self._by_name = {}
        for entry, library, would_delete, would_move in matched:
            self._by_name.setdefault(library.get("name"), []).append(
                (entry, library, would_delete, would_move)
            )
        self.skip_notes = {}
        self.applied = []
        self.skipped = []
        self.failures = []

    def _rows_for(self, library):
        name = library.get("name", "Unknown")
        rows = self._by_name.get(name) or []
        wanted_id = library.get("_parent_id", library.get("id"))
        if library.get("_archive_stage") and wanted_id is None and len(rows) == 1:
            return rows[0]
        matched = []
        for entry, config_library, would_delete, would_move in rows:
            row_id = entry.get("id") or config_library.get("id")
            if row_id:
                if wanted_id == row_id:
                    matched.append((entry, config_library, would_delete, would_move))
            elif wanted_id is None:
                matched.append((entry, config_library, would_delete, would_move))
        if len(matched) == 1:
            return matched[0]
        if len(rows) == 1 and not (rows[0][0].get("id") or rows[0][1].get("id")) and wanted_id is None:
            return rows[0]
        return None

    def has_library(self, library):
        return self._rows_for(library) is not None

    def planned_items(self, library, action):
        rows = self._rows_for(library)
        if rows is None:
            return []
        _entry, _library, would_delete, would_move = rows
        return would_move if action == "move" else would_delete

    def allows(self, library, media, action):
        for planned in self.planned_items(library, action):
            if ids_match(planned, media):
                return True
            if planned.get("arr_id") == media.get("id"):
                self.note_skip(library, media, "identifiers do not match the current item")
                return False
        return False

    def note_skip(self, library, media, reason):
        key = (library.get("name", "Unknown"), media.get("id"))
        self.skip_notes.setdefault(key, reason)

    def record_applied(self, library, media, action):
        self.applied.append({
            "library": library.get("name", "Unknown"),
            "title": media.get("title"),
            "year": media.get("year"),
            "arr_id": media.get("id"),
            "action": action,
        })

    def note_failure(self, library, media, reason):
        self.failures.append({
            "library": library.get("name", "Unknown"),
            "title": media.get("title"),
            "year": media.get("year"),
            "arr_id": media.get("id"),
            "reason": reason,
        })

    def record_skipped(self, library, planned, reason):
        self.skipped.append({
            "library": library.get("name", "Unknown"),
            "title": planned.get("title"),
            "year": planned.get("year"),
            "arr_id": planned.get("arr_id"),
            "reason": reason,
        })

    def consume(self, path):
        """Remove the plan file after a successful real apply. A symlink is unlinked, not followed."""
        Path(path).unlink()
