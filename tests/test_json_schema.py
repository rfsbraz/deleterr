"""The published JSON Schema for settings.yaml (#430)."""

import glob
import json
from pathlib import Path

import jsonschema
import pytest
import yaml

from app.config import load_yaml
from app.schema import DeleterrConfig
from scripts.generate_docs import SCHEMA_URL, build_json_schema, render_json_schema

ROOT = Path(__file__).parent.parent
SCHEMA_FILE = ROOT / "docs" / "settings.schema.json"
EXAMPLE = ROOT / "config" / "settings.yaml.example"
BUNDLED_CONFIGS = sorted(glob.glob(str(ROOT / "tests" / "configs" / "*.yaml"))) + [str(EXAMPLE)]


def test_committed_schema_is_current():
    assert SCHEMA_FILE.read_text(encoding="utf-8") == render_json_schema(), (
        "docs/settings.schema.json is stale, run: python -m scripts.generate_docs"
    )


def test_schema_describes_the_models():
    schema = build_json_schema()

    assert set(schema["properties"]) == set(DeleterrConfig.model_fields)
    assert {"plex", "libraries"} <= set(schema["required"])
    assert schema["properties"]["dry_run"]["default"] is True
    assert schema["$id"] == SCHEMA_URL


def test_schema_does_not_reject_legacy_keys():
    # Old configs still use keys such as 'overseerr'. The schema must not start flagging them.
    schema = build_json_schema()

    assert schema.get("additionalProperties", True) is True


def test_schema_url_matches_the_published_file_and_the_example():
    first_line = EXAMPLE.read_text(encoding="utf-8").splitlines()[0]

    assert first_line == f"# yaml-language-server: $schema={SCHEMA_URL}"
    assert SCHEMA_URL.endswith("/" + SCHEMA_FILE.name)
    assert "rfsbraz.github.io/deleterr" in SCHEMA_URL


@pytest.mark.parametrize("path", BUNDLED_CONFIGS)
def test_existing_configs_still_validate_and_load(path):
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))

    DeleterrConfig.model_validate(raw)
    jsonschema.Draft202012Validator(json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))).validate(raw)
    with open(path, encoding="utf-8") as stream:
        assert load_yaml(stream).settings == raw


def test_schema_file_is_valid_json():
    assert json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))["title"]


def test_schema_lists_defaults_that_come_from_factories():
    schema = build_json_schema()

    assert schema["properties"]["radarr"]["default"] == []
    assert schema["properties"]["sonarr"]["default"] == []
    user_mapping = schema["$defs"]["ProtectUnwatchedRequesters"]["properties"]["user_mapping"]
    assert user_mapping["default"] == {}
