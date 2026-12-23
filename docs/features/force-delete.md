# Force Delete

The `include` section marks titles for deletion with a Plex label or a Radarr or Sonarr tag. A marked title becomes a deletion candidate even when the library's watch and age rules would keep it. Exclusions still keep it.

## Configuration

Add `include` to a library, next to `exclude`:

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    last_watched_threshold: 90
    added_at_threshold: 180
    include:
      plex_labels: ["remove"]
      radarr:
        tags: ["remove"]
```

| Property | Type | Default | Description |
|----------|------|---------|-------------|
| `include.plex_labels` | array[string] | `[]` | Plex labels that mark a title for deletion |
| `include.radarr.tags` | array[string] | `[]` | Radarr tags that mark a movie for deletion. Movie libraries only |
| `include.sonarr.tags` | array[string] | `[]` | Sonarr tags that mark a show for deletion. TV show libraries only |

Labels and tags match without case. A label matches its title, not its Plex id, so `include.plex_labels: ["7"]` marks a label titled `7` and does not mark a different label whose id is 7. One matching label or tag is enough. Write each of them as a list. Startup stops if `include`, `include.radarr` or `include.sonarr` is not a mapping, or if a label or tag setting is a single value, because a single value would be read one character at a time.

To mark a title, add the label to it in Plex, or add the tag to it in Radarr or Sonarr. The next run picks it up. A library without `include`, or with an empty `include`, works as before. A configured tag that does not exist on the instance is logged and marks nothing. `deleterr --inventory` reports `include` tags that are missing, the same way it reports `exclude` tags.

## Rules a marked title skips

A marked title does not have to meet these rules:

- `last_watched_threshold`
- `added_at_threshold`
- `watch_status`
- `apply_last_watch_threshold_to_collections`

## Rules that still apply

- **Exclusions win.** A title with both `remove` and an excluded label such as `keep` is kept. The same goes for every `exclude` rule, including Trakt, MDBList, IMDb and JustWatch lists and the Seerr protections.
- **Collections stay together.** With [`keep_collections_together`](collections.md), a marked movie is kept when another movie of its collection does not qualify.
- **Marked titles go first.** They come before the `sort` order and keep that order among themselves.
- **Limits count them.** Marked titles count toward `max_actions_per_run`, `preview_next` and `leaving_soon.batch_size`.
- **Library checks still run.** A library above its [`disk_size_threshold`](disk-thresholds.md) deletes nothing, and a library with watch rules but no watch history is skipped.

## With Leaving Soon

A marked title goes through [Leaving Soon](leaving-soon.md) like any other candidate. It enters the next batch first, viewers are notified, and a later run deletes it.

To save a marked title, remove its label or tag before that run. The run then checks the title without the mark, so the watch and age rules decide. Watching a marked title does not save it, because the mark skips `last_watched_threshold`.

`include.plex_labels` cannot list a label that Leaving Soon puts on titles in the same Plex library, from this rule or from any other rule for that library. That label is `leaving_soon.labels.name`, `leaving-soon` by default. When `leaving_soon.labels.days_left` is on for that Plex library, `include.plex_labels` also cannot list a `leaving-<N>d` countdown label. Startup stops with an error. Otherwise every title that rule tags would be marked, and an immediate-deletion rule would delete them during the other rule's warning period.

## Dry runs and reports

The log names the label or tag that marked a title:

```text
Recent Drama is included by label 'remove', so the watch and age thresholds do not apply
```

In a [dry-run report](../cli.md#dry-run-report), the `matched` list of a marked title holds the include rule instead of the thresholds:

```json
"matched": [
  {"rule": "include.plex_labels", "value": "remove", "detail": "included by label 'remove'"}
]
```

Radarr and Sonarr tags are reported as `include.radarr.tags` and `include.sonarr.tags`.

## When a lookup fails

If Plex cannot be searched for a label, or the Radarr or Sonarr tags cannot be read, Deleterr logs a warning. That rule marks nothing for the run, and the library's other rules apply as usual. A failed lookup never causes a deletion.

## Compared with exclusions

`exclude` keeps titles and `include` deletes them. When a title matches both, `exclude` wins. See [Exclusions](exclusions.md).
