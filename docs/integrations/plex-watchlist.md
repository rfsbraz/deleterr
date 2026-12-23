# Plex Watchlists

Protect media that someone has added to a Plex watchlist. When `exclude.plex_watchlist` is true, Deleterr keeps a title if it is on the watchlist of the Plex token owner or of a Plex friend who has access to your server and whose watchlist that account can read.

The option is off by default. Configs that omit it behave as before.

## Setup

No extra API key is required. Deleterr uses the existing `plex.token`.

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    exclude:
      plex_watchlist: true
```

## Whose watchlists are covered

Plex does not give one server token a complete view of every account that can open the library.

| Account | Covered? |
|---------|----------|
| Token owner | Yes |
| Plex friend with access to the server whose watchlist is visible to the owner | Yes |
| Plex friend whose watchlist is private | No. Plex can return an empty list, and Deleterr cannot tell that from a truly empty watchlist |
| Plex friend without access to the server | No. Their watchlist is not read |
| Shared user who is not a Plex friend | No |
| Managed / restricted Plex Home user | No. Those accounts have no Discover watchlist |

Friends need **Friends' Watchlists** set to Friends or Friends of Friends in Plex privacy settings. Shared users who should be covered need to be friends with the token owner.

If Deleterr cannot list friends, cannot check who has access to the server, or cannot read a watchlist it tried to fetch, it skips that library for the run instead of treating the watchlist as empty. That keeps protected titles from being deleted when the exclusion cannot be verified.

## Matching

Movies and shows are matched by TMDB, TVDB, IMDb, and Plex GUID. Provider IDs on the Plex library item are checked as well, so a title can still match when Radarr or Sonarr is missing that ID.

## Full Example

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    last_watched_threshold: 90
    added_at_threshold: 180
    max_actions_per_run: 20
    exclude:
      plex_watchlist: true

  - name: "TV Shows"
    sonarr: "Sonarr"
    series_type: "standard"
    action_mode: "delete"
    last_watched_threshold: 90
    added_at_threshold: 180
    max_actions_per_run: 20
    exclude:
      plex_watchlist: true
```

## With Leaving Soon

`exclude.plex_watchlist` applies to [Leaving Soon](../features/leaving-soon.md) the same way as to normal deletion. A title on a readable watchlist is never tagged, previewed or deleted.

See [Configuration Reference](../CONFIGURATION.md) for the full field reference.
