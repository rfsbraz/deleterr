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
- **Names used in the config**: each library name, Radarr or Sonarr instance, `exclude` tag and quality profile, and Tautulli user in `protect_unwatched_requesters.user_mapping`, marked `OK` or `MISSING`. Tags are matched ignoring case, like the cleaner does. Tautulli users must match the username exactly, because the cleaner passes the name to Tautulli unchanged. A name is `UNCHECKED` when the service that would answer could not be read. An instance that has a name but no url or api_key is reported as an error, and the names that use it are `UNCHECKED`, not `MISSING`.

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
