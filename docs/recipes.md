# Recipes

Plain-English conditions paired with the YAML that does them. Each block is a piece of a `settings.yaml`: merge it into your file next to the connection sections (`plex`, `tautulli`, `tracearr`, `radarr`, `sonarr`). Do not add a second `libraries:` key, since Deleterr loads only the last one. Copy the rule fields into the matching library entry, or append a new entry to your existing `libraries:` list. If the library already has an `exclude:` block, add the recipe's fields to it instead of replacing it, merging the nested fields and lists, and keep your existing thresholds unless the recipe is meant to change them. The blocks are checked against the [schema](https://rfsbraz.github.io/deleterr/settings.schema.json) and the startup rules by the test suite.

Replace `Radarr`, `Sonarr` and the library names with yours. `deleterr --inventory` lists the real ones, see the [command line guide](cli.md). Run `deleterr --help` first and use it only if it lists `--inventory`: an older build ignores the flag and starts a normal cleanup. Keep `dry_run: true` until a [dry-run report](cli.md#dry-run-report) shows what you expect. To delete or move only the titles in that report, review the plan file and run `deleterr --apply` as described in [Apply a plan](cli.md#apply-a-plan).

!!! tip "Titles nobody has watched"
    A title with no watch history is not protected by `last_watched_threshold`. Add `added_at_threshold` so new additions get time before they count.

---

## Movies

### "Delete movies nobody has watched in a year"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
```

### "Same, but leave anything added in the last six months alone"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    added_at_threshold: 180
```

### "Only delete movies that someone has watched, at least 90 days ago"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    watch_status: watched
    last_watched_threshold: 90
```

### "Only delete movies nobody ever watched, added over two years ago"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    watch_status: unwatched
    added_at_threshold: 730
```

### "Keep anything tagged keep in Radarr, any documentary and anything labeled keep in Plex"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    exclude:
      radarr:
        tags: ["keep"]
      genres: ["Documentary"]
      plex_labels: ["keep"]
```

### "Delete anything I label remove in Plex, even if it was watched or added recently"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    added_at_threshold: 180
    include:
      plex_labels: ["remove"]
    exclude:
      plex_labels: ["keep"]
```

A title with the `remove` label skips the watch and age rules and goes first. A `keep` label still wins over `remove`. To save a title, remove its `remove` label before the next run. See [Force Delete](features/force-delete.md).

### "Keep anything on a Plex watchlist"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    exclude:
      plex_watchlist: true
```

This keeps a title if it is on the token owner's watchlist or on the watchlist of a Plex friend who has access to your server, if the owner can read it. It is off unless you set it. Managed Home users, shared users who are not friends, and private friend watchlists cannot be read. See [Plex Watchlists](integrations/plex-watchlist.md).

### "Only delete 4K copies, and never a remux"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    quality:
      resolutions: ["2160p"]
    exclude:
      quality:
        min_bitrate: 40000
```

`quality` limits deletion to files that match. `exclude.quality` keeps matching files. Config bitrate is kbps; Radarr and Sonarr store bits per second, and Deleterr converts that. See [Quality Rules](features/quality.md).

### "Keep anything released in the last three years, and everything from Studio Ghibli"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    exclude:
      release_years: 3
      studios: ["Studio Ghibli"]
```

### "Never split a film series: delete a whole franchise or none of it"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    keep_collections_together: true
```

Plex has no franchise data, so this works on Plex collections. It only protects a franchise when all of its films are in the same Plex collection. A film that is in no collection, or in a different one, is treated on its own.

See [Keep Collections Together](features/collections.md).

### "If anyone watched any film of a franchise lately, keep the whole franchise"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 180
    apply_last_watch_threshold_to_collections: true
```

Plex has no franchise data, so this works on Plex collections. It only covers a franchise when all of its films are in the same Plex collection. A film outside that collection is judged on its own.

This cannot be combined with `watch_status`.

---

## TV shows

### "Delete shows nobody watched in six months, but never a show that is still airing"

```yaml
libraries:
  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: delete
    last_watched_threshold: 180
    exclude:
      sonarr:
        status: ["continuing", "upcoming"]
```

### "Keep a show if any episode is 4K"

```yaml
libraries:
  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: delete
    last_watched_threshold: 180
    exclude:
      quality:
        resolutions: ["2160p"]
```

A show is kept when any episode file matches `exclude.quality`. See [Quality Rules](features/quality.md).

### "Handle anime in its own library"

```yaml
libraries:
  - name: "Anime"
    sonarr: "Sonarr"
    series_type: anime
    action_mode: delete
    last_watched_threshold: 365
```

### "Move shows nobody watched in 90 days to the archive, then delete them from the archive after 365 days"

```yaml
libraries:
  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: move
    last_watched_threshold: 90
    move:
      root_folder: "/data/archive/tv"
      last_watched_threshold: 365
```

`/data/archive/tv` must already be a root folder in Sonarr. Mount that folder for Plex and add it to the same Plex library, so moved shows stay playable after Deleterr asks Plex to scan. Items already in the archive folder are not moved again. After 365 days without a watch, Deleterr deletes them from the archive. See [Action Modes](features/action-modes.md).

### "Move old shows to the archive, then delete from a second library that only sees the archive folder"

```yaml
libraries:
  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: move
    last_watched_threshold: 90
    move:
      root_folder: "/data/archive/tv"

  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: delete
    root_folder: "/data/archive/tv"
    last_watched_threshold: 365
```

Use two library entries when the live library and the archive need different `exclude`/`include`, `leaving_soon`, `max_actions_per_run`, or `disk_size_threshold` rules. The second entry only acts on shows whose Sonarr path is `/data/archive/tv`. `/data/archive/tv` must already be a root folder in Sonarr, mounted for Plex, and added to the same Plex library.

---

## Pace and safety

### "Only start deleting when the disk has 500 GB or less free"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    disk_size_threshold:
      - path: "/data/media"
        threshold: "500GB"
```

The path is a root folder as Radarr or Sonarr reports it. `GB` here is 1024 based, so `500GB` is 500 GiB (about 537 decimal GB), and cleanup also starts when free space equals the threshold.

### "Delete at most five titles per run, biggest first"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    max_actions_per_run: 5
    sort:
      field: size
      order: desc
```

The cap is per library. With `keep_collections_together`, a collection larger than the cap that comes first is still deleted whole, so do not combine the two if you need a hard cap. The cap applies to ordinary cleanup. A library that uses Leaving Soon sets its batch with `leaving_soon.batch_size`, then `preview_next`, and only then `max_actions_per_run`.

### "Give viewers two weeks to react before anything is deleted"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    last_watched_threshold: 365
    max_actions_per_run: 10
    leaving_soon:
      duration: "14d"
      collection:
        name: "Leaving Soon"
```

Titles join the Leaving Soon collection in Plex and are deleted about 14 days later, up to an hour early. The batch is `max_actions_per_run` unless the library already sets `leaving_soon.batch_size` or `preview_next`, which win. This recipe sends no message: set up Leaving Soon notifications as well if you want viewers told. To drive a Kometa "Leaving in N days" overlay, set `leaving_soon.labels.name` and `leaving_soon.labels.days_left: true`. See [Leaving Soon](features/leaving-soon.md).

### "Move movies nobody has watched in 90 days to the archive, then delete them from the archive after 365 days"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: move
    last_watched_threshold: 90
    move:
      root_folder: "/data/archive/movies"
      last_watched_threshold: 365
```

`/data/archive/movies` must already be a root folder in Radarr. Mount that folder for Plex and add it to the same Plex library, so moved movies stay playable after Deleterr asks Plex to scan. Items already in that folder are not moved again. After 365 days without a watch, Deleterr deletes them from the archive. See [Action Modes](features/action-modes.md).

### "Move old movies to the archive, then delete from a second library that only sees the archive folder"

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: move
    last_watched_threshold: 90
    move:
      root_folder: "/data/archive/movies"

  - name: "Movies"
    radarr: "Radarr"
    action_mode: delete
    root_folder: "/data/archive/movies"
    last_watched_threshold: 365
```

Use two library entries when the live library and the archive need different `exclude`/`include`, `leaving_soon`, `max_actions_per_run`, or `disk_size_threshold` rules. The second entry only acts on movies whose Radarr path is `/data/archive/movies`. `/data/archive/movies` must already be a root folder in Radarr, mounted for Plex, and added to the same Plex library.
