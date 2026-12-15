# encoding: utf-8
"""JSON report for a dry run (deleterr --dry-run --report-json).

The cleaner records why each title was kept or caught while it evaluates the
rules. The Deleterr run adds what each library would delete. Nothing here
changes a decision, and the report is only built when it is asked for.
"""

import json
import os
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
        """Write the report to a file, or to stdout when target is '-'."""
        text = json.dumps(self.to_dict(), indent=2) + "\n"
        if target == "-":
            sys.stdout.write(text)
        else:
            with open(Path(target).resolve(), "w", encoding="utf-8") as out:
                out.write(text)
