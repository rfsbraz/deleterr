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
2. **schema**: every value matches the [JSON Schema](https://rfsbraz.github.io/deleterr/settings.schema.json) and no key is unknown (a typo such as `last_watched_treshold` is reported with a suggestion). A value of the wrong type, such as the string `"false"` for a boolean or `"5"` for a number, is an **error**, because startup does not convert it and most settings then break: some raise a TypeError during the run, some never match. Only five on/off settings only test the value for truthiness, so for them it is a **warning** that says how startup reads the value (`"false"` is read as true, `0` as false) and does not change the exit code: `allow_empty_watch_history`, `notifications.notify_on_dry_run`, `notifications.include_preview`, `notifications.email.use_tls` and `notifications.email.use_ssl`. Write `true` or `false` without quotes everywhere.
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
