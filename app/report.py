# encoding: utf-8
"""JSON report for a dry run (deleterr --dry-run --report-json).

The cleaner records why each title was kept or caught while it evaluates the
rules. The Deleterr run adds what each library would delete. Nothing here
changes a decision, and the report is only built when it is asked for.
"""

import json
import os
import secrets
import stat
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from app.constants import COLLECTION_GROUP_KEY


def target_problem(target, config_path):
    """Why the report cannot go to this path, or None. '-' means stdout."""
    if target == "-":
        return None
    path = Path(target).resolve()
    config_file = Path(config_path).resolve()
    if path == config_file or config_file.parent in path.parents or (path.exists() and config_file.exists() and path.samefile(config_file)):
        return f"--report-json {target} is the config file or inside its folder, pick another path"
    if path.is_dir():
        return f"--report-json {target} is a folder, give a file path"
    if path.exists():
        if not os.access(path, os.W_OK):
            return f"--report-json {target} is not writable"
        return None
    try:
        with tempfile.TemporaryFile(dir=path.parent):
            pass
    except OSError as err:
        return f"--report-json {target} cannot be written: {err.strerror}"
    return None


def _same_inode(left, right):
    return left.st_dev == right.st_dev and left.st_ino == right.st_ino


def _dir_open_flags():
    """Open a directory for identity checks without needing read permission.

    A searchable but unreadable ancestor (mode 0711) still has to be traversable
    when the report folder sits underneath it.
    """
    flags = os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    if hasattr(os, "O_PATH"):
        return flags | os.O_PATH
    return flags | os.O_RDONLY


def _dir_is_or_under(dir_fd, ancestor):
    """True when the bound directory is ancestor or sits inside it."""
    fd = os.dup(dir_fd)
    try:
        while True:
            current = os.fstat(fd)
            if _same_inode(current, ancestor):
                return True
            parent = os.open("..", _dir_open_flags(), dir_fd=fd)
            try:
                parent_stat = os.fstat(parent)
            except Exception:
                os.close(parent)
                raise
            if _same_inode(parent_stat, current):
                os.close(parent)
                return False
            os.close(fd)
            fd = parent
    finally:
        os.close(fd)


class ReportTarget:
    """A --report-json destination bound to the directory we checked.

    Holds the parent directory open from prepare time until close, so a symlink
    or rename of that folder (or of the final path) between the check and the
    write cannot redirect the report into another file such as the config.
    """

    def __init__(self, target):
        self.target = target
        self._dir_fd = None
        self._name = None
        self._mode = 0o666
        self._preserve_mode = False
        self._bound_path = None
        if target == "-":
            return
        # Resolve once. O_NOFOLLOW refuses a parent that became a symlink after
        # resolve, so a later path walk cannot retarget the bound directory.
        # O_PATH binds a writable searchable folder that this process cannot
        # list, such as mode 0333. Opening that folder read-only would fail
        # even though creating and replacing the report still works.
        resolved = Path(target).resolve()
        self._name = resolved.name
        self._bound_path = resolved
        self._dir_fd = os.open(resolved.parent, _dir_open_flags())
        try:
            existing = os.stat(self._name, dir_fd=self._dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        if existing is not None and stat.S_ISREG(existing.st_mode):
            self._mode = stat.S_IMODE(existing.st_mode)
            self._preserve_mode = True

    def close(self):
        if self._dir_fd is not None:
            os.close(self._dir_fd)
            self._dir_fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def bound_problem(self, target, config_path):
        """Validate the already-bound directory and filename. No second resolve of target."""
        config_file = Path(config_path).resolve()
        # Path check uses the one resolve from bind time, not a fresh walk of target.
        if self._bound_path == config_file or config_file.parent in self._bound_path.parents:
            return f"--report-json {target} is the config file or inside its folder, pick another path"
        config_parent = config_file.parent
        if config_parent.exists() and _dir_is_or_under(self._dir_fd, config_parent.stat()):
            return f"--report-json {target} is the config file or inside its folder, pick another path"
        try:
            entry = os.stat(self._name, dir_fd=self._dir_fd)
        except FileNotFoundError:
            entry = None
        if entry is not None and stat.S_ISDIR(entry.st_mode):
            return f"--report-json {target} is a folder, give a file path"
        if entry is not None and config_file.exists() and _same_inode(entry, config_file.stat()):
            return f"--report-json {target} is the config file or inside its folder, pick another path"
        if entry is not None and not os.access(self._name, os.W_OK, dir_fd=self._dir_fd):
            return f"--report-json {target} is not writable"
        if not self._can_replace():
            return f"--report-json {target} cannot be written: Permission denied"
        if not self._can_replace_existing():
            return f"--report-json {target} cannot be written: Operation not permitted"
        return None

    def _can_replace_existing(self):
        """Sticky directories only let the file or directory owner replace an entry."""
        directory = os.fstat(self._dir_fd)
        if not directory.st_mode & stat.S_ISVTX:
            return True
        try:
            entry = os.stat(self._name, dir_fd=self._dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return True
        euid = os.geteuid()
        return euid == 0 or euid == directory.st_uid or euid == entry.st_uid

    def _can_replace(self):
        tmp_name = f".deleterr_report_{secrets.token_hex(8)}.tmp"
        try:
            fd = os.open(
                tmp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=self._dir_fd,
            )
        except OSError:
            return False
        os.close(fd)
        try:
            os.unlink(tmp_name, dir_fd=self._dir_fd)
        except OSError:
            pass
        return True

    def write_text(self, text):
        if self.target == "-":
            sys.stdout.write(text)
            return
        tmp_name = f".deleterr_report_{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(tmp_name, flags, self._mode, dir_fd=self._dir_fd)
        try:
            if self._preserve_mode:
                os.fchmod(fd, self._mode)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(text)
            # renameat into the bound directory: replaces a final symlink in place
            # and never follows it into another file.
            os.replace(tmp_name, self._name, src_dir_fd=self._dir_fd, dst_dir_fd=self._dir_fd)
        except Exception:
            try:
                os.unlink(tmp_name, dir_fd=self._dir_fd)
            except OSError:
                pass
            raise


def prepare_target(target, config_path):
    """Validate the path and bind it. Returns (ReportTarget, None) or (None, error)."""
    if target == "-":
        return ReportTarget("-"), None
    # Keep the same first-pass messages, then bind once and re-check that bound fd.
    if problem := target_problem(target, config_path):
        return None, problem
    try:
        sink = ReportTarget(target)
    except OSError as err:
        return None, f"--report-json {target} cannot be written: {err.strerror}"
    try:
        problem = sink.bound_problem(target, config_path)
    except OSError as err:
        sink.close()
        return None, f"--report-json {target} cannot be written: {err.strerror}"
    if problem:
        sink.close()
        return None, problem
    return sink, None


def _title(media):
    return {"title": media.get("title"), "year": media.get("year")}


def _size(media):
    return media.get("sizeOnDisk") or (media.get("statistics") or {}).get("sizeOnDisk", 0)


class DryRunReport:
    def __init__(self):
        self.libraries = []
        self.failed_libraries = []
        self._kept = {}  # library name -> {media id: entry}
        self._matched = {}  # library name -> {media id: [conditions]}
        self._notes = {}  # library name -> [text]

    def kept(self, library, media, rule, detail=None):
        """A title the rules left alone, and the rule or exclusion that did it."""
        entry = {
            **_title(media),
            "rule": rule,
            "kind": "exclusion" if rule.startswith("exclude.") else "condition",
        }
        if detail:
            entry["detail"] = detail
        self._kept.setdefault(library, {})[media.get("id")] = entry

    def matched(self, library, media, conditions):
        """The conditions a title satisfied to become a candidate."""
        self._matched.setdefault(library, {})[media.get("id")] = conditions

    def note(self, library, text):
        self._notes.setdefault(library, []).append(text)

    def discard(self, library):
        """Drop what was recorded for a library run that failed."""
        for buffer in (self._kept, self._matched, self._notes):
            buffer.pop(library, None)

    def add_library(self, library, media_type, instance, deleted, preview):
        """Close a library: what it would delete now, and what comes next."""
        name = library.get("name", "Unknown")
        conditions = self._matched.pop(name, {})
        if preview is None:
            self.note(name, "every title on the death row is still waiting for leaving_soon.duration, so no titles were evaluated")

        def entries(items):
            return [
                {**_title(m), "size_bytes": _size(m), "matched": conditions.get(m.get("id"), []),
                 **({"collection": m[COLLECTION_GROUP_KEY]} if m.get(COLLECTION_GROUP_KEY) else {})}
                for m in items or []
            ]

        self.libraries.append({
            "name": name,
            "type": media_type,
            "instance": instance,
            "leaving_soon": bool(library.get("leaving_soon")),
            "would_delete": entries(deleted),
            "next_up": entries(preview),
            "kept": list(self._kept.pop(name, {}).values()),
            "notes": self._notes.pop(name, []),
        })

    def failures(self, failures):
        self.failed_libraries = [{"name": name, "message": message} for name, message in failures]

    def to_dict(self):
        return {
            "dry_run": True,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "libraries": self.libraries,
            "failed_libraries": self.failed_libraries,
        }

    def write(self, target):
        """Write the report to a file, or to stdout when target is '-'.

        Prefer a ReportTarget from prepare_target() so the write stays bound to
        the directory checked before the scan. A plain path string still works:
        it is bound for the duration of this call.
        """
        text = json.dumps(self.to_dict(), indent=2) + "\n"
        if isinstance(target, ReportTarget):
            target.write_text(text)
            return
        with ReportTarget(target) as bound:
            bound.write_text(text)
