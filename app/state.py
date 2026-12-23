# encoding: utf-8
"""State persistence for tracking when items were tagged to leaving soon."""

import json
import os
import shutil
import tempfile
from datetime import datetime

from app import logger

STATE_FILE = "/config/.deleterr_state.json"
STATE_VERSION = 2

# One function per old version, upgrading its state dict to the next version. Bumping
# STATE_VERSION needs an entry here, or old files are set aside and timers restart.


def _migrate_v1_to_v2(data: dict) -> dict:
    """Preserve leaving-soon timers when moving from library-name to per-rule keys.

    Version 1 stored timers under the Plex library name. Version 2 keeps those
    entries intact so single-rule configs keep working with the same keys, and
    multi-rule configs adopt their own items into disambiguated keys at runtime.
    """
    leaving_soon = data.get("leaving_soon")
    if leaving_soon is None:
        data["leaving_soon"] = {}
    elif not isinstance(leaving_soon, dict):
        raise ValueError("leaving_soon must be a mapping")
    return data


MIGRATIONS = {
    1: _migrate_v1_to_v2,
}


def _explicit_id(library: dict) -> str | None:
    value = library.get("id")
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _rule_fingerprint(library: dict) -> str:
    """Build a stable disambiguator for a library rule that shares a Plex name."""
    name = library.get("name", "Unknown")
    if library.get("radarr"):
        return f"{name}::radarr={library['radarr']}"
    if library.get("sonarr"):
        series_type = library.get("series_type") or "standard"
        return f"{name}::sonarr={library['sonarr']}::series_type={series_type}"
    return name


def _leaving_soon_peers(library: dict, libraries: list) -> list:
    name = library.get("name", "Unknown")
    return [
        lib
        for lib in libraries
        if lib.get("name") == name
        and lib.get("leaving_soon")
        and not lib.get("_archive_stage")
    ]


def leaving_soon_state_key(library: dict, libraries: list | None = None) -> str:
    """Return the leaving-soon state bucket key for a library rule.

    Single-rule-per-library configs keep using the Plex library name (same as
    STATE_VERSION 1). When multiple leaving_soon rules target the same Plex
    library, each rule needs a unique key: an explicit ``id``, or a fingerprint
    from the Radarr/Sonarr instance and series_type. Rules that would still
    collide must set unique ``id`` values (validated at startup).
    """
    explicit = _explicit_id(library)
    if explicit is not None:
        return explicit

    name = library.get("name", "Unknown")
    if libraries is None:
        return name

    peers = _leaving_soon_peers(library, libraries)
    if len(peers) <= 1:
        return name

    return _rule_fingerprint(library)


def previous_leaving_soon_state_keys(library: dict, libraries: list | None = None) -> list[str]:
    """Keys this rule may have used before that can still hold its timers.

    Used when a sibling is removed (fingerprint → library name), an explicit
    ``id`` is added (name/fingerprint → id), or a sole rule keeps an ``id``.

    The bare Plex library name is only auto-migrated for sole rules. Multi-rule
    upgrades claim unassigned v1 timers selectively after candidate matching so
    overlapping same-instance rules do not steal each other's items.
    """
    libs = libraries if libraries is not None else [library]
    candidates = _unfiltered_previous_leaving_soon_state_keys(library, libs)
    # A previous key that more than one current rule would adopt is ambiguous.
    # Leave it unclaimed so the first rule to run cannot swallow another rule's timers.
    claimants = _previous_key_claimants(libs)
    return [key for key in candidates if len(claimants.get(key, [])) <= 1]


def _previous_key_claimants(libraries: list) -> dict[str, list]:
    """Map each adoptable previous key to the leaving-soon rules that would claim it."""
    claims = {}
    for lib in libraries:
        if not isinstance(lib, dict) or not lib.get("leaving_soon"):
            continue
        # Call the unfiltered candidate list. previous_leaving_soon_state_keys
        # drops ambiguous keys, which would hide the collision.
        for key in _unfiltered_previous_leaving_soon_state_keys(lib, libraries):
            claims.setdefault(key, []).append(lib)
    return claims


def _unfiltered_previous_leaving_soon_state_keys(
    library: dict, libraries: list | None = None
) -> list[str]:
    libs = libraries if libraries is not None else [library]
    current = leaving_soon_state_key(library, libs)
    name = library.get("name", "Unknown")
    fingerprint = _rule_fingerprint(library)
    peers = _leaving_soon_peers(library, libs)
    in_use = {
        leaving_soon_state_key(lib, libs)
        for lib in libs
        if isinstance(lib, dict) and lib.get("leaving_soon")
    }
    candidates = []
    if fingerprint != current and fingerprint not in in_use:
        candidates.append(fingerprint)
    if name != current and len(peers) <= 1 and name not in in_use:
        candidates.append(name)
    return candidates


def find_leaving_soon_state_key_collisions(libraries: list) -> list[str]:
    """Return human-readable errors for colliding or ambiguous state keys."""
    errors = []
    leaving_soon_libs = [
        (index, lib)
        for index, lib in enumerate(libraries)
        if isinstance(lib, dict) and lib.get("leaving_soon")
    ]
    if not leaving_soon_libs:
        return errors

    # Same-library peers with identical fingerprints need unique ids.
    # Generated archive-delete stages inherit the parent fingerprint and already
    # receive their own id, so they are not user rules that still need one.
    by_name = {}
    for index, lib in leaving_soon_libs:
        if lib.get("_archive_stage"):
            continue
        by_name.setdefault(lib.get("name", "Unknown"), []).append((index, lib))

    for name, peers in by_name.items():
        if len(peers) <= 1:
            continue
        by_fingerprint = {}
        for index, lib in peers:
            by_fingerprint.setdefault(_rule_fingerprint(lib), []).append((index, lib))
        for fingerprint, group in by_fingerprint.items():
            if len(group) <= 1:
                continue
            missing_ids = [
                index for index, lib in group if _explicit_id(lib) is None
            ]
            if missing_ids:
                indexes = ", ".join(f"libraries[{i}]" for i in missing_ids)
                errors.append(
                    f"Multiple leaving_soon rules for Plex library '{name}' share the "
                    f"same instance/series_type and need unique 'id' values ({indexes})"
                )
            ids = [_explicit_id(lib) for _, lib in group]
            if ids and len(set(ids)) < len(ids):
                errors.append(
                    f"Multiple leaving_soon rules for Plex library '{name}' reuse the "
                    f"same 'id' ({fingerprint})"
                )

    # Effective keys must be unique across the whole config.
    seen = {}
    for index, lib in leaving_soon_libs:
        try:
            key = leaving_soon_state_key(lib, libraries)
        except Exception:
            continue
        if key in seen:
            errors.append(
                f"Leaving Soon state key '{key}' is used by both libraries[{seen[key]}] "
                f"and libraries[{index}]; set unique 'id' values so timers stay isolated"
            )
        else:
            seen[key] = index

    return errors


def find_ambiguous_leaving_soon_migrations(
    libraries: list, leaving_soon_state: dict | None = None
) -> list[str]:
    """Reject previous-key adoption when more than one rule would claim a live bucket.

    Example: one HD rule stored timers under ``Movies::radarr=HD``. After a
    second HD rule is added and both receive unique ids, both would adopt that
    fingerprint. Whichever runs first would take every timer.
    """
    if not leaving_soon_state:
        return []
    errors = []
    for key, claimants in _previous_key_claimants(libraries).items():
        if len(claimants) <= 1:
            continue
        bucket = leaving_soon_state.get(key) or {}
        if not bucket:
            continue
        errors.append(
            f"Leaving Soon timers under '{key}' would be adopted by {len(claimants)} "
            f"rules. Move those timers to exactly one rule's state key and remove "
            f"'{key}' before starting, so a shorter rule cannot inherit them"
        )
    return errors


class StateManager:
    """Manages persistent state for leaving soon tagged timestamps.

    State file format (version 2):
    {
        "version": 2,
        "leaving_soon": {
            "Movies": {
                "12345": "2026-03-01T13:27:49",
                "12346": "2026-03-01T13:27:49"
            },
            "TV Shows::sonarr=Sonarr::series_type=daily": {
                "999": "2026-03-01T13:27:49"
            }
        }
    }

    Keys are per library rule. A single rule for a Plex library still uses the
    library name. Multiple rules for the same library use disambiguated keys.
    """

    def __init__(self, state_file=STATE_FILE):
        self._state_file = state_file
        self._backup_file = state_file + ".bak"
        self._rejected = []
        self._memory = None

    def begin_memory_session(self):
        """Keep subsequent reads and writes in memory so a dry run can share
        adopted timers across sibling rules without touching the state file."""
        if self._memory is None:
            self._memory = self.load()

    def load(self) -> dict:
        """Load state from file, falling back to the backup, then to empty state.

        Old versions are migrated. Loading never changes files on disk (dry runs
        read state too). A file that could not be used is copied aside by the next
        save, before it is replaced.
        """
        if self._memory is not None:
            return self._memory
        rejected = []
        for path in (self._state_file, self._backup_file):
            try:
                data = self._read(path)
            except FileNotFoundError:
                continue
            except (ValueError, OSError) as e:
                logger.warning("Failed to read state file '%s': %s", path, e)
                rejected.append(path)
                continue
            self._rejected = rejected
            if path == self._backup_file:
                logger.warning("Recovered state from backup '%s'", path)
            return data
        self._rejected = rejected
        if rejected:
            logger.error(
                "State file '%s' could not be used and was reset; leaving soon timers "
                "restart and notifications may be sent again. The unreadable file is "
                "kept as '<name>.reset-<date>' on the next save.",
                self._state_file,
            )
        return self._empty_state()

    def _read(self, path: str) -> dict:
        """Read and migrate one state file. Raises ValueError if it cannot be used."""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("version"), int):
            raise ValueError("unexpected format")
        version = data["version"]
        if version > STATE_VERSION:
            raise ValueError(f"version {version} is newer than {STATE_VERSION}")
        while version < STATE_VERSION:
            if version not in MIGRATIONS:
                raise ValueError(f"no migration from version {version}")
            data = MIGRATIONS[version](data)
            version += 1
            data["version"] = version
        return data

    def save(self, state: dict):
        """Atomically save state to file and to its backup (write to temp, then rename)."""
        if self._memory is not None:
            self._memory = state
            return
        try:
            self._keep_rejected()
            self._write(self._state_file, state)
            self._write(self._backup_file, state)
        except OSError as e:
            logger.error("Failed to save state file '%s': %s", self._state_file, e)

    def _keep_rejected(self):
        """Copy files the last load could not use aside, before they are replaced."""
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        for path in self._rejected:
            if os.path.exists(path):
                kept = f"{path}.reset-{stamp}"
                shutil.copy2(path, kept)
                logger.warning("Kept unreadable state file as '%s'", kept)
        self._rejected = []

    def _write(self, path: str, state: dict):
        fd, tmp_path = tempfile.mkstemp(
            dir=os.path.dirname(path), prefix=".deleterr_state_", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
            os.replace(tmp_path, path)
        except Exception:
            # Clean up temp file on failure
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def get_archive_moves(self) -> dict:
        """Outstanding archive moves that have not yet been reported and scanned."""
        moves = self.load().get("archive_moves") or {}
        return dict(moves) if isinstance(moves, dict) else {}

    def remember_archive_move(self, key: str, payload: dict):
        """Record a move that Radarr or Sonarr has started."""
        state = self.load()
        moves = state.setdefault("archive_moves", {})
        if not isinstance(moves, dict):
            moves = {}
            state["archive_moves"] = moves
        moves[key] = payload
        self.save(state)

    def forget_archive_move(self, key: str):
        """Drop a move after it has been reported and Plex has been asked to scan."""
        state = self.load()
        moves = state.get("archive_moves")
        if not isinstance(moves, dict) or key not in moves:
            return
        moves.pop(key, None)
        if not moves:
            state.pop("archive_moves", None)
        self.save(state)

    def get_tagged_dates(self, state_key: str) -> dict:
        """Get {rating_key: iso_timestamp} for a rule's state bucket.

        Args:
            state_key: Per-rule leaving-soon state key (often the Plex library name).

        Returns:
            Dict mapping rating key (str) to ISO timestamp string.
        """
        state = self.load()
        return dict(state.get("leaving_soon", {}).get(state_key, {}))

    def set_tagged_dates(self, state_key: str, items: dict):
        """Set tagged dates for a rule, merging with existing entries.

        Args:
            state_key: Per-rule leaving-soon state key (often the Plex library name).
            items: Dict mapping rating key (str) to ISO timestamp string.
                   New keys are added; existing keys are NOT overwritten
                   (preserves the original tagged date).
        """
        state = self.load()
        leaving_soon = state.setdefault("leaving_soon", {})
        existing = leaving_soon.setdefault(state_key, {})

        for key, ts in items.items():
            key_str = str(key)
            if key_str not in existing:
                existing[key_str] = ts

        self.save(state)

    def remove_items(self, state_key: str, rating_keys: list):
        """Remove items from state (e.g., after deletion).

        Args:
            state_key: Per-rule leaving-soon state key (often the Plex library name).
            rating_keys: List of rating keys to remove
        """
        if not rating_keys:
            return

        state = self.load()
        library_data = state.get("leaving_soon", {}).get(state_key, {})
        if not library_data:
            return

        for key in rating_keys:
            library_data.pop(str(key), None)

        # Clean up empty library entries
        if not library_data:
            state.get("leaving_soon", {}).pop(state_key, None)

        self.save(state)

    def get_manual_removals(self, state_key: str) -> set[str]:
        """Rating keys this rule recorded after a manual Leaving Soon removal."""
        state = self.load()
        bucket = state.get("leaving_soon_removals", {}).get(state_key, [])
        if isinstance(bucket, dict):
            return {str(key) for key in bucket}
        if isinstance(bucket, list):
            return {str(key) for key in bucket}
        return set()

    def set_manual_removals(self, state_key: str, rating_keys: set[str], persist: bool = True):
        """Replace this rule's remembered manual removals.

        ``persist`` False skips the write. Dry runs that started a memory
        session still pass persist True, and those writes stay in memory.
        """
        if not persist:
            return
        state = self.load()
        removals = state.setdefault("leaving_soon_removals", {})
        keys = sorted({str(key) for key in rating_keys})
        if keys:
            removals[state_key] = keys
        else:
            removals.pop(state_key, None)
            if not removals:
                state.pop("leaving_soon_removals", None)
        self.save(state)

    def adopt_manual_removals(
        self,
        state_key: str,
        previous_keys: list[str] | None = None,
        persist: bool = True,
    ) -> set[str]:
        """Move remembered removals from previous state keys into ``state_key``.

        The move is one load and one save, so a failed write cannot drop the
        keep from both the old key and the new key.
        """
        state = self.load()
        removals = state.get("leaving_soon_removals", {})
        if not isinstance(removals, dict):
            removals = {}

        def _keys(bucket):
            if isinstance(bucket, dict):
                return {str(key) for key in bucket}
            if isinstance(bucket, list):
                return {str(key) for key in bucket}
            return set()

        remembered = _keys(removals.get(state_key, []))
        moved = False
        for source_key in previous_keys or []:
            if not source_key or source_key == state_key:
                continue
            source = _keys(removals.get(source_key, []))
            if not source:
                continue
            remembered |= source
            removals.pop(source_key, None)
            moved = True
        if not persist:
            return remembered
        if remembered:
            removals[state_key] = sorted(remembered)
        else:
            removals.pop(state_key, None)
        if removals:
            state["leaving_soon_removals"] = removals
        else:
            state.pop("leaving_soon_removals", None)
        if moved or remembered:
            self.save(state)
        return remembered

    def transfer_manual_removals(
        self,
        dest_key: str,
        source_key: str,
        rating_keys: set[str],
        persist: bool = True,
    ):
        """Move specific removal keys from ``source_key`` to ``dest_key`` in one save."""
        if not persist or not dest_key or dest_key == source_key:
            return
        keys = {str(key) for key in rating_keys}
        if not keys:
            return
        state = self.load()
        removals = state.setdefault("leaving_soon_removals", {})
        source = removals.get(source_key, [])
        if isinstance(source, dict):
            source_keys = {str(key) for key in source}
        elif isinstance(source, list):
            source_keys = {str(key) for key in source}
        else:
            source_keys = set()
        dest = removals.get(dest_key, [])
        if isinstance(dest, dict):
            dest_keys = {str(key) for key in dest}
        elif isinstance(dest, list):
            dest_keys = {str(key) for key in dest}
        else:
            dest_keys = set()
        moved = source_keys & keys
        if not moved:
            return
        source_keys -= moved
        dest_keys |= moved
        if source_keys:
            removals[source_key] = sorted(source_keys)
        else:
            removals.pop(source_key, None)
        if dest_keys:
            removals[dest_key] = sorted(dest_keys)
        else:
            removals.pop(dest_key, None)
        if not removals:
            state.pop("leaving_soon_removals", None)
        self.save(state)

    def cleanup_library(self, state_key: str, active_rating_keys: set):
        """Remove stale entries that are no longer in any collection.

        Args:
            state_key: Per-rule leaving-soon state key (often the Plex library name).
            active_rating_keys: Set of rating keys that are currently tagged.
                                Any keys not in this set will be removed.
        """
        state = self.load()
        library_data = state.get("leaving_soon", {}).get(state_key, {})
        if not library_data:
            return

        active_str_keys = {str(k) for k in active_rating_keys}
        stale_keys = [k for k in library_data if k not in active_str_keys]

        if stale_keys:
            for key in stale_keys:
                del library_data[key]
            if not library_data:
                state.get("leaving_soon", {}).pop(state_key, None)
            self.save(state)
            logger.debug(
                "Cleaned up %d stale entries from state for '%s'",
                len(stale_keys),
                state_key,
            )

    def adopt_legacy_entries(
        self,
        state_key: str,
        source_key: str,
        own_rating_keys: set | None = None,
        persist: bool = True,
    ) -> dict:
        """Move timers from ``source_key`` into ``state_key``.

        Used for v1 library-name buckets, previous fingerprints after a sibling
        is removed, and explicit ``id`` migrations. When ``own_rating_keys`` is
        set, only those keys are claimed; otherwise the whole source bucket moves.

        When ``persist`` is False (dry run), nothing is written; the returned
        mapping is what would be adopted so callers can simulate duration checks.

        Returns the adopted {rating_key: timestamp} mapping (may be empty).
        """
        if not state_key or state_key == source_key:
            return {}

        state = self.load()
        leaving_soon = state.setdefault("leaving_soon", {})
        source = leaving_soon.get(source_key) or {}
        if not source:
            return {}

        if own_rating_keys is None:
            claim_keys = set(source.keys())
        else:
            claim_keys = {str(k) for k in own_rating_keys}

        adopted = {}
        for key in list(source.keys()):
            if key in claim_keys:
                adopted[key] = source[key]

        if not adopted:
            return {}

        if not persist:
            return adopted

        for key in adopted:
            source.pop(key, None)

        existing = leaving_soon.setdefault(state_key, {})
        for key, ts in adopted.items():
            if key not in existing:
                existing[key] = ts

        if not source:
            leaving_soon.pop(source_key, None)

        self.save(state)
        logger.info(
            "Adopted %d leaving-soon timer(s) from '%s' into '%s'",
            len(adopted),
            source_key,
            state_key,
        )
        return adopted

    def resolve_tagged_dates(
        self,
        state_key: str,
        previous_keys: list[str] | None = None,
        persist: bool = True,
    ) -> dict:
        """Return this rule's timers, adopting from previous keys when needed.

        Previous keys include the bare library name (v1) and an automatic
        fingerprint after a sibling rule is removed or an ``id`` is added.
        """
        tagged = self.get_tagged_dates(state_key)
        for source_key in previous_keys or []:
            if source_key == state_key:
                continue
            # Move entire previous buckets for this rule's identity changes.
            adopted = self.adopt_legacy_entries(
                state_key, source_key, own_rating_keys=None, persist=persist
            )
            for key, ts in adopted.items():
                tagged.setdefault(key, ts)
            if persist:
                tagged = self.get_tagged_dates(state_key)
        return tagged

    @staticmethod
    def _empty_state():
        return {"version": STATE_VERSION, "leaving_soon": {}}
