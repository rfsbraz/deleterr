# Use with AI Agents

You can describe what you want deleted in plain words and let an AI agent write the `settings.yaml`. Deleterr gives the agent four things to work with, and the agent never needs to delete anything to use them.

| Piece | What it gives the agent |
| --- | --- |
| [JSON Schema](https://rfsbraz.github.io/deleterr/settings.schema.json) | Every setting, its type and its default. |
| [`--inventory`](cli.md#list-what-exists) | The real library, instance, tag, quality profile and Tautulli user names. |
| [`--validate`](cli.md#validate-a-config) | A pass or fail with the field path of every problem. |
| [`--dry-run --report-json`](cli.md#dry-run-report) | What would be deleted, why, and what each exclusion kept. The JSON is a `plan_version` 1 plan a person can later pass to `--apply`. |
| [`--apply`](cli.md#apply-a-plan) | Executes a reviewed plan. The agent never runs this. |
| [Recipes](recipes.md) | Plain-English conditions with their YAML. |

The site also publishes [llms.txt](llms.txt), an index an agent can read first.

---

## Install the skill

The `deleterr-config` skill walks an agent through the whole loop: it lists what exists, drafts the config, validates it, runs the dry-run report, shows you the list and keeps `dry_run: true` until you say otherwise.

Paste this into your agent:

```text
Install the deleterr-config skill from https://github.com/rfsbraz/deleterr/tree/main/skills/deleterr-config
```

Or install it yourself:

| How | Command |
| --- | --- |
| Skills CLI (Node.js 22.20+) | `npx skills add rfsbraz/deleterr --skill deleterr-config` |
| By hand | Copy the [`skills/deleterr-config`](https://github.com/rfsbraz/deleterr/tree/main/skills/deleterr-config) folder into your agent's skills folder |

Then say what you want, for example: "Write my Deleterr config. Delete movies nobody has watched in a year, keep anything tagged keep, and never split a franchise."

---

## What the agent does

1. Asks what to delete and what to keep, and repeats it back.
2. Checks with `--help` that your install has `--inventory`, `--validate` and `--report-json` (a build that does not know a flag ignores it and starts a normal cleanup), then runs `deleterr --inventory --json` and uses only names that exist.
3. Writes `settings.yaml` with the schema comment on the first line, starting from your existing file and keeping every exclusion, protection and threshold you did not ask to change.
4. Runs `deleterr --validate --json` and fixes errors by path until it passes, and fixes every warning before the dry run, since a quoted `"false"` is read as true and does the opposite of what was meant. Then it runs inventory again on the draft and goes on only when nothing is missing and no name is unchecked. For a live setup it passes the draft with `--config` to every command.
5. Runs `deleterr --dry-run --report-json -` and shows you the titles, the reason for each, what your exclusions kept and the `notes` for each library (a skipped library or a scan that stopped at the limits). It only calls the draft checked when the exit code is 0, no library failed and no `kept` detail says a Plex check could not run. It also reads stderr: a warning that a JustWatch lookup failed means the title was kept only because the check failed, and the report still shows an ordinary exclusion. A `Failed to fetch requests from Seerr` warning means Seerr protections were not applied, so a protected title can show up in `would_delete`. The same goes for `Cannot reach Seerr`, `Seerr not configured`, `Seerr API ...` and `Traktpy does not support <list> <type>s. Skipping...`, which drops a Trakt list. It treats any warning that a configured exclusion was skipped as a blocker and runs the report again once that is fixed. The report changes nothing in your media setup, but it writes its usual log files to `/config/logs`, so that folder must be writable.
6. Changes the rules until you are happy, and stops. `dry_run` stays `true` until you explicitly ask for real deletions.

!!! warning "You stay in charge of going live"
    The commands the agent uses are read only. Review the dry-run list yourself before you set `dry_run: false`, and turn on the recycle bin in Radarr and Sonarr so deletions can be undone. If your setup is already live, stop or pause scheduled cleanups and wait for any active run to finish before the agent starts: saving `dry_run: true` does not stop a daemon that is running. The agent works on a separate draft and leaves your live file alone until you ask. Prepare the draft with `!env` references for tokens and keys, so no credential is copied. With Docker, mount the draft folder at a second path with a `-v` flag, for example `-v /path/to/draft:/draft`, and keep the `/config` mount, because the Leaving Soon timers are saved there. Pass every `!env` variable the draft uses into the container as well, with `-e NAME` unless the Compose service already sets it. To go live, install the reviewed draft at the path the scheduler uses while it is paused, and restart or resume it yourself. The agent leaves it paused. Before that, make sure every `!env` variable the draft uses is set in the scheduler's own environment and validate the draft there. A container whose environment changed must be recreated, a restart does not pick it up. Ask for a fresh report just before going live: cleanup checks eligibility again when it starts, so a title that fell due after the preview, including a Leaving Soon title, can be deleted on the first live run. With the built-in scheduler the daemon keeps the config it started with, so going live needs a restart, and with `scheduler.run_on_startup: true` that restart deletes straight away. With an external scheduler such as Ofelia or cron there is no daemon to restart: the next scheduled run reads the new file and deletes.

Give the agent your connection details as `!env` variables where you can, see [Environment Variables](CONFIGURATION.md#environment-variables), so tokens and API keys do not end up in a chat.
