"""Docs and the agent skill for writing a config (#434). The YAML in the recipes is checked, so it cannot drift."""

import re
from pathlib import Path

import pytest
import yaml

from app.deleterr import build_parser
from app.validate import check_rules, check_schema

ROOT = Path(__file__).parent.parent
DOCS = ROOT / "docs"
SKILL = ROOT / "skills" / "deleterr-config" / "SKILL.md"
SITE = "https://rfsbraz.github.io/deleterr/"

CONNECTIONS = {
    "plex": {"url": "http://plex.invalid:32400", "token": "t"},
    "tautulli": {"url": "http://tautulli.invalid:8181", "api_key": "k"},
    "radarr": [{"name": "Radarr", "url": "http://radarr.invalid:7878", "api_key": "k"}],
    "sonarr": [{"name": "Sonarr", "url": "http://sonarr.invalid:8989", "api_key": "k"}],
}


def yaml_blocks(path):
    return re.findall(r"```yaml\n(.*?)```", path.read_text(encoding="utf-8"), re.DOTALL)


RECIPES = yaml_blocks(DOCS / "recipes.md")


def test_recipes_exist():
    assert len(RECIPES) >= 10


@pytest.mark.parametrize("block", RECIPES, ids=lambda b: b.splitlines()[2].strip())
def test_every_recipe_passes_the_schema_and_startup_rules(block):
    settings = {**CONNECTIONS, **yaml.safe_load(block)}

    assert check_schema(settings) == []
    assert check_rules(settings) == []


def test_recipes_keep_dry_run_out_of_the_snippets():
    assert not any("dry_run: false" in block for block in RECIPES)


def test_skill_frontmatter_follows_the_skill_layout():
    text = SKILL.read_text(encoding="utf-8")
    front = yaml.safe_load(text.split("---")[1])

    assert front["name"] == SKILL.parent.name == "deleterr-config"
    assert front["description"].startswith("Use when")
    assert front["license"] == "MIT"
    assert front["metadata"]["author"]
    assert (SKILL.parent / "agents" / "openai.yaml").exists()


def test_skill_only_uses_flags_the_cli_has():
    known = {option for action in build_parser()._actions for option in action.option_strings}
    text = SKILL.read_text(encoding="utf-8")
    flags = set(re.findall(r"(?<![\w-])(--[a-z][a-z-]+)", text))

    assert {"--inventory", "--validate", "--report-json", "--dry-run", "--json", "--config"} <= flags
    assert flags - {"--free-up", "--rm"} <= known


def test_skill_keeps_dry_run_on_and_never_deletes():
    text = SKILL.read_text(encoding="utf-8")

    assert "Keep `dry_run: true`" in text
    assert "never run `--free-up`" in text.lower()


def test_skill_does_not_call_dry_run_alone_safe():
    text = SKILL.read_text(encoding="utf-8")

    # Match without regard to case: the old text said "Never run Deleterr without `--dry-run`".
    assert "run deleterr without `--dry-run`" not in text.lower()
    assert "`--dry-run` alone" in text and "not safe" in text
    assert "dry_run: true" in text.split("## Hard rules")[1].split("## Run the commands")[0]


def test_skill_says_going_live_needs_a_restart_and_run_on_startup_deletes():
    text = SKILL.read_text(encoding="utf-8")
    step = next(line for line in text.splitlines() if line.startswith("8."))

    assert "restart" in step
    assert "scheduler.run_on_startup" in step and "immediately" in step


def test_skill_steps_run_in_the_documented_order():
    text = SKILL.read_text(encoding="utf-8")
    order = [text.index(marker) for marker in ("--inventory --json", "--validate --json", "--report-json -")]

    assert order == sorted(order)


def site_path(url):
    page = url.removeprefix(SITE).strip("/")
    return DOCS / (page + ".md" if page and "." not in page.rsplit("/", 1)[-1] else page or "index.md")


def test_llms_txt_links_resolve_to_docs_pages():
    text = (DOCS / "llms.txt").read_text(encoding="utf-8")
    links = re.findall(r"\]\((https://[^)]+)\)", text)
    local = [u for u in links if u.startswith(SITE)]

    assert text.startswith("# Deleterr\n\n> ")
    assert len(local) >= 8
    for url in local:
        generated = url.endswith(("CONFIGURATION/", "settings.schema.json"))
        assert generated or site_path(url).exists(), url
    skill_url = next(u for u in links if u.endswith("SKILL.md"))
    assert (ROOT / skill_url.split("/main/")[1]).exists()


def test_site_navigation_lists_the_new_pages():
    nav = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")

    assert "recipes.md" in nav and "agents.md" in nav


def test_readme_mentions_the_skill():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert "deleterr-config" in readme
    assert "skills/deleterr-config" in readme


def test_new_flags_are_off_by_default_and_old_ones_keep_their_defaults():
    args = build_parser().parse_args([])

    assert (args.config, args.jw_providers, args.scheduler, args.run_once) == ("/config/settings.yaml", False, False, False)
    assert (args.free_up, args.free_up_path, args.dry_run) == (None, None, False)
    assert (args.validate, args.inventory, args.json, args.report_json) == (False, False, False, None)


def test_skill_report_command_writes_to_stdout_only():
    # A file target inside the config folder is refused, and a file in the Docker container is lost.
    text = SKILL.read_text(encoding="utf-8")

    assert "--report-json -" in text
    assert "report.json" not in text


def test_franchise_recipes_say_they_depend_on_a_shared_plex_collection():
    text = (DOCS / "recipes.md").read_text(encoding="utf-8")

    for heading in ("Never split a film series", "If anyone watched any film of a franchise"):
        section = text.split(heading, 1)[1].split("###", 1)[0].split("---", 1)[0]
        assert "same Plex collection" in section, heading


def test_skill_step_five_keeps_dry_run_next_to_report_json():
    text = SKILL.read_text(encoding="utf-8")
    step = next(line for line in text.splitlines() if line.startswith("5."))

    assert "`--dry-run --report-json -`" in step


def test_skill_step_two_says_inventory_needs_a_file_with_connections_already_configured():
    text = SKILL.read_text(encoding="utf-8")
    step = next(line for line in text.splitlines() if line.startswith("2."))

    assert "already has" in step and "connection" in step
    assert "file or environment" in step
