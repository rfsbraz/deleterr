# encoding: utf-8
"""JSON report for a dry run (deleterr --dry-run --report-json).

The cleaner records why each title was kept or caught while it evaluates the
rules. The Deleterr run adds what each library would delete. Nothing here
changes a decision, and the report is only built when it is asked for.
"""

import errno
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


def _entry_open_flags():
    """Open one directory entry without following a final symlink.

    O_NONBLOCK keeps a FIFO from stalling preparation on platforms that have
    no O_PATH. The entry is only inspected, never read.
    """
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    if hasattr(os, "O_PATH"):
        return flags | os.O_PATH
    return flags | os.O_RDONLY


def _access_open_flags(access):
    return access | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)


_ACL_ACCESS = "system.posix_acl_access"
_NO_ACL = {errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP}
if hasattr(errno, "ENOATTR"):
    _NO_ACL.add(errno.ENOATTR)


def _acl_entry(dir_fd, name):
    """Path to a bound directory entry that does not re-walk the original target."""
    return f"/proc/self/fd/{dir_fd}/{name}"


def _acl_from_getxattr(path, follow_symlinks=False):
    """Read one access ACL. Missing ACL support is not an error."""
    if not hasattr(os, "getxattr"):
        return None
    try:
        return os.getxattr(path, _ACL_ACCESS, follow_symlinks=follow_symlinks)
    except OSError as err:
        if err.errno in _NO_ACL or err.errno == errno.ENOENT:
            return None
        raise


def _getxattr_acl(fd):
    """Read the access ACL from a descriptor that getxattr can use."""
    try:
        return os.getxattr(fd, _ACL_ACCESS)
    except OSError as err:
        if err.errno in _NO_ACL:
            return None
        raise


def _read_inode_acl(dir_fd, name, fd):
    """Return the access ACL of an opened inode.

    O_PATH descriptors cannot be passed to getxattr, so the inode is reopened
    for reading or writing. A missing /proc is not treated as a missing ACL:
    if the ACL cannot be inspected, the error is raised.
    """
    if not hasattr(os, "getxattr"):
        return None
    if fd is not None:
        try:
            return _getxattr_acl(fd)
        except OSError as err:
            if err.errno != errno.EBADF:
                raise
        opened = os.fstat(fd)
    else:
        opened = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    for access in (os.O_RDONLY, os.O_WRONLY):
        try:
            real = os.open(name, _access_open_flags(access), dir_fd=dir_fd)
        except OSError as err:
            if err.errno in (errno.EACCES, errno.EPERM, errno.ENXIO, errno.ENOENT):
                continue
            raise
        try:
            if not _same_inode(os.fstat(real), opened):
                raise OSError(errno.ESTALE, "report destination changed while its ACL was read")
            return _getxattr_acl(real)
        finally:
            os.close(real)
    if fd is not None and os.path.isdir("/proc/self/fd"):
        # /proc/self/fd/<fd> is itself a symlink to the opened inode.
        return _acl_from_getxattr(f"/proc/self/fd/{fd}", follow_symlinks=True)
    if fd is None and os.path.isdir("/proc/self/fd"):
        return _acl_from_getxattr(_acl_entry(dir_fd, name))
    raise OSError(errno.EACCES, "access ACL could not be inspected")


def _read_access_acl(dir_fd, name):
    """Return the POSIX access ACL of a bound name, or None when it has none.

    Any failure other than a missing ACL is raised so a replacement cannot
    publish a report whose access rules were not preserved.
    """
    try:
        fd = os.open(name, _entry_open_flags(), dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except PermissionError:
        return _read_inode_acl(dir_fd, name, None)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return _read_inode_acl(dir_fd, name, fd)
    finally:
        os.close(fd)


def _capture_existing(dir_fd, name):
    """Mode, ACL, and ownership of the regular file at name, from that inode.

    Opening the entry pins the inode, so a rename or symlink swap after this
    open cannot change which file's permissions are recorded.
    """
    try:
        before = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode):
        return None
    try:
        fd = os.open(name, _entry_open_flags(), dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except PermissionError:
        # A write-only report cannot be opened for reading. Confirm the name
        # still refers to the same inode after the ACL is read from it.
        acl = _read_access_acl(dir_fd, name)
        after = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if not _same_inode(before, after) or not stat.S_ISREG(after.st_mode):
            raise OSError(errno.ESTALE, "report destination changed while permissions were read")
        return stat.S_IMODE(before.st_mode), acl, before.st_uid, before.st_gid
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not _same_inode(before, info):
            raise OSError(errno.ESTALE, "report destination changed while permissions were read")
        return (
            stat.S_IMODE(info.st_mode),
            _read_inode_acl(dir_fd, name, fd),
            info.st_uid,
            info.st_gid,
        )
    finally:
        os.close(fd)


def _clear_access_acl(fd):
    """Drop an inherited access ACL so a private temp file stays private."""
    if not hasattr(os, "removexattr"):
        return
    try:
        os.removexattr(fd, _ACL_ACCESS)
    except OSError as err:
        if err.errno not in _NO_ACL:
            raise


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
        self._acl = None
        self._uid = None
        self._gid = None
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
            captured = _capture_existing(self._dir_fd, self._name)
        except Exception:
            os.close(self._dir_fd)
            self._dir_fd = None
            raise
        if captured is not None:
            self._mode, self._acl, self._uid, self._gid = captured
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
        if entry is not None and stat.S_ISREG(entry.st_mode):
            try:
                _read_access_acl(self._dir_fd, self._name)
            except OSError as err:
                return f"--report-json {target} cannot be written: {err.strerror}"
        if not self._can_replace():
            return f"--report-json {target} cannot be written: Permission denied"
        if not self._can_replace_existing():
            return f"--report-json {target} cannot be written: Operation not permitted"
        if not self._can_restore_owner():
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

    def _can_restore_owner(self):
        """True when a replacement can keep the prepared report's uid and gid."""
        if not self._preserve_mode:
            return True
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
        try:
            os.fchown(fd, self._uid, self._gid)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)
            try:
                os.unlink(tmp_name, dir_fd=self._dir_fd)
            except OSError:
                pass

    def write_text(self, text):
        if self.target == "-":
            sys.stdout.write(text)
            return
        tmp_name = f".deleterr_report_{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        # Replacements start private. The parent directory's default ACL must
        # not widen access while the report is being written, and the old
        # file's owner, mode, and access ACL are restored before the replace.
        create_mode = 0o600 if self._preserve_mode else self._mode
        # Permissions come from the inode bound at prepare time. Re-reading the
        # name here would copy a file or symlink swapped in during the scan.
        acl = self._acl if self._preserve_mode else None
        fd = os.open(tmp_name, flags, create_mode, dir_fd=self._dir_fd)
        try:
            if self._preserve_mode:
                _clear_access_acl(fd)
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                fd = None
                out.write(text)
                out.flush()
                if self._preserve_mode:
                    # Ownership first: mode and ACL are group-relative.
                    os.fchown(out.fileno(), self._uid, self._gid)
                    if acl is not None:
                        os.setxattr(out.fileno(), _ACL_ACCESS, acl)
                    else:
                        os.fchmod(out.fileno(), self._mode)
            # renameat into the bound directory: replaces a final symlink in place
            # and never follows it into another file.
            os.replace(tmp_name, self._name, src_dir_fd=self._dir_fd, dst_dir_fd=self._dir_fd)
        except Exception:
            if fd is not None:
                os.close(fd)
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


PLAN_VERSION = 1


def _title(media):
    return {"title": media.get("title"), "year": media.get("year")}


def _size(media):
    return media.get("sizeOnDisk") or (media.get("statistics") or {}).get("sizeOnDisk", 0)


def _ids(media):
    """Stable identifiers so --apply can match a title without relying on its name."""
    ids = {"arr_id": media.get("id")}
    if media.get("tmdbId") is not None:
        ids["tmdb_id"] = media["tmdbId"]
    if media.get("tvdbId") is not None:
        ids["tvdb_id"] = media["tvdbId"]
    if media.get("imdbId"):
        ids["imdb_id"] = media["imdbId"]
    return ids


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

    def add_library(self, library, media_type, instance, deleted, preview, moved=None):
        """Close a library: what it would delete now, and what comes next."""
        name = library.get("name", "Unknown")
        conditions = self._matched.pop(name, {})
        if preview is None:
            self.note(name, "every title on the death row is still waiting for leaving_soon.duration, so no titles were evaluated")

        def entries(items, with_ids=False):
            listed = []
            for m in items or []:
                entry = {
                    **_title(m),
                    "size_bytes": _size(m),
                    "matched": conditions.get(m.get("id"), []),
                    **({"collection": m[COLLECTION_GROUP_KEY]} if m.get(COLLECTION_GROUP_KEY) else {}),
                }
                if with_ids:
                    entry.update(_ids(m))
                listed.append(entry)
            return listed

        library_entry = {
            "name": name,
            "type": media_type,
            "instance": instance,
            "action_mode": library.get("action_mode") or "delete",
            "leaving_soon": bool(library.get("leaving_soon")),
            "would_delete": entries(deleted, with_ids=True),
            "would_move": entries(moved, with_ids=True),
            "next_up": entries(preview),
            "kept": list(self._kept.pop(name, {}).values()),
            "notes": self._notes.pop(name, []),
        }
        if library.get("id"):
            library_entry["id"] = library["id"]
        self.libraries.append(library_entry)

    def failures(self, failures):
        self.failed_libraries = [{"name": name, "message": message} for name, message in failures]

    def to_dict(self):
        return {
            "plan_version": PLAN_VERSION,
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
