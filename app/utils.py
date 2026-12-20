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


def normalize_path(path):
    """Strip a trailing slash so path prefix comparisons are segment-accurate."""
    if not path:
        return path
    return path.rstrip("/") or "/"


def path_is_under(path, base):
    """True if ``path`` is ``base`` itself or lives under it, on path-segment boundaries."""
    if not path or not base:
        return False
    path = normalize_path(path)
    base = normalize_path(base)
    if base == "/":
        return True
    return path == base or path.startswith(base + "/")


def validate_units(threshold):
    unit = "".join([i for i in threshold if not i.isdigit() and i != "."]).strip()

    if unit not in valid_units:
        raise ValueError(f"Invalid unit '{unit}'. Valid units are {valid_units}")
