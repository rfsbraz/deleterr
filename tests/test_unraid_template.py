"""Parse and sanity-check the Unraid Community Applications template."""

from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = REPO_ROOT / "templates" / "deleterr.xml"
ICON = REPO_ROOT / "templates" / "icon.png"
DOCKERFILE = REPO_ROOT / "Dockerfile"
ENTRYPOINT = REPO_ROOT / "app" / "deleterr.py"

RAW_BASE = "https://raw.githubusercontent.com/rfsbraz/deleterr/main"
IMAGE = "rfsbraz/deleterr"

REQUIRED_TAGS = (
    "Name",
    "Repository",
    "Registry",
    "Network",
    "Overview",
    "Support",
    "Project",
    "TemplateURL",
    "Icon",
    "Category",
)

REQUIRED_PATHS = {
    "/config": "Config",
}

# Only env vars the image actually honours. The app is configured in
# /config/settings.yaml, not through a TDL-style env loader.
REQUIRED_VARIABLES = {
    "LOG_LEVEL",
    "TZ",
}

# Env vars the published image reads. Do not put Unraid blanks for anything
# else: empty optional fields are exported as VAR='' and can break startup.
KNOWN_RUNTIME_ENV = {
    "LOG_LEVEL",
    "TZ",
}

PLACEHOLDER_SNIPPETS = (
    "YOUR_GITHUB_USERNAME",
    "YOUR_PLUGIN_REPO",
    "YOUR_SUPPORT_TOPIC",
    "example-app",
    "container_name",
    "changeme",
)


def _tree() -> ET.ElementTree:
    return ET.parse(TEMPLATE)


def _root() -> ET.Element:
    return _tree().getroot()


def _text(root: ET.Element, tag: str) -> str:
    child = root.find(tag)
    assert child is not None, f"missing <{tag}>"
    return (child.text or "").strip()


def _configs(root: ET.Element) -> list[ET.Element]:
    return root.findall("Config")


def test_template_file_exists():
    assert TEMPLATE.is_file(), f"missing {TEMPLATE.relative_to(REPO_ROOT)}"


def test_template_is_well_formed_xml():
    # A parse error is a failed test, not an error outside pytest.
    ET.parse(TEMPLATE)


def test_root_is_container_version_2():
    root = _root()
    assert root.tag == "Container"
    assert root.attrib.get("version") == "2"


@pytest.mark.parametrize("tag", REQUIRED_TAGS)
def test_required_tag_is_present_and_nonempty(tag):
    value = _text(_root(), tag)
    assert value, f"<{tag}> is empty"


def test_no_starter_placeholders_remain():
    text = TEMPLATE.read_text(encoding="utf-8")
    for snippet in PLACEHOLDER_SNIPPETS:
        assert snippet not in text, f"placeholder {snippet!r} still in the template"


def test_repository_is_the_published_image():
    repository = _text(_root(), "Repository")
    assert repository == IMAGE or repository.startswith(f"{IMAGE}:")


def test_template_url_points_at_this_file():
    assert _text(_root(), "TemplateURL") == f"{RAW_BASE}/templates/deleterr.xml"


def test_icon_url_points_at_repo_png():
    assert _text(_root(), "Icon") == f"{RAW_BASE}/templates/icon.png"


def test_icon_png_exists_and_is_a_png():
    assert ICON.is_file(), "CA templates need a hosted PNG next to the XML"
    data = ICON.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert data[12:16] == b"IHDR"
    width, height = struct.unpack(">II", data[16:24])
    assert width == height, "CA crops icons in a circle"
    assert width >= 256, f"icon is {width}x{height}, expected at least 256px"


def test_support_and_project_urls():
    root = _root()
    assert _text(root, "Support") == "https://github.com/rfsbraz/deleterr/issues"
    assert _text(root, "Project") == "https://github.com/rfsbraz/deleterr"


def test_not_privileged_and_bridge_network():
    root = _root()
    assert _text(root, "Privileged").lower() == "false"
    assert _text(root, "Network") == "bridge"


def test_has_no_webui():
    webui = _root().find("WebUI")
    assert webui is None or not (webui.text or "").strip()


def test_has_no_port_mappings():
    ports = [
        cfg
        for cfg in _configs(_root())
        if cfg.attrib.get("Type") == "Port"
    ]
    assert ports == [], "Deleterr has no HTTP port or web UI"


def test_overview_covers_yaml_config_and_no_web_ui():
    overview = _text(_root(), "Overview")
    lowered = overview.lower()
    assert "settings.yaml" in lowered
    assert "/config" in lowered
    assert "web ui" in lowered or "webui" in lowered
    assert "dry_run" in lowered or "dry run" in lowered


def _section(path: Path, heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.index(heading)
    rest = text[start + len(heading):]
    # Stop at the next same-level markdown heading.
    nxt = rest.find("\n## ")
    return heading + (rest if nxt == -1 else rest[:nxt])


def _unraid_copy_places() -> list[tuple[str, str]]:
    return [
        ("templates/deleterr.xml Overview", _text(_root(), "Overview")),
        (
            "README.md Install on Unraid",
            _section(REPO_ROOT / "README.md", "## Install on Unraid"),
        ),
        (
            "docs/getting-started.md Install on Unraid",
            _section(REPO_ROOT / "docs" / "getting-started.md", "## Install on Unraid"),
        ),
    ]


WEEKDAY_NAMES = (
    "Sunday",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
)


def test_unraid_schedule_copy_has_no_weekday():
    """The new Unraid copy must not name a weekday. Leave other Sunday text alone."""
    for place, text in _unraid_copy_places():
        lowered = text.lower()
        for day in WEEKDAY_NAMES:
            assert day.lower() not in lowered, f"{place} names a weekday ({day})"
        assert "weekly at 3 AM UTC" in text, f"{place} should say weekly at 3 AM UTC"
        assert "scheduler.timezone" in text, f"{place} should mention scheduler.timezone"


NETWORK_SENTENCE = (
    "Use the Unraid host IP, or another container name if they share a custom network."
)

MOVIES_BOTH_KEYS_SENTENCE = (
    "The example Movies library cannot keep both `watch_status` and "
    "`apply_last_watch_threshold_to_collections`, so remove one of them."
)


def _readme_unraid() -> str:
    return _section(REPO_ROOT / "README.md", "## Install on Unraid")


def _getting_started_unraid() -> str:
    return _section(
        REPO_ROOT / "docs" / "getting-started.md", "## Install on Unraid"
    )


def test_unraid_docs_use_host_ip_or_container_name():
    """A Docker network name is not a hostname. Match the README Unraid wording."""
    getting_started = _getting_started_unraid()
    readme = _readme_unraid()
    assert "shared Docker network name" not in getting_started
    assert NETWORK_SENTENCE in getting_started
    assert NETWORK_SENTENCE in readme


def test_unraid_docs_warn_about_movies_both_keys():
    """The example Movies library exits if both keys are set. Removing unused instances does not fix that."""
    for place, text in (
        ("README.md Install on Unraid", _readme_unraid()),
        ("docs/getting-started.md Install on Unraid", _getting_started_unraid()),
    ):
        assert "watch_status" in text, f"{place} must name watch_status"
        assert "apply_last_watch_threshold_to_collections" in text, (
            f"{place} must name apply_last_watch_threshold_to_collections"
        )
        assert MOVIES_BOTH_KEYS_SENTENCE in text, (
            f"{place} must say the example Movies library cannot keep both keys"
        )


LIBRARY_FOLLOWS_INSTANCE_SENTENCE = (
    "Also remove any library that names an instance you removed."
)


def test_unraid_docs_remove_libraries_for_removed_instances():
    """Removing a sonarr or radarr instance is not enough if a library still names it."""
    for place, text in (
        ("README.md Install on Unraid", _readme_unraid()),
        ("docs/getting-started.md Install on Unraid", _getting_started_unraid()),
    ):
        assert LIBRARY_FOLLOWS_INSTANCE_SENTENCE in text, (
            f"{place} must say to also remove any library that names an instance you removed"
        )


def test_required_paths_are_mapped():
    configs = {
        cfg.attrib.get("Target"): cfg
        for cfg in _configs(_root())
        if cfg.attrib.get("Type") == "Path"
    }
    for target, name in REQUIRED_PATHS.items():
        cfg = configs.get(target)
        assert cfg is not None, f"missing Path config for {target}"
        assert cfg.attrib.get("Name") == name
        assert cfg.attrib.get("Mode") == "rw"
        assert cfg.attrib.get("Required") == "true"
        assert (cfg.attrib.get("Default") or "").startswith("/mnt/user/")


def test_required_variables_are_present():
    variables = {
        cfg.attrib.get("Target"): cfg
        for cfg in _configs(_root())
        if cfg.attrib.get("Type") == "Variable"
    }
    missing = REQUIRED_VARIABLES - variables.keys()
    assert missing == set(), f"missing variables: {sorted(missing)}"


def test_template_variables_are_known_runtime_env():
    variables = {
        cfg.attrib.get("Target")
        for cfg in _configs(_root())
        if cfg.attrib.get("Type") == "Variable"
    }
    unknown = variables - KNOWN_RUNTIME_ENV
    assert unknown == set(), f"template sets env vars the image does not use: {sorted(unknown)}"


def test_optional_variables_have_nonempty_defaults():
    """Unraid exports blank optional fields as VAR=''. Avoid empty defaults."""
    for cfg in _configs(_root()):
        if cfg.attrib.get("Type") != "Variable":
            continue
        target = cfg.attrib.get("Target") or ""
        default = cfg.attrib.get("Default") or ""
        required = cfg.attrib.get("Required") == "true"
        if not required:
            assert default, f"{target} is optional but has an empty default"


def test_log_level_defaults_to_info():
    variables = {
        cfg.attrib.get("Target"): cfg
        for cfg in _configs(_root())
        if cfg.attrib.get("Type") == "Variable"
    }
    assert variables["LOG_LEVEL"].attrib.get("Default") == "INFO"


def test_timezone_defaults_to_utc():
    variables = {
        cfg.attrib.get("Target"): cfg
        for cfg in _configs(_root())
        if cfg.attrib.get("Type") == "Variable"
    }
    assert variables["TZ"].attrib.get("Default") == "UTC"


def test_log_level_is_read_by_the_entrypoint():
    source = ENTRYPOINT.read_text(encoding="utf-8")
    assert 'os.environ.get("LOG_LEVEL"' in source


def test_dockerfile_sets_timezone_and_config_volume():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "ENV TZ=UTC" in text
    assert "VOLUME /config" in text


def test_image_has_no_puid_pgid_support():
    """The published image has no entrypoint that applies PUID/PGID."""
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert "PUID" not in dockerfile
    assert "PGID" not in dockerfile
    variables = {
        cfg.attrib.get("Target")
        for cfg in _configs(_root())
        if cfg.attrib.get("Type") == "Variable"
    }
    assert "PUID" not in variables
    assert "PGID" not in variables


def docker_run_preview(root: ET.Element | None = None) -> str:
    """Build a docker run command from template defaults (for a dry render)."""
    if root is None:
        root = _root()
    repository = _text(root, "Repository")
    lines = ["docker run --rm -it"]
    for cfg in _configs(root):
        kind = cfg.attrib.get("Type")
        target = cfg.attrib.get("Target") or ""
        default = cfg.attrib.get("Default") or ""
        required = cfg.attrib.get("Required") == "true"
        name = cfg.attrib.get("Name") or target
        if kind == "Path":
            host = default or f"<host-path-for-{name}>"
            mode = cfg.attrib.get("Mode") or "rw"
            lines.append(f"-v {host}:{target}:{mode}")
        elif kind == "Variable":
            value = default
            if not value and required:
                value = f"YOUR_{target}"
            if value:
                lines.append(f"-e {target}={value}")
    lines.append(repository)
    return " \\\n  ".join(lines)


def test_docker_run_preview_includes_volume_and_image():
    preview = docker_run_preview()
    assert "/config" in preview
    assert IMAGE in preview
    assert "LOG_LEVEL=INFO" in preview
    assert "TZ=UTC" in preview


if __name__ == "__main__":
    print(docker_run_preview())
