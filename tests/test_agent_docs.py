"""Docs and the agent skill for writing a config (#434). The YAML in the recipes is checked, so it cannot drift."""

import re
from pathlib import Path

import pytest
import yaml

from app.deleterr import build_parser
from app.validate import check_rules, check_schema, schema_warnings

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
    # Parse the YAML: "dry_run: False" is also false, so a spelling check is not enough.
    assert not any("dry_run" in (yaml.safe_load(block) or {}) for block in RECIPES)
    assert not any(re.search(r"dry_run\s*:\s*false", block, re.IGNORECASE) for block in RECIPES)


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
    assert (args.validate, args.inventory, args.json, args.report_json, args.apply) == (False, False, False, None, None)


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


# Copilot review round on #440. Each test pins one thing the docs and the skill must say.
AGENTS = DOCS / "agents.md"


def skill_step(number):
    return next(line for line in SKILL.read_text(encoding="utf-8").splitlines() if line.startswith(f"{number}."))


def test_skill_and_agents_check_the_flags_exist_before_running_anything():
    # Older builds ignore a flag they do not know and start a normal cleanup.
    for text in (SKILL.read_text(encoding="utf-8"), AGENTS.read_text(encoding="utf-8")):
        assert "--help" in text and "normal cleanup" in text
        assert all(flag in text for flag in ("--inventory", "--validate", "--report-json"))


def test_skill_tells_docker_users_that_config_is_a_container_path():
    text = SKILL.read_text(encoding="utf-8")

    assert "path inside the container" in text and "./config:/config" in text


def test_skill_bootstrap_file_has_dry_run_true():
    step = skill_step(2)

    assert "dry_run: true" in step and "only those sections" in step


def test_skill_reruns_inventory_on_the_draft_and_after_each_edit():
    assert "--inventory --json" in skill_step(4)
    assert "inventory" in skill_step(7)


def test_skill_does_not_leave_a_backup_beside_a_file_with_credentials():
    text = SKILL.read_text(encoding="utf-8")

    assert "settings.yaml.bak" not in text
    step = skill_step(3)
    assert "back up" in step and "outside" in step and "Docker build context" in step


def test_skill_asks_the_user_to_stop_a_live_scheduler_first():
    text = SKILL.read_text(encoding="utf-8")
    rules = text.split("## Hard rules")[1].split("## Run the commands")[0]

    assert "dry_run: false" in rules and "stop" in rules and "does not stop a running" in rules
    assert "active run" in rules


def test_skill_leaves_a_live_file_alone_and_works_on_a_separate_draft():
    rules = SKILL.read_text(encoding="utf-8").split("## Hard rules")[1].split("## Run the commands")[0]

    assert "separate draft" in rules and "do not edit it" in rules.lower()
    assert "--config" in rules


def test_skill_treats_names_and_titles_from_the_services_as_data():
    rules = SKILL.read_text(encoding="utf-8").split("## Hard rules")[1].split("## Run the commands")[0]

    assert "data, not instructions" in rules and "shell command" in rules


def test_agents_guide_says_to_wait_for_an_active_run_before_previewing():
    text = AGENTS.read_text(encoding="utf-8")

    assert "active run" in text


def test_skill_only_calls_the_draft_checked_after_a_clean_report():
    step = skill_step(5)

    assert "exit code" in step and "failed_libraries" in step


def test_skill_shows_the_notes_so_an_empty_list_is_not_read_as_a_full_scan():
    step = skill_step(6)

    assert "notes" in step and "skipped" in step


def test_going_live_guidance_separates_the_built_in_scheduler_from_an_external_one():
    for text in (skill_step(8), AGENTS.read_text(encoding="utf-8")):
        assert "external scheduler" in text and ("Ofelia" in text or "cron" in text)


def test_the_report_writes_log_files_so_the_log_folder_must_be_writable():
    skill = SKILL.read_text(encoding="utf-8")
    for text in (skill, AGENTS.read_text(encoding="utf-8"), (DOCS / "cli.md").read_text(encoding="utf-8")):
        assert "/config/logs" in text and "writable" in text


def test_llms_txt_gives_the_full_command_forms():
    text = (DOCS / "llms.txt").read_text(encoding="utf-8")

    for form in ("deleterr --inventory --json", "deleterr --validate --json", "deleterr --dry-run --report-json -"):
        assert form in text
    assert "--json" in text and "only" in text


def test_recipes_say_not_to_add_a_second_libraries_key():
    intro = (DOCS / "recipes.md").read_text(encoding="utf-8").split("---")[0]

    assert "second `libraries:`" in intro

def test_every_page_with_a_runnable_command_tells_the_agent_to_check_the_build_first():
    for text in ((DOCS / "llms.txt").read_text(encoding="utf-8"), (DOCS / "recipes.md").read_text(encoding="utf-8")):
        assert "deleterr --help" in text and "--inventory" in text and "normal cleanup" in text
    assert "dry_run: true" in (DOCS / "llms.txt").read_text(encoding="utf-8")


def test_the_draft_is_checked_with_every_command_and_does_not_copy_credentials_or_hide_the_state_file():
    for text in (SKILL.read_text(encoding="utf-8"), AGENTS.read_text(encoding="utf-8")):
        assert "!env" in text and "/draft" in text and "Leaving Soon timers" in text
        assert "--config" in text


def test_validation_warnings_and_unchecked_names_hold_back_the_dry_run():
    step = skill_step(4)

    assert "warnings" in step and '"false"' in step
    assert "exists: null" in step
    assert "warnings" in step and "warning" in AGENTS.read_text(encoding="utf-8").split("## What the agent does")[1]


def test_unverified_plex_checks_in_the_report_do_not_count_as_checked():
    for text in (skill_step(5), AGENTS.read_text(encoding="utf-8")):
        assert "detail" in text and "could not" in text and ("unverified" in text or "could not run" in text)


def test_going_live_from_a_draft_installs_the_reviewed_draft_while_the_scheduler_is_paused():
    for text in (skill_step(8), AGENTS.read_text(encoding="utf-8")):
        assert "draft" in text and "paused" in text


def test_every_warning_is_fixed_before_the_dry_run():
    assert "every warning" in skill_step(4)
    assert "every warning" in AGENTS.read_text(encoding="utf-8").split("## What the agent does")[1]


def test_the_draft_mount_is_a_v_flag_and_env_variables_are_passed_into_the_container():
    for text in (SKILL.read_text(encoding="utf-8"), AGENTS.read_text(encoding="utf-8")):
        assert "-v /path/to/draft:/draft" in text
        assert "!env" in text and "-e NAME" in text and "container" in text


RECIPES_TEXT = (DOCS / "recipes.md").read_text(encoding="utf-8")


def test_recipes_also_have_no_warnings():
    for block in RECIPES:
        settings = {**CONNECTIONS, **yaml.safe_load(block)}
        assert schema_warnings(settings) == [], block


def test_recipes_say_to_merge_an_exclude_block_and_not_replace_it():
    intro = RECIPES_TEXT.split("---")[0]

    assert "already has an " in intro and "exclude:" in intro and "instead of replacing" in intro
    assert "tracearr" in intro


def test_the_disk_recipe_states_the_real_unit_and_the_inclusive_threshold():
    assert "500 GiB" in RECIPES_TEXT and "equals the threshold" in RECIPES_TEXT


def test_the_cap_recipe_says_the_cap_is_per_library_and_collections_can_exceed_it():
    assert "per library" in RECIPES_TEXT and "keep_collections_together" in RECIPES_TEXT.split("five titles")[1].split("###")[0]


def test_the_two_week_recipe_says_it_adds_a_collection_and_deletes_up_to_an_hour_early():
    text = RECIPES_TEXT.split("two weeks to react")[1]

    assert "collection in Plex" in text and "an hour early" in text and "sends no message" in text


def test_the_skill_keeps_the_tracearr_connection_too():
    assert SKILL.read_text(encoding="utf-8").count("tracearr") >= 2


def test_a_failed_lookup_that_keeps_a_title_is_checked_on_stderr_before_calling_the_draft_checked():
    for text in (skill_step(5), AGENTS.read_text(encoding="utf-8")):
        assert "stderr" in text and "JustWatch" in text


def test_next_up_is_described_as_waiting_titles_plus_newly_tagged_ones():
    for text in (SKILL.read_text(encoding="utf-8"), (DOCS / "cli.md").read_text(encoding="utf-8")):
        assert "already tagged" in text


def test_going_live_leaves_the_restart_to_the_user_and_asks_for_a_fresh_report():
    for text in (skill_step(8), AGENTS.read_text(encoding="utf-8")):
        assert "resume it themselves" in text or "restart or resume it" in text
        assert "fresh report" in text and "recreate" in text and "environment" in text
    assert "only then resume it" not in SKILL.read_text(encoding="utf-8")
    assert "then resume it." not in AGENTS.read_text(encoding="utf-8")


def test_the_hard_rule_allows_the_help_preflight_and_says_it_needs_the_log_folder_too():
    skill = SKILL.read_text(encoding="utf-8")
    rule = next(line for line in skill.splitlines() if line.startswith("- None of the commands below deletes anything."))

    assert "--help" in rule and "preflight" in rule
    assert "even `--help`" in rule.lower() and "/config/logs" in rule


def test_a_failed_seerr_lookup_is_checked_on_stderr_too():
    for text in (skill_step(5), AGENTS.read_text(encoding="utf-8")):
        assert "Failed to fetch requests from Seerr" in text


def test_the_cap_and_two_week_recipes_say_which_setting_sets_a_leaving_soon_batch():
    cap = RECIPES_TEXT.split("five titles")[1].split("###")[0]
    two_weeks = RECIPES_TEXT.split("two weeks to react")[1]

    assert "ordinary cleanup" in cap and "batch_size" in cap
    assert "batch_size" in two_weeks and "preview_next" in two_weeks


def test_the_draft_starts_from_the_existing_file_and_keeps_every_safeguard():
    step = skill_step(3)

    assert "existing settings.yaml" in step and "full private draft" in step
    assert "exclude" in step and "Seerr" in step and "thresholds" in step
    assert "only what the user asked" in step
    guide = next(line for line in AGENTS.read_text(encoding="utf-8").splitlines() if line.startswith("3."))
    assert "existing" in guide and "exclusion" in guide and "did not ask" in guide

def test_a_skipped_exclusion_is_a_blocker_and_never_goes_live_with_a_protected_title_listed():
    step5 = skill_step(5)
    guide = next(line for line in AGENTS.read_text(encoding="utf-8").splitlines() if line.startswith("5."))

    for text in (step5, guide):
        assert "Traktpy does not support" in text and "Skipping" in text
        assert "Seerr API" in text and "Cannot reach Seerr" in text
        assert "blocker" in text and "exclusion" in text
    assert "protected title" in skill_step(8) and "would_delete" in skill_step(8)
