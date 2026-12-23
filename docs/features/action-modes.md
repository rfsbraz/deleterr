# Action Modes

`action_mode` decides what Deleterr does with a movie or show once it qualifies. It is set per library.

| Mode | Files on disk | Entry in Radarr/Sonarr |
|------|---------------|------------------------|
| `delete` | deleted | removed |
| `delete_unmonitor` | deleted | kept and unmonitored |
| `move` | moved to `move.root_folder` | kept, with the new path |

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete_unmonitor"
    last_watched_threshold: 90

  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: "delete_unmonitor"
    last_watched_threshold: 365
```

## delete

What every config used before `delete_unmonitor` existed. Radarr removes the movie together with its files. For a show, Deleterr unmonitors the episodes, deletes the episode files and then removes the series from Sonarr.

`add_list_exclusion_on_delete: true` also adds the movie or series to Radarr's or Sonarr's import list exclusions, so a list cannot add it again.

## delete_unmonitor

Use this when you want the history, tags and quality profile of an item to stay in Radarr or Sonarr after its files are gone.

- **Movies.** Deleterr unmonitors the movie, then deletes its file. The movie stays in Radarr.
- **Shows.** Deleterr unmonitors the series, its seasons and its episodes, then deletes the episode files. The series stays in Sonarr.

Deleterr unmonitors first. If that call fails, it deletes no files and tries the item again on the next run. The other order could leave a monitored entry without files for a moment, and Radarr or Sonarr could download it again.

If deleting the files fails after that, for example because Sonarr reports a file as in use, the item stays unmonitored and Deleterr tries again on the next run. Two things can get in the way:

- `exclude.radarr.monitored: false` and `exclude.sonarr.monitored: false` exclude unmonitored items, so the item is never tried again. Avoid them together with `delete_unmonitor`.
- If someone has watched the item in the meantime, `last_watched_threshold` can protect it. It keeps its remaining files but stays unmonitored, so Sonarr no longer gets new episodes of that show. Monitor it again by hand if you want to keep it.

Items that have no files left are skipped. This covers entries an earlier run already cleaned up, even when Plex still lists them.

`add_list_exclusion_on_delete: true` can't be combined with `delete_unmonitor`, and Deleterr refuses to start if you set both. The entry stays in Radarr or Sonarr, so a list has nothing to add again.

### Several rules for the same items

When several rules on the same Radarr or Sonarr instance match an item, the first `delete_unmonitor` rule that deletes its files handles it. Later rules skip the item for the rest of that run.

Don't let a `delete` rule match the same items as a `delete_unmonitor` rule. In a later run, the `delete` rule can still remove the entry that `delete_unmonitor` kept, as long as Plex lists the item.

### Requesting an item again

When users can request the item again depends on `exclude.seerr.update_status`. This is the same for `delete` and `delete_unmonitor`.

- **With `exclude.seerr.update_status: true`.** Deleterr removes the item from Seerr after it deletes the files. Users can request it right away, but its old requests are gone from Seerr too.
- **Without it.** Seerr keeps the old requests and still shows the item as available. Users can request it again after Plex has scanned the library and Seerr's Availability Sync job has run, by default once a day.

When someone requests the item again, Seerr finds the existing entry in Radarr or Sonarr and monitors it again. For a show, Seerr monitors the requested seasons, and Sonarr then monitors their episodes.

### Force Delete tags

The entry keeps its tags. That includes a tag from `include.radarr.tags` or `include.sonarr.tags` that marked the item for deletion, see [Force Delete](force-delete.md). If someone requests the item again, a later run picks it for deletion again, even if they are watching it. Remove the tag in Radarr or Sonarr once the files are gone.

### Leaving Soon, --free-up and dry runs

`delete_unmonitor` works the same way in a normal run, with [Leaving Soon](leaving-soon.md) and with `--free-up`. A dry run changes nothing in Radarr or Sonarr and logs each item as `Would have unmonitored and deleted the files of ...`.

## move

Use this when old media should leave the main disk and stay playable from an archive folder.

`move.root_folder` is required and must already exist as a root folder in the Radarr or Sonarr instance. The archive folder also has to be mounted for Plex and added to the same Plex library. Deleterr asks that library to scan after a confirmed move. It does not add folders to Plex, so a move into a folder Plex cannot see leaves the title unplayable. Deleterr asks Radarr (`PUT /api/v3/movie/editor`) or Sonarr (`PUT /api/v3/series/editor`) to move the files, waits until the files are under that folder, then asks Plex to scan the library.

Items already in the archive root folder are left alone. Radarr updates a movie's stored path when the move is queued, and the movie file path is built from that stored path, so Deleterr waits for the bulk-move command to complete before treating the movie as archived. When the archive folder is visible to Deleterr, the movie file also has to be present there. Radarr can mark the command completed without moving files if the source folder is gone. A later run waits only for a confirmed move into that archive folder. If that move finishes after the earlier run stopped waiting, the next run reports it and asks Plex to scan. A movie whose move is still running, whose command status cannot be read, or whose move record is still outstanding is not deleted by the archive stage. When the archive folder is visible, a movie whose file is missing there is not deleted either. Disk thresholds and `--free-up` count a move only after it finishes. `--free-up` does not treat a move onto the same disk as freed space, and it re-checks free space after each move. The run summary lists moved titles and the total size moved. A dry run lists moves separately from deletions.

Leaving Soon works the same way as for deletion. Notification text says the titles are moving to archive. If the library also deletes from the archive, those titles wait through the same Leaving Soon period before they are removed.

### Two-tier cleanup

Both Radarr movies and Sonarr TV shows can move after 90 days, then delete from the archive after 365 days. The second stage can live on the same library:

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: move
    last_watched_threshold: 90
    move:
      root_folder: "/data/archive/movies"
      last_watched_threshold: 365

  - name: "TV Shows"
    sonarr: "Sonarr"
    action_mode: move
    last_watched_threshold: 90
    move:
      root_folder: "/data/archive/tv"
      last_watched_threshold: 365
```

Or as a second library entry that only acts on the archive root folder. Use this when the live library and the archive need different `exclude`/`include`, `leaving_soon`, `max_actions_per_run`, or `disk_size_threshold` rules:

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

The archive root folder must already exist in Radarr or Sonarr, be mounted for Plex, and be added to the same Plex library. After a confirmed move, Deleterr asks Plex to scan that library so the title stays playable from the archive path.

A missing or unknown `move.root_folder` is a startup error. An empty or invalid library `root_folder` is also a startup error. Compressing files into tar or zip archives is out of scope.
