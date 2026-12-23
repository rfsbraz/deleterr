valid_units = ["B", "KB", "MB", "GB", "TB", "PB", "EB"]


def print_readable_freed_space(saved_space):
    index = 0

    while saved_space >= 1024 and index < len(valid_units) - 1:
        saved_space /= 1024
        index += 1

    return f"{saved_space:.2f} {valid_units[index]}"


def parse_size_to_bytes(size_str):
    unit = "".join([i for i in size_str if not i.isdigit() and i != "."]).strip()
    size = "".join([i for i in size_str if i.isdigit() or i == "."])
    size = float(size)
    index = valid_units.index(unit)

    while index > 0:
        size *= 1024
        index -= 1

    return int(size)


def _is_windows_path(path):
    """True for drive-letter and UNC paths. POSIX paths stay case-sensitive."""
    if not path:
        return False
    if "\\" in path or path.startswith("//"):
        return True
    return len(path) >= 2 and path[0].isalpha() and path[1] == ":"


def normalize_path(path):
    """Strip a trailing separator so path prefix comparisons are segment-accurate.

    Windows drive and UNC paths are compared with backslashes and without case.
    POSIX paths keep ``/`` and their original case.
    """
    if not path:
        return path
    if _is_windows_path(path):
        normalized = path.replace("/", "\\")
        stripped = normalized.rstrip("\\")
        if not stripped:
            return "\\"
        # ``D:`` and ``D:\`` are the same drive root.
        if len(stripped) == 2 and stripped[1] == ":":
            stripped += "\\"
        return stripped.casefold()
    return path.rstrip("/") or "/"


def path_is_under(path, base):
    """True if ``path`` is ``base`` itself or lives under it, on path-segment boundaries."""
    if not path or not base:
        return False
    windows = _is_windows_path(path) or _is_windows_path(base)
    path = normalize_path(path)
    base = normalize_path(base)
    if windows:
        if base in ("\\",) or (len(base) == 3 and base[1] == ":" and base[2] == "\\"):
            return path == base or path.startswith(base)
        return path == base or path.startswith(base + "\\")
    if base == "/":
        return True
    return path == base or path.startswith(base + "/")


def validate_units(threshold):
    unit = "".join([i for i in threshold if not i.isdigit() and i != "."]).strip()

    if unit not in valid_units:
        raise ValueError(f"Invalid unit '{unit}'. Valid units are {valid_units}")
