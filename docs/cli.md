# Command Line

Besides running cleanups, Deleterr has read only commands for checking a setup. They are meant for people and for AI agents that write a `settings.yaml` for you.

All of them take `--config` (default `/config/settings.yaml`). In Docker, run them in a throwaway container. The image's default command is `deleterr`, so name it after the service. Add `-T` when you want to read `--json` output:

```bash
docker compose run --rm -T deleterr deleterr --validate
```

---

## Validate a config

```bash
deleterr --validate --config settings.yaml
```

It checks the file in this order, and stops at the first stage that finds problems:

1. **file**: the file exists, is valid YAML and every `!env` variable is set.
2. **schema**: every value matches the [JSON Schema](https://rfsbraz.github.io/deleterr/settings.schema.json) and no key is unknown (a typo such as `last_watched_treshold` is reported with a suggestion). A value of the wrong type, such as the string `"false"` for a boolean or `30.0` for a whole number, is not converted by startup: the setting is used as written. What happens depends on the setting, so it is an **error** only when it is known to break, for example a number written as text in `last_watched_threshold`, `added_at_threshold`, `max_actions_per_run`, `preview_next`, `leaving_soon.batch_size`, `exclude.release_years` or `action_delay`, a decimal in `leaving_soon.batch_size` (it is used as a slice bound), text in `exclude.radarr.monitored` and `exclude.sonarr.monitored` (it never matches, so nothing is protected), `mdblist.max_items_per_list`, a text `webhook.timeout` and a text `ssl_verify`. A value that startup itself rejects is an error from the **rules** stage, with the path of the field, for example `libraries[1].sonarr`. That includes a `scheduler.schedule` or `scheduler.timezone` the scheduler cannot parse a `leaving_soon.duration` that is too large, and an empty section such as `scheduler:` with nothing under it (also `notifications`, `trakt`, `mdblist` and `seerr`), which crashes startup. Anything else is a **warning** that says what type was expected and does not change the exit code. For on/off settings that only test the value for truthiness (`dry_run`, `scheduler.enabled`, `scheduler.run_on_startup`, `notifications.enabled`, `keep_collections_together` and others) the warning says how the value is read and what that does, for example that `"false"` is read as true, so deleterr runs on every restart. A number written as text for `smtp_port` or `trakt.max_items_per_list`, for example from an `!env` variable, works and gets no finding. Text with spaces around the port is not that: for `smtp_port` it is an error, because smtplib cannot resolve it.
3. **rules**: the same rules Deleterr applies at startup, for example a library that points at a Radarr or Sonarr instance that is not configured, a bad `leaving_soon.duration` or an invalid `sort` field.
4. **connection**: Plex, Tautulli (if configured) and every Radarr and Sonarr instance answer.

Errors are reported by field path:

```text
ERROR [schema] libraries[1].last_watched_threshold: Input should be a valid integer
ERROR [connection] radarr[0]: ConnectionError: Connection refused
1 problem(s) found
```

The exit code is `0` when the config is valid and `1` when it is not.

### JSON output

`--json` prints one JSON document on stdout. Log lines go to stderr, so stdout can be parsed as is.

```json
{
  "ok": false,
  "config": "settings.yaml",
  "checked": ["plex", "radarr[0]"],
  "errors": [
    {"stage": "connection", "path": "radarr[0]", "message": "ConnectionError: Connection refused"}
  ],
  "warnings": []
}
```

`stage` is one of `file`, `schema`, `rules` and `connection`. `warnings` use the same fields and never make `ok` false. Secrets such as API keys and tokens are removed from messages.

!!! note "Read only"
    `--validate` only reads. It never starts a cleanup, tags items or deletes anything, whatever else is in the config or on the command line. Tag and quality profile names are not checked here, only that the services answer. Trakt, MDBList and Seerr are not contacted.

---

## List what exists

```bash
deleterr --inventory --config settings.yaml
```

Lists what is on your setup and checks the names your `settings.yaml` uses. It is meant to be run before writing rules, so tags, quality profiles and library names are real. The config only needs the connection sections (`plex`, `tautulli`, `radarr`, `sonarr`), so it works on a half written file.

- **Plex libraries**: name and type.
- **Radarr and Sonarr**: each instance with its tags and quality profiles.
- **Tautulli users**: username and friendly name.
- **Names used in the config**: each library name, Radarr or Sonarr instance, `exclude` tag and quality profile, `include` tag, and Tautulli user in `protect_unwatched_requesters.user_mapping`, marked `OK` or `MISSING`. Tags are matched ignoring case, like the cleaner does. Tautulli users must match the username exactly, because the cleaner passes the name to Tautulli unchanged. A name is `UNCHECKED` when the service that would answer could not be read. An instance that has a name but no url or api_key is reported as an error, and the names that use it are `UNCHECKED`, not `MISSING`.

```text
Plex libraries:
  Films (movie)
Radarr 'Radarr Test':
  tags: keep, 4k
  quality profiles: Ultra HD, HD-1080p
Names used in the config:
  OK libraries[0].name: plex_library 'Films'
  MISSING libraries[0].exclude.radarr.tags[1]: radarr_tag 'favourite'
```

`--json` prints the same data as one JSON document on stdout, with logs on stderr:

```json
{
  "plex": {"libraries": [{"name": "Films", "type": "movie"}]},
  "radarr": [{"name": "Radarr Test", "tags": ["keep", "4k"], "quality_profiles": ["Ultra HD"]}],
  "sonarr": [],
  "tautulli": {"users": [{"username": "mia", "friendly_name": "Mia"}]},
  "referenced": [{"path": "libraries[0].name", "kind": "plex_library", "name": "Films", "exists": true}],
  "missing": [],
  "errors": [],
  "warnings": []
}
```

The exit code is `1` when a service could not be read, and `0` otherwise. `warnings` has the same fields as `errors` and never changes the exit code. A `radarr` or `sonarr` section that is empty but not a list, such as `radarr: {}`, is a warning that no instances are configured. Missing names are reported but do not change the exit code, so read the `missing` list.

!!! note "Read only"
    `--inventory` only reads from Plex, Tautulli, Radarr and Sonarr. It writes nothing anywhere.

---

## Dry-run report

```bash
deleterr --dry-run --report-json /tmp/report.json --config settings.yaml
deleterr --dry-run --report-json - --config settings.yaml
```

Runs the normal cleanup once as a dry run and writes a JSON report. Use `-` to print it on stdout, with logs on stderr. With Docker use `-`, since a file written inside the container goes away with it. The path must be writable, and it is checked and bound before the scan starts, so a symlink swapped in afterward cannot redirect the write. The parent folder must also be writable, because the report is written to a temp file in that folder and then replaced into place. A new report file gets the process umask default mode; an existing regular file keeps the owner, group, mode and, when the filesystem has one, the access ACL recorded from that file when the path is bound. If that ownership or ACL cannot be restored, the path is refused instead of publishing a report with wider access. That replace creates a new file, so other hard links to the old report keep the previous contents, and a FIFO or other special file at that path is replaced rather than written through. A path that is the config file or inside the config folder is refused, so the report cannot overwrite your settings. `--report-json` only works together with `--dry-run`, and the run forces `dry_run: true` even if the file says otherwise.

A report run never deletes or tags anything, does not take the instance lock and does not send notifications. It still writes its usual log files to `/config/logs`, even when the JSON goes to stdout, so that folder must be writable. `--validate` and `--inventory` write no log files and work with a read only `/config`. The normal dry-run log output is unchanged, and the report is built only when you ask for it. It exits with `1` if a library failed or the config has problems, and with `0` otherwise.

For every library the report has:

| Field | Meaning |
| --- | --- |
| `would_delete` | Titles this run would delete, with their size, `matched`, the conditions that made them candidates, and stable ids (`arr_id`, plus `tmdb_id` / `tvdb_id` / `imdb_id` when Radarr or Sonarr has them). |
| `would_move` | Titles this run would move to the archive root folder, with the same ids. Empty for `delete` and `delete_unmonitor`. |
| `next_up` | The preview: titles that would go next. With `leaving_soon` set, it holds the titles already tagged and waiting plus the ones that would be newly tagged. |
| `kept` | Titles the rules left alone, with the `rule` that did it. `kind` is `exclusion` for `exclude.*` rules and `condition` for the others. |
| `notes` | Library level remarks, for example that `disk_size_threshold` skipped the library, or that evaluation stopped once the action and preview limits were filled. Titles after that point are not checked, so they are not in `kept`. |
| `leaving_soon` | `true` when the library uses Leaving Soon. |

The report is also a plan. It carries `plan_version` (`1` in this release) and each library records `action_mode`, plus `id` when the library config sets one. `deleterr --apply` uses those fields, so keep the file unchanged after you review it.

```json
{
  "plan_version": 1,
  "dry_run": true,
  "generated_at": "2026-12-15T12:00:00+00:00",
  "libraries": [
    {
      "name": "Films",
      "type": "movie",
      "instance": "Radarr Test",
      "action_mode": "delete",
      "leaving_soon": false,
      "would_delete": [
        {
          "title": "Old Western",
          "year": 2001,
          "arr_id": 42,
          "tmdb_id": 100,
          "imdb_id": "tt0000100",
          "size_bytes": 1000,
          "matched": [
            {"rule": "last_watched_threshold", "value": 180, "detail": "last watched 400 days ago"},
            {"rule": "added_at_threshold", "value": 30, "detail": "added 900 days ago"}
          ]
        }
      ],
      "next_up": [],
      "kept": [
        {"title": "Scary Night", "year": 2001, "rule": "exclude.genres", "kind": "exclusion"},
        {"title": "Recent Drama", "year": 2001, "rule": "last_watched_threshold", "kind": "condition", "detail": "watched 10 days ago"}
      ],
      "notes": []
    }
  ],
  "failed_libraries": []
}
```

Rules in `kept` and `matched` use config names: `last_watched_threshold`, `added_at_threshold`, `watch_status`, `apply_last_watch_threshold_to_collections`, `keep_collections_together`, `quality`, and `exclude.<key>` such as `exclude.genres`, `exclude.titles`, `exclude.plex_labels`, `exclude.radarr`, `exclude.trakt`, `exclude.seerr` or `exclude.quality`. A library with no watch or age conditions reports `no_conditions`, which means every title that is not excluded qualifies. A title marked by a [force delete](features/force-delete.md) label or tag reports `include.plex_labels`, `include.radarr.tags` or `include.sonarr.tags` in `matched`, in place of the watch and age conditions.

!!! note "Titles with several reasons"
    The rules are checked in a fixed order and the first one that keeps a title is the one reported, as in the debug log.

---

## Apply a plan

```bash
deleterr --dry-run --report-json /tmp/plan.json --config settings.yaml
# review /tmp/plan.json
deleterr --apply /tmp/plan.json --config settings.yaml
```

`--dry-run --report-json` writes the plan. After you review it, `--apply` deletes or moves only the titles listed in `would_delete` and `would_move`. A title that is not in the plan is left alone, even if it now matches the rules. Each planned title is checked again against the current config, watch history and exclusions. A title that is now watched, excluded, missing from Radarr or Sonarr, or already moved or deleted is skipped and named in the log, the run summary and the notification.

`--apply` is a single run. It takes the instance lock, the same as a normal cleanup, and it does not start the scheduler. Config `dry_run: true` does not block it: applying a reviewed plan is the explicit go-ahead. Use `--dry-run --apply /tmp/plan.json` to preview that apply without changing anything. A successful real apply deletes the plan file. A preview, a failed library, an unfinished delete or move, a planned title deferred by `max_actions_per_run`, or a refused plan leaves the file in place and exits `1` when the run did not finish.

Without Leaving Soon, apply still honors `max_actions_per_run`. If that limit is lower than the reviewed plan, apply acts on as many planned titles as the limit allows, names the rest as deferred, keeps the plan file, and exits `1` so those titles can be applied on a later run.

`--apply` refuses the run, deletes nothing and exits `1` when the plan file is missing, unreadable, not JSON, or not `plan_version` 1, and when a library in the plan is missing from the current config or no longer matches that library's `id`, `type`, `instance` or `action_mode`. An empty path is a usage error. `--apply` cannot be combined with `--report-json`, `--validate`, `--inventory`, `--free-up` or `--scheduler`.

With Docker, write the plan to a mounted folder so it survives the container:

```bash
docker compose run --rm -T -v "$PWD:/plans" deleterr deleterr --dry-run --report-json /plans/plan.json
docker compose run --rm -T -v "$PWD:/plans" deleterr deleterr --dry-run --apply /plans/plan.json
docker compose run --rm -T -v "$PWD:/plans" deleterr deleterr --apply /plans/plan.json
```

Apply does not tag new Leaving Soon titles. It only acts on the planned `would_delete` and `would_move` rows. This command does not add `require_approved_plan`, automatic writes under `/config/plans/`, a Markdown summary file, or a comparison with the previous plan in notifications.

