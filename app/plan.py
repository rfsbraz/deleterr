# encoding: utf-8
"""Load and check a dry-run plan before --apply touches anything.

A plan is the JSON written by `deleterr --dry-run --report-json`. Apply matches
each library and title against the current config, then the cleaner re-evaluates
every planned item. Nothing outside the plan is deleted or moved.
"""

import json
import os
import secrets
import stat
from pathlib import Path

from app.report import PLAN_VERSION

_ID_FIELDS = (("tmdb_id", "tmdbId"), ("tvdb_id", "tvdbId"), ("imdb_id", "imdbId"))
# A dry-run report is a list of titles, not a media file. Cap the read so a
# replaced or hostile path cannot pull an unbounded file into memory.
MAX_PLAN_BYTES = 8 * 1024 * 1024


class PlanError(Exception):
    """The plan cannot be applied. The caller must delete nothing."""


def _positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _plan_version_ok(value):
    return isinstance(value, int) and not isinstance(value, bool) and value == PLAN_VERSION


class LoadedPlan:
    """A plan document plus the inode that was read, so consume cannot unlink a replacement."""

    def __init__(self, path, document, dir_fd, name, dev, ino):
        self.path = path
        self.document = document
        self._dir_fd = dir_fd
        self._name = name
        self._dev = dev
        self._ino = ino

    def close(self):
        if self._dir_fd is not None:
            os.close(self._dir_fd)
            self._dir_fd = None

    def consume(self):
        """Unlink the plan only when the directory entry is still the file that was read.

        The name is moved aside first so a replacement that appears after the
        identity check cannot be deleted with the original.
        """
        if self._dir_fd is None:
            raise PlanError(f"--apply {self.path} is no longer open")
        quarantine = f".{self._name}.deleterr-consume-{os.getpid()}-{secrets.token_hex(8)}"
        try:
            os.rename(
                self._name, quarantine,
                src_dir_fd=self._dir_fd, dst_dir_fd=self._dir_fd,
            )
        except FileNotFoundError as err:
            raise PlanError(
                f"--apply {self.path} was removed before it could be deleted"
            ) from err
        except OSError as err:
            raise PlanError(
                f"--apply {self.path} cannot be checked before deletion: {err.strerror}"
            ) from err
        try:
            named = os.stat(quarantine, dir_fd=self._dir_fd, follow_symlinks=False)
        except OSError as err:
            self._restore_quarantine(quarantine)
            raise PlanError(
                f"--apply {self.path} cannot be checked before deletion: {err.strerror}"
            ) from err
        if (
            not stat.S_ISREG(named.st_mode)
            or named.st_dev != self._dev
            or named.st_ino != self._ino
        ):
            restored = self._restore_quarantine(quarantine)
            if restored:
                raise PlanError(
                    f"--apply {self.path} was replaced after it was read; the replacement was left in place"
                )
            raise PlanError(
                f"--apply {self.path} was replaced after it was read; "
                f"the replacement was left at {quarantine}"
            )
        try:
            os.unlink(quarantine, dir_fd=self._dir_fd)
        except OSError as err:
            raise PlanError(
                f"--apply {self.path} cannot be deleted: {err.strerror}"
            ) from err

    def _restore_quarantine(self, quarantine):
        """Put a mismatched directory entry back when the original name is free."""
        try:
            os.stat(self._name, dir_fd=self._dir_fd, follow_symlinks=False)
            return False
        except FileNotFoundError:
            pass
        except OSError:
            return False
        try:
            os.link(
                quarantine, self._name,
                src_dir_fd=self._dir_fd, dst_dir_fd=self._dir_fd,
                follow_symlinks=False,
            )
        except OSError:
            return False
        try:
            os.unlink(quarantine, dir_fd=self._dir_fd)
        except OSError:
            return False
        return True


def load_plan(path):
    """Read a plan file without following a symlink. Raises PlanError on any unsafe or invalid file."""
    target = Path(path)
    parent = target.parent if str(target.parent) else Path(".")
    name = target.name
    if not name or name in (".", ".."):
        raise PlanError(f"--apply {path} is not a plan file")

    dir_fd = None
    fd = None
    try:
        try:
            resolved_parent = parent.resolve()
            dir_fd = os.open(resolved_parent, os.O_DIRECTORY | os.O_CLOEXEC)
        except FileNotFoundError as err:
            raise PlanError(f"--apply {path} does not exist") from err
        except OSError as err:
            raise PlanError(f"--apply {path} cannot be read: {err.strerror}") from err

        flags = os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(name, flags, dir_fd=dir_fd)
        except FileNotFoundError as err:
            raise PlanError(f"--apply {path} does not exist") from err
        except OSError as err:
            raise PlanError(f"--apply {path} cannot be read: {err.strerror}") from err

        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PlanError(f"--apply {path} is not a regular file")
        if info.st_size > MAX_PLAN_BYTES:
            raise PlanError(f"--apply {path} is larger than {MAX_PLAN_BYTES} bytes")

        chunks = []
        remaining = MAX_PLAN_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > MAX_PLAN_BYTES:
            raise PlanError(f"--apply {path} is larger than {MAX_PLAN_BYTES} bytes")

        named = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if named.st_dev != info.st_dev or named.st_ino != info.st_ino or not stat.S_ISREG(named.st_mode):
            raise PlanError(f"--apply {path} changed while it was being read")

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as err:
            raise PlanError(f"--apply {path} is not valid JSON") from err
        try:
            data = json.loads(text)
        except json.JSONDecodeError as err:
            raise PlanError(f"--apply {path} is not valid JSON") from err
        if not isinstance(data, dict):
            raise PlanError(f"--apply {path} is not a plan object")
        version = data.get("plan_version")
        if not _plan_version_ok(version):
            raise PlanError(
                f"--apply {path} has unsupported or missing plan_version {version!r}, expected {PLAN_VERSION}"
            )
        if not isinstance(data.get("libraries"), list):
            raise PlanError(f"--apply {path} is missing a libraries list")

        loaded = LoadedPlan(str(path), data, dir_fd, name, info.st_dev, info.st_ino)
        dir_fd = None
        return loaded
    finally:
        if fd is not None:
            os.close(fd)
        if dir_fd is not None:
            os.close(dir_fd)


def _library_type(library):
    return "movie" if library.get("radarr") else "show"


def _library_instance(library):
    return library.get("radarr") or library.get("sonarr")


def _library_action_mode(library):
    return library.get("action_mode") or "delete"


def _plan_items(entry, key):
    if key not in entry or entry.get(key) is None:
        items = []
    else:
        items = entry.get(key)
    if not isinstance(items, list):
        raise PlanError(f"plan library '{entry.get('name')}' has a malformed {key} list")
    checked = []
    for item in items:
        if not isinstance(item, dict):
            raise PlanError(f"plan library '{entry.get('name')}' has a malformed {key} entry")
        if not _positive_int(item.get("arr_id")):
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


def library_note_key(library, arr_id):
    """Identify a title inside one library, including same-name siblings."""
    return (
        library.get("name", "Unknown"),
        library.get("_parent_id", library.get("id")),
        arr_id,
    )


def ids_match(planned, media):
    """True when arr_id matches and every planned external id is present and equal."""
    if not _positive_int(planned.get("arr_id")) or planned.get("arr_id") != media.get("id"):
        return False
    for plan_key, media_key in _ID_FIELDS:
        planned_id = planned.get(plan_key)
        if planned_id is None:
            continue
        media_id = media.get(media_key)
        if media_id is None or str(planned_id) != str(media_id):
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
        self.deferred = []
        self.source = None

    def _rows_for(self, library):
        name = library.get("name", "Unknown")
        rows = self._by_name.get(name) or []
        wanted_id = library.get("_parent_id", library.get("id"))
        if library.get("_archive_stage") and wanted_id is None and len(rows) == 1:
            return rows[0]
        matched = []
        for entry, config_library, would_delete, would_move in rows:
            if entry.get("id"):
                if wanted_id == entry.get("id"):
                    matched.append((entry, config_library, would_delete, would_move))
            elif wanted_id is None or wanted_id == config_library.get("id"):
                matched.append((entry, config_library, would_delete, would_move))
        if len(matched) == 1:
            return matched[0]
        if len(rows) == 1 and not rows[0][0].get("id") and wanted_id is None:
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
        key = library_note_key(library, media.get("id"))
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
            "library_id": library.get("_parent_id", library.get("id")),
            "title": media.get("title"),
            "year": media.get("year"),
            "arr_id": media.get("id"),
            "reason": reason,
        })

    def note_deferred(self, library, media, reason):
        """Remember a planned title the current run limit left unacted."""
        library_id = library.get("_parent_id", library.get("id"))
        if any(
            item.get("library") == library.get("name", "Unknown")
            and item.get("library_id") == library_id
            and item.get("arr_id") == media.get("id")
            for item in self.deferred
        ):
            return
        self.deferred.append({
            "library": library.get("name", "Unknown"),
            "library_id": library.get("_parent_id", library.get("id")),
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

    def consume(self, path=None):
        """Remove the plan file that was read. A replacement is left in place."""
        if self.source is None:
            raise PlanError("plan file identity was not retained")
        self.source.consume()
