# Action Modes

`action_mode` decides what Deleterr does with a movie or show once it qualifies. It is set per library.

| Mode | Files on disk | Entry in Radarr/Sonarr |
|------|---------------|------------------------|
| `delete` | deleted | removed |
| `delete_unmonitor` | deleted | kept and unmonitored |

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

`add_list_exclusion_on_delete: true` also adds the movie to Radarr's import list exclusions, so a list cannot add it again.

## delete_unmonitor

Use this when you want the history, tags and quality profile of an item to stay in Radarr or Sonarr after its files are gone.

- **Movies.** Deleterr unmonitors the movie, then deletes its file. The movie stays in Radarr.
- **Shows.** Deleterr unmonitors the series, its seasons and its episodes, then deletes the episode files. The series stays in Sonarr.

Deleterr unmonitors first. If that call fails, it deletes no files and tries the item again on the next run. The other order could leave a monitored entry without files for a moment, and Radarr or Sonarr could download it again.

Items that have no files left are skipped. This covers entries an earlier run already cleaned up, even when Plex still lists them.

`add_list_exclusion_on_delete: true` can't be combined with `delete_unmonitor`, and Deleterr refuses to start if you set both. The entry stays in Radarr, so a list has nothing to add again.

### Requesting an item again

When users can request the item again depends on `exclude.seerr.update_status`. This is the same for `delete` and `delete_unmonitor`.

- **With `exclude.seerr.update_status: true`.** Deleterr removes the item from Seerr after it deletes the files. Users can request it right away, but its old requests are gone from Seerr too.
- **Without it.** Seerr keeps the old requests and still shows the item as available. Users can request it again after Plex has scanned the library and Seerr's Availability Sync job has run, by default once a day.

When someone requests the item again, Seerr finds the existing entry in Radarr or Sonarr and monitors it again. For a show, Seerr monitors the requested seasons, and Sonarr then monitors their episodes.

### Force Delete tags

The entry keeps its tags. That includes a tag from `include.radarr.tags` or `include.sonarr.tags` that marked the item for deletion, see [Force Delete](force-delete.md). If someone requests the item again, a later run picks it for deletion again, even if they are watching it. Remove the tag in Radarr or Sonarr once the files are gone.

### Leaving Soon, --free-up and dry runs

`delete_unmonitor` works the same way in a normal run, with [Leaving Soon](leaving-soon.md) and with `--free-up`. A dry run changes nothing in Radarr or Sonarr and logs each item as `Would have unmonitored and deleted the files of ...`.
