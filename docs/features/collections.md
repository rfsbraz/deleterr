# Keep Collections Together

Plex creates collections for franchises, so Deleterr can pick one film from a series while the rest stay. `keep_collections_together` treats each Plex collection as one unit instead.

| Property | Type | Default | Description |
|----------|------|---------|-------------|
| `keep_collections_together` | boolean | `false` | Delete a movie in a Plex collection only when every movie in that collection qualifies, then delete them all together |

It is set per library and only works on Radarr libraries.

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    last_watched_threshold: 90
    keep_collections_together: true
```

## How it works

- A collection qualifies only when every movie of it in the library matches the library's rules.
- One movie that is excluded, watched too recently, added too recently, or otherwise protected keeps the whole collection.
- A collection member that Deleterr cannot treat as a candidate (not in Radarr, already gone, not matched in Plex) also keeps the collection.
- Movies that are not in a collection are not affected.
- Collections that share a movie are treated as one unit.
- The Leaving Soon collection is ignored when looking at membership.
- If Deleterr cannot load the collections from Plex, nothing is deleted from that library in that run.

## Batch size

Every movie counts against `max_actions_per_run`, or `batch_size` with [Leaving Soon](leaving-soon.md). A collection that does not fit in the remaining slots waits for a later run. A collection larger than the limit goes alone when it comes first, so it is never split.

With Leaving Soon, a collection is deleted only when every one of its movies is still in the Leaving Soon batch and still qualifies. If someone removes one movie from the Leaving Soon collection, or the movies were tagged at different times with a `duration`, none of the others are deleted that run. They stay in the Leaving Soon collection with their original dates, the missing movies are tagged with them, and the collection becomes eligible once every movie has served its duration.

If `leaving_soon.labels.days_left` is on, every movie in that collection gets the same `leaving-<N>d` label, counted from the latest due date, so an earlier film does not sit at `leaving-0d` while the collection is still waiting.

## On-demand cleanup

With `keep_collections_together`, `--free-up` deletes a whole collection or none of it. It can go past the free-space target to finish a collection. A collection is only considered when all of its movies sit on one targeted disk. If a movie is on another disk, on a disk that is not targeted, or outside `--free-up-path`, the collection is skipped. If a delete fails, the rest of that collection is left alone.

## Output

In dry runs, in the Leaving Soon tagging list, and in notifications, each movie of a collection shows `[collection: <name>]` and the movies of a collection are listed next to each other.

## Plex requests

Deleterr loads the library's collections once per run, one request for the list plus one per collection. This is the same load that `apply_last_watch_threshold_to_collections` uses, and it is shared when both are on.

## Compared with other collection settings

- `exclude.collections` protects the named collections only.
- `apply_last_watch_threshold_to_collections` protects a collection when any member was watched recently. It does not stop a collection from being split.
