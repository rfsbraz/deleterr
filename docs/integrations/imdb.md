# IMDb Lists

Protect media that appears on public [IMDb](https://www.imdb.com/) lists. Deleterr reads lists the same way [Kometa](https://kometa.wiki/en/stable/files/builders/imdb/builders/) does: through IMDb's GraphQL API with pagination. No IMDb account or API key is required.

## Prerequisites

- The list must be **public** (private lists cannot be read)
- Use a list URL or the list id (`ls…`)

## Setup

Add IMDb exclusions under a library's `exclude` block. There is no global credentials section.

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    exclude:
      imdb:
        lists:
          - "https://www.imdb.com/list/ls006405458/"
          - "ls005526372"
```

## Configuration Options

| Option | Default | Description |
|--------|---------|-------------|
| `max_items_per_list` | `1000` | Maximum items to fetch from each list |
| `lists` | `[]` | IMDb list URLs or bare list IDs (`ls…`) |

## URL Format

```
https://www.imdb.com/list/<list_id>/
```

Examples:

- `https://www.imdb.com/list/ls006405458/`
- `ls006405458`

## How Matching Works

Movies and TV shows are matched by **IMDb ID** (`imdbId` from Radarr/Sonarr). Items are fetched in pages of 100 and capped at `max_items_per_list`.

If a list cannot be fetched (HTTP error, WAF block, missing list, or private list), Deleterr skips that library for the run instead of treating the list as empty. That keeps protected titles from being deleted when exclusions cannot be verified.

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
      imdb:
        max_items_per_list: 2000
        lists:
          - "https://www.imdb.com/list/ls006405458/"
          - "ls005526372"

  - name: "TV Shows"
    sonarr: "Sonarr"
    series_type: "standard"
    action_mode: "delete"
    last_watched_threshold: 90
    added_at_threshold: 180
    max_actions_per_run: 20
    exclude:
      imdb:
        lists:
          - "https://www.imdb.com/list/ls006405458/"
```

## With Leaving Soon

`exclude.imdb` applies to [Leaving Soon](../features/leaving-soon.md) the same way as to normal deletion. A title on a list is never tagged, previewed or deleted.

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    last_watched_threshold: 90
    exclude:
      imdb:
        lists:
          - "https://www.imdb.com/list/ls006405458/"
    leaving_soon:
      collection:
        name: "Leaving Soon"
```

## Tips

- Prefer a public curated list you already maintain for Radarr/Sonarr imports.
- Set `max_items_per_list` higher for very large lists.
- Enable `LOG_LEVEL: DEBUG` to confirm which items match your lists.
- If you already import the same list into MDBList, you can keep using [`exclude.mdblist`](mdblist.md); direct IMDb support removes the need for an MDBList account for this use case.

See [Configuration Reference](../CONFIGURATION.md) for the full field reference.
