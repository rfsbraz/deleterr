# Quality Rules

Deleterr can match a title by the file quality Radarr and Sonarr already keep: resolution, video codec and bitrate. The same fields work in two ways:

- **`exclude.quality`** protects a matching title.
- **`quality`** on the library limits deletion to matching titles.

A library that leaves both out behaves as before. No extra Radarr or Sonarr calls are made.

## Configuration

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    last_watched_threshold: 365
    quality:
      resolutions: ["2160p"]  # Only 4K copies can be deleted
    exclude:
      quality:
        min_bitrate: 40000    # Keep high-bitrate files such as remuxes
```

| Property | Type | Default | Description |
|----------|------|---------|-------------|
| `quality.resolutions` | array[string] | `[]` | Only delete files with these resolutions |
| `quality.video_codecs` | array[string] | `[]` | Only delete files with these video codecs |
| `quality.min_bitrate` | integer | unset | Only delete files at or above this video bitrate, in kbps |
| `quality.max_bitrate` | integer | unset | Only delete files at or below this video bitrate, in kbps |
| `exclude.quality.resolutions` | array[string] | `[]` | Keep files with these resolutions |
| `exclude.quality.video_codecs` | array[string] | `[]` | Keep files with these video codecs |
| `exclude.quality.min_bitrate` | integer | unset | Keep files at or above this video bitrate, in kbps |
| `exclude.quality.max_bitrate` | integer | unset | Keep files at or below this video bitrate, in kbps |

A file matches a block when it satisfies every field that is set. A list matches if the file is any of the listed values. `2160p`, `4k` and `3840x2160` are the same resolution. `4320p`, `8k` and `7680x4320` are the same resolution, and they are not treated as 4K. `hevc`, `h265` and `x265` are the same codec, as are `h264`, `x264` and `avc`.

## Where the values come from

Radarr stores them on the movie file. Sonarr stores them on each episode file. Deleterr reads `mediaInfo.resolution`, `mediaInfo.videoCodec` and `mediaInfo.videoBitrate`. If the listing does not include the movie file, Deleterr asks Radarr for that file. Resolution can fall back to the Arr quality definition when MediaInfo has none.

Config bitrate is kbps. Radarr and Sonarr store `mediaInfo.videoBitrate` in bits per second, and Deleterr converts that to kbps before comparing.

## Movies and shows

- A movie has one file, so that file is the match.
- For a TV show, `exclude.quality` keeps the whole show if **any** episode file matches. `quality` deletes the show only when **every** episode file matches.

## When file info is missing

If Deleterr cannot read the needed file info, or a title has no files, it keeps the title. A failed lookup never causes a deletion.

## Force delete and Leaving Soon

A title marked with [`include`](force-delete.md) still has to pass `exclude.quality` and the library `quality` limit. Leaving Soon uses the same candidate list, so a title those rules keep is not tagged.

## Examples

**Delete 4K copies sooner, leave 1080p alone:**

```yaml
quality:
  resolutions: ["2160p", "4k"]
sort:
  field: size
  order: desc
```

**Never delete remuxes.** Remuxes usually have a much higher video bitrate than a typical encode:

```yaml
exclude:
  quality:
    min_bitrate: 40000
```

**Only delete HEVC files under 15 Mbps:**

```yaml
quality:
  video_codecs: ["hevc", "x265"]
  max_bitrate: 15000
```
