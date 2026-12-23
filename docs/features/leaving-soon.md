# Leaving Soon

Deleterr's signature feature - a "death row" pattern that gives users time to watch content before it's deleted.

## How It Works

Unlike traditional cleanup tools that delete content immediately, Deleterr implements a two-phase deletion process:

```mermaid
graph LR
    A[Media matches<br/>deletion criteria] --> B[First Run:<br/>Tag item]
    B --> C[User gets<br/>notification]
    C --> D[Next Run:<br/>Delete item]
```

1. **First run**: Items matching deletion criteria are tagged (added to a Plex collection and/or labeled), but **NOT deleted**
2. **Users are notified**: Email, Discord, Slack, or Telegram alerts inform users about expiring content
3. **Subsequent runs**: Previously tagged items are deleted, new candidates are tagged

This gives your users a "warning period" to watch content before it's removed.

## Configuration

### Basic Setup

Add the `leaving_soon` section to your library configuration:

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    leaving_soon:
      batch_size: 10
      duration: "7d"
      collection:
        name: "Leaving Soon"
```

### Batch Size

| Property | Type | Default | Description |
|----------|------|---------|-------------|
| `batch_size` | integer | `max_actions_per_run` | How many items enter the Leaving Soon collection per cycle |

When `batch_size` is set, `preview_next` is no longer required and can be omitted or set to `0`.

!!! note "max_actions_per_run is ignored"
    When `leaving_soon` is configured, `max_actions_per_run` has no effect on the death row path. Use `batch_size` to control the number of items per cycle instead. If `max_actions_per_run` is explicitly set, Deleterr will log a warning.

### Collections

With `keep_collections_together`, a movie in a Plex collection is only tagged when every movie in that collection qualifies, and the whole collection is tagged in the same batch. See [Keep Collections Together](collections.md).

### Duration

The `duration` property controls how long items stay in the "Leaving Soon" state before deletion. When set, the exact deletion date is displayed in notifications and the Plex collection description, giving users a clear deadline.

| Property | Type | Default | Description |
|----------|------|---------|-------------|
| `duration` | string | *(none)* | How long items stay before deletion. Format: `<number>d` for days or `<number>h` for hours |

**Examples:** `7d` (7 days), `24h` (24 hours), `30d` (30 days)

An item counts as due up to one hour before its duration is up (or half the duration, if that is shorter). A run tags items a few minutes after it starts, so without this the run exactly one duration later would start just short of it and the deletion would slip to the following run.

With `duration` set, a new batch only enters once the current one is cleared. The run that deletes a batch tags nothing new, and the next batch is tagged on the run after it. So one cycle lasts the duration plus one run. For example, with `duration: "7d"` and a daily schedule, a batch tagged on day 0 is deleted on day 7 and the next batch is tagged on day 8.

Deleterr remembers when each item was tagged in `/config/.deleterr_state.json` and keeps a copy in `/config/.deleterr_state.json.bak` after every save. If the state file is damaged, Deleterr reads the copy instead. If neither can be read, it logs an error and starts over, so the timers restart and items can be announced again. The unreadable file is kept as `.deleterr_state.json.reset-<date>` when the new state is first saved.

Timers are stored per library **rule**, not only per Plex library name. A single rule for a library keeps using the library name as its state key (same as older Deleterr versions). When two or more rules target the same Plex library (for example two `TV Shows` entries split by `series_type`), each rule gets an isolated state bucket so one rule's timers and cleanup cannot affect the other.

Ownership of items on the shared Leaving Soon collection comes from those per-rule timers (not from “everything in this Radarr/Sonarr instance”). That way two rules on the same instance do not treat each other’s tagged titles as their own.

Deleterr derives a default key from the Radarr/Sonarr instance and `series_type` when those differ. If two rules would still share the same key (same instance and `series_type`, or an `id` that collides with another rule’s key), set unique `id` values — startup rejects colliding keys. List position is never used as a state key, so reordering `libraries` cannot swap timers between rules.

```yaml
libraries:
  - name: "TV Shows"
    id: "tv-shows-standard"   # required when fingerprints would collide; optional otherwise
    sonarr: "Sonarr"
    series_type: standard
    action_mode: "delete"
    leaving_soon:
      duration: "7d"
      batch_size: 10
      collection:
        name: "Leaving Soon"

  - name: "TV Shows"
    id: "tv-shows-daily"
    sonarr: "Sonarr"
    series_type: daily
    action_mode: "delete"
    leaving_soon:
      duration: "3d"
      batch_size: 5
      collection:
        name: "Leaving Soon"
```

When you remove a sibling rule (or keep a sole rule with an explicit `id`), Deleterr adopts timers from the previous key into the current one so clocks are not reset. Sibling ownership is resolved from those previous keys as well, so a rule that has not run yet still keeps its items after an `id` change. Dry runs simulate that adoption in memory without writing the state file.

If two rules would both adopt the same previous key and that bucket still has timers, startup stops. Move the timers to exactly one rule's state key and remove the old key first. A title already timed by a sibling is not tagged again, even when the rules use different collection or label names. With `keep_collections_together`, a group that includes a sibling-owned movie is not expanded into this rule's batch. Once a saved title leaves this rule's death row, its timer is removed so a later sibling warning cannot be cut short by the old clock.

If Plex cannot be read when Leaving Soon starts, including the initial library lookup, Deleterr leaves the current collection, labels, and timers unchanged for that run. A later successful read does not replace a waiting batch.

If `duration` is not set, Deleterr will try to derive the deletion date from the scheduler interval. If neither is available, notifications will use the generic "next cleanup cycle" text.

### Collection Settings

| Property | Type | Default | Description |
|----------|------|---------|-------------|
| `name` | string | - | Name of the Plex collection to create |

### Label Settings

You can also add labels to items instead of (or in addition to) collections:

```yaml
leaving_soon:
  duration: "7d"
  collection:
    name: "Leaving Soon"
  labels:
    name: "leaving-soon"
```

| Property | Type | Default | Description |
|----------|------|---------|-------------|
| `name` | string | - | Label to apply to items scheduled for deletion |
| `days_left` | boolean | `false` | Also write a per-item `leaving-<N>d` label with the whole days remaining until deletion |

### Days-left labels for Kometa overlays

Set `leaving_soon.labels.days_left: true` together with `leaving_soon.labels.name`. `labels.name` cannot itself be a `leaving-<N>d` countdown label, because each run replaces those labels. Deleterr then writes one extra label per Leaving Soon item, `leaving-<N>d`, where `<N>` is the whole days remaining until that item's deletion deadline. The count uses the same one-hour tolerance as Leaving Soon due-date checks, then floors to whole days and clamps at `0`, so a newly tagged `7d` item starts at `leaving-7d` and deletion day or overdue items show `leaving-0d`. Each run replaces a stale `leaving-<M>d` label so an item never keeps more than one countdown label. The countdown label is removed when the item leaves Leaving Soon (watched, excluded, deleted, or removed from the collection or base label). Labels that do not match `leaving-<N>d` exactly are left alone.

The deadline is the same one notifications and the collection description use: `tagged_at + duration` when `duration` is set, otherwise the next scheduler run. If neither a duration nor a schedule can produce a deadline, Deleterr skips the countdown label and logs why, leaving any previous countdown label unchanged. Turning `days_left` off, or removing `leaving_soon`, does not remove existing `leaving-<N>d` labels.

With `keep_collections_together`, movies that share a Plex collection use the latest due date in that collection. That way a film tagged earlier does not sit at `leaving-0d` while the rest of the collection is still waiting.

When two Leaving Soon rules share a Plex library, each rule writes countdown labels only for the items it owns and leaves a sibling rule's `leaving-<N>d` labels alone.

Countdown labels are written only after Plex confirms the item is on the Leaving Soon death row. If that confirmation read fails, existing countdown labels stay unchanged.

Dry runs never write or remove these labels. The log lists the labels that would change.

```yaml
leaving_soon:
  duration: "7d"
  collection:
    name: "Leaving Soon"
  labels:
    name: "leaving-soon"
    days_left: true
```

Kometa can then draw "Leaving in N days" from those labels. Add one overlay per day you want to show, up to the Leaving Soon duration. Day 0 is `leaving-0d`:

```yaml
overlays:
  leaving_7d:
    overlay:
      name: text(Leaving in 7 days)
      horizontal_offset: 0
      horizontal_align: center
      vertical_offset: 0
      vertical_align: bottom
      font_size: 72
      font_color: "#FFFFFF"
      back_color: "#B00020E6"
      back_width: 1000
      back_height: 150
    plex_search:
      all:
        label: leaving-7d
  leaving_6d:
    overlay:
      name: text(Leaving in 6 days)
      horizontal_offset: 0
      horizontal_align: center
      vertical_offset: 0
      vertical_align: bottom
      font_size: 72
      font_color: "#FFFFFF"
      back_color: "#B00020E6"
      back_width: 1000
      back_height: 150
    plex_search:
      all:
        label: leaving-6d
  leaving_5d:
    overlay:
      name: text(Leaving in 5 days)
      horizontal_offset: 0
      horizontal_align: center
      vertical_offset: 0
      vertical_align: bottom
      font_size: 72
      font_color: "#FFFFFF"
      back_color: "#B00020E6"
      back_width: 1000
      back_height: 150
    plex_search:
      all:
        label: leaving-5d
  leaving_4d:
    overlay:
      name: text(Leaving in 4 days)
      horizontal_offset: 0
      horizontal_align: center
      vertical_offset: 0
      vertical_align: bottom
      font_size: 72
      font_color: "#FFFFFF"
      back_color: "#B00020E6"
      back_width: 1000
      back_height: 150
    plex_search:
      all:
        label: leaving-4d
  leaving_3d:
    overlay:
      name: text(Leaving in 3 days)
      horizontal_offset: 0
      horizontal_align: center
      vertical_offset: 0
      vertical_align: bottom
      font_size: 72
      font_color: "#FFFFFF"
      back_color: "#B00020E6"
      back_width: 1000
      back_height: 150
    plex_search:
      all:
        label: leaving-3d
  leaving_2d:
    overlay:
      name: text(Leaving in 2 days)
      horizontal_offset: 0
      horizontal_align: center
      vertical_offset: 0
      vertical_align: bottom
      font_size: 72
      font_color: "#FFFFFF"
      back_color: "#B00020E6"
      back_width: 1000
      back_height: 150
    plex_search:
      all:
        label: leaving-2d
  leaving_1d:
    overlay:
      name: text(Leaving in 1 day)
      horizontal_offset: 0
      horizontal_align: center
      vertical_offset: 0
      vertical_align: bottom
      font_size: 72
      font_color: "#FFFFFF"
      back_color: "#B00020E6"
      back_width: 1000
      back_height: 150
    plex_search:
      all:
        label: leaving-1d
  leaving_0d:
    overlay:
      name: text(Leaving today)
      horizontal_offset: 0
      horizontal_align: center
      vertical_offset: 0
      vertical_align: bottom
      font_size: 72
      font_color: "#FFFFFF"
      back_color: "#B00020E6"
      back_width: 1000
      back_height: 150
    plex_search:
      all:
        label: leaving-0d
```

If your duration is longer than 7 days, copy another overlay block and change the day number in both the text and the `leaving-<N>d` label.

## User Notifications

Configure notifications to alert users about content leaving soon. See [Notifications](notifications.md) for full setup details.

```yaml
notifications:
  leaving_soon:
    subject: "Content leaving your Plex server soon!"
    email:
      smtp_server: "smtp.gmail.com"
      smtp_port: 587
      smtp_username: !env SMTP_USERNAME
      smtp_password: !env SMTP_PASSWORD
      use_tls: true
      from_address: "plex@yourdomain.com"
      to_addresses:
        - "user1@example.com"
        - "user2@example.com"
```

## Example Workflow

Here's what happens during a typical Deleterr run with Leaving Soon enabled:

### Week 1: First Run

1. Deleterr identifies 15 movies matching deletion criteria
2. Movies are added to the "Leaving Soon" collection in Plex
3. Users receive email notification listing the 15 movies
4. **No deletions occur**

### Week 2: Second Run

1. Deleterr identifies the same 15 movies are still tagged
2. Those 15 movies are **deleted** from Radarr
3. Without `duration`, new movies matching criteria are tagged for the next cycle in this same run, and users receive a notification about them
4. With `duration` set, nothing new is tagged in this run. The next batch is tagged on the following run, so a cycle is the duration plus one run (see [Duration](#duration))

### User Watches a Movie

If a user watches a movie that's in the "Leaving Soon" collection:

1. The watch history is updated in Tautulli
2. On next run, the movie no longer matches the `last_watched_threshold` criteria
3. The movie is **removed** from the "Leaving Soon" collection
4. The movie survives deletion

### Keep an item that is leaving soon

Deleterr only deletes an item that is still in the Leaving Soon collection or still has the Leaving Soon label. The item must also still match your deletion rules.

To keep an item after it has been tagged:

1. Open the Leaving Soon collection in Plex.
2. Remove the item from the collection.
3. If you also configured a Leaving Soon label, remove that label from the item. Deleterr still treats the item as leaving soon if either the collection or the label remains.

The next run does not delete that item.

By default this is not a lasting keep. If the item still matches your deletion rules, Deleterr can add it back when it next looks for new candidates. If you have not set `duration`, that can happen in the same run. If you have set `duration`, it happens after the current batch is cleared.

If you clear every Leaving Soon marker while a duration batch is still waiting, Deleterr treats the batch as cleared and can tag a new batch on that run. When both a collection and a label are configured, emptying only the collection is not enough. The items stay in the batch until the label is removed too.

To make that Plex removal stick without editing YAML, set `respect_manual_removals: true` on the library's `leaving_soon` block:

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    leaving_soon:
      duration: "7d"
      collection:
        name: "Leaving Soon"
      respect_manual_removals: true
```

Plex only reports who is in the collection or label right now. It does not say whether a title was removed or never added. Deleterr compares the titles it tagged, stored in `/config/.deleterr_state.json`, with the current Leaving Soon membership. A title that still has this rule's timer, and is no longer in the collection or label, counts as a manual removal. The timer is cleared after that run, so Deleterr also stores the removal and keeps skipping the title while it still matches the deletion rules. The log line is `Skipped <title> - manually removed from leaving_soon`.

The keep lasts while the title still matches those rules. Once it no longer matches, Deleterr forgets the removal. If the title matches again later, it can be tagged, and you can remove it from Leaving Soon again. Putting the title back into the Leaving Soon collection or label clears the keep and lets the normal death-row cycle continue.

If `keep_collections_together` is on, keeping one movie also holds the rest of that Plex collection. Those movies are not deleted and are not tagged again while the keep lasts. If Plex cannot be searched for a title, or a collection scan or metadata reload fails, Deleterr leaves the keep in place and waits for a later run instead of treating that failure as a reason to tag the title again.

Configs that omit `respect_manual_removals`, or set it to `false`, keep the previous behavior.

To keep the item even after it stops matching, add an [exclusion](exclusions.md). The most direct option is a Plex label listed under `exclude.plex_labels`.

An item marked by an [`include`](force-delete.md) label or tag skips the watch rules, so watching it does not save it. Remove its `include` label or tag before the next run to keep it.

## Tips

### Adjust Thresholds for Your Schedule

Match your thresholds to your Deleterr schedule:

| Schedule | Recommended `last_watched_threshold` |
|----------|--------------------------------------|
| Weekly | 90+ days |
| Daily | 14+ days |
| Monthly | 180+ days |

### Use Plex Home Screen

Pin the "Leaving Soon" collection to your Plex home screen so users see it prominently:

1. In Plex, navigate to the "Leaving Soon" collection
2. Click the three dots menu
3. Select "Add to Home"

### Combine with Disk Thresholds

Leaving Soon works well with [disk thresholds](disk-thresholds.md) - items are only tagged when disk space is low:

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    disk_size_threshold:
      - path: "/data/media"
        threshold: 500GB
    leaving_soon:
      batch_size: 10
      collection:
        name: "Leaving Soon"
```

## Troubleshooting

### Collection Not Appearing in Plex

1. Verify Plex URL and token are correct in your config
2. Check Deleterr logs for Plex API errors
3. Ensure `batch_size` or `preview_next` is greater than 0
4. Run with `dry_run: false` - collections are only created in non-dry-run mode

### Items Not Being Deleted

1. Confirm items were tagged in a previous run
2. Check that items still match deletion criteria
3. Verify `action_mode` is set to `"delete"`, `"delete_unmonitor"` or `"move"`
4. Look for exclusion rules that might be protecting the content
5. Check whether someone removed the item from the Leaving Soon collection or removed its Leaving Soon label
6. If `respect_manual_removals` is true, look for `Skipped <title> - manually removed from leaving_soon`. The title stays skipped while it still matches the deletion rules

### Library Skipped: No Watch History

If the library has watch rules (`watch_status: "unwatched"`, `last_watched_threshold` or `apply_last_watch_threshold_to_collections`) and Tautulli, Tracearr or Plex returns no watch history for a non-empty library, Deleterr skips the library. Nothing is tagged or deleted, because empty history would make every item look unwatched. This is the same check the normal deletion flow uses.

If the library has really never been watched, opt out for that library:

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    last_watched_threshold: 90
    allow_empty_watch_history: true
    leaving_soon:
      collection:
        name: "Leaving Soon"
```

### Notifications Not Sending

See [Notifications Troubleshooting](notifications.md#troubleshooting) for notification-specific issues.
