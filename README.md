# Deleterr

[![CI](https://github.com/rfsbraz/deleterr/actions/workflows/ci.yml/badge.svg)](https://github.com/rfsbraz/deleterr/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Docker Pulls](https://img.shields.io/docker/pulls/rfsbraz/deleterr)](https://hub.docker.com/r/rfsbraz/deleterr)
[![GitHub Release](https://img.shields.io/github/v/release/rfsbraz/deleterr)](https://github.com/rfsbraz/deleterr/releases)

**Intelligent media library cleanup for Plex.**

**This is an AI-friendly project.** Ask your agent to configure Deleterr on your home server. For example:

```text
Set up Deleterr on my home server with Docker, using my Plex, Radarr, Sonarr and Tautulli. Delete movies nobody has watched in a year, keep anything tagged "keep", and never split a franchise. Keep dry_run on and show me what would be deleted before anything changes.
```

The [agent guide](https://rfsbraz.github.io/deleterr/agents/) has the setup skill, more example requests and [llms.txt](https://rfsbraz.github.io/deleterr/llms.txt).

Deleterr uses Radarr, Sonarr, and Tautulli or Tracearr to identify and delete media files based on user-specified criteria like watch history, age, and streaming availability.

## Key Features

- **Smart Exclusions** - Protect content by genre, actor, collection, streaming availability (JustWatch), Trakt lists, file quality, and more
- **Keep Collections Together** - Optionally treat a Plex collection (a film franchise) as one unit, deleted only when every movie in it qualifies
- **Watch-Based Rules** - Delete only unwatched content, or content not watched in X days
- **Multi-Instance Support** - Manage multiple Radarr/Sonarr instances (regular + 4K libraries)
- **Dry Run Mode** - Preview what would be deleted before enabling real deletions
- **Leaving Soon Collections** - Warn users before content is removed with Plex collections and notifications
- **Built-in Scheduler** - Runs on a schedule automatically (daily, weekly, or custom cron)

## Documentation

- **[Getting Started](https://rfsbraz.github.io/deleterr/getting-started)** - Docker setup and first run
- **[Configuration Reference](https://rfsbraz.github.io/deleterr/CONFIGURATION)** - All settings explained
- **[Templates](https://rfsbraz.github.io/deleterr/templates)** - Copy-paste ready configurations

## WARNING

* **DO NOT USE THIS WITH MEDIA CONTENT YOU CAN'T AFFORD TO LOSE**
* Turn on the recycle bin in your Sonarr/Radarr settings if you want to be able to recover deleted files (not recommended for remote mounts)

## Quick Start

### Docker Compose

Deleterr includes a built-in scheduler that runs automatically. Here's an example that runs weekly:

```yaml
services:
  deleterr:
    image: ghcr.io/rfsbraz/deleterr:latest
    container_name: deleterr
    environment:
      LOG_LEVEL: INFO
    volumes:
      - ./config:/config
    restart: unless-stopped
```

By default, Deleterr runs weekly on Monday at 3 AM. Configure the schedule in your `settings.yaml`:

```yaml
scheduler:
  schedule: "weekly"  # Monday at 3 AM (default)
  # schedule: "0 3 * * *"  # Daily at 3 AM
  # schedule: "0 3 * * 0,3"  # Mondays and Thursdays at 3 AM
```

Numeric day-of-week values use `0` for Monday and `6` for Sunday. Named days such as `sun` keep the usual weekday names.

### Portainer

When deploying with Portainer, you may encounter a bind mount error like:
```
Error response from daemon: Bind mount failed: '/path/to/config' does not exist
```

This happens because Portainer (unlike `docker-compose` CLI) does not automatically create host directories for bind mounts.

**Option 1: Enable "Create path on host" in Portainer (Recommended)**

When adding the stack in Portainer:
1. Go to **Stacks** → **Add stack**
2. After pasting your compose file, scroll down to **Advanced options**
3. Enable **"Create path on host if it doesn't exist"** (available in Portainer CE 2.19+ / BE 2.16+)

**Option 2: Create directories manually**

Before deploying the stack, SSH into your server and create the required directories:

```bash
mkdir -p /path/to/your/deleterr/config
```

Then use absolute paths in your stack:

```yaml
services:
  deleterr:
    image: ghcr.io/rfsbraz/deleterr:latest
    container_name: deleterr
    environment:
      LOG_LEVEL: INFO
    volumes:
      - /path/to/your/deleterr/config:/config
    restart: unless-stopped
```

**Option 3: Use named volumes**

Named volumes are automatically created by Docker and don't require host directories:

```yaml
services:
  deleterr:
    image: ghcr.io/rfsbraz/deleterr:latest
    container_name: deleterr
    environment:
      LOG_LEVEL: INFO
    volumes:
      - deleterr_config:/config
    restart: unless-stopped

volumes:
  deleterr_config:
```

> **Note**: With named volumes, you'll need to place your `settings.yaml` file inside the volume. You can do this by first starting the container, then copying the file using `docker cp settings.yaml deleterr:/config/settings.yaml`.

### Docker CLI

Set your settings file in `config/settings.yaml` and run:

```bash
docker run -v ./config:/config ghcr.io/rfsbraz/deleterr:latest
```

For a one-time run (no scheduler), add `--run-once`:

```bash
docker run -v ./config:/config ghcr.io/rfsbraz/deleterr:latest --run-once
```

Installing on Unraid? See [Install on Unraid](#install-on-unraid) to install from Community Applications.

## deleterr, Maintainerr, or Janitorr?

[Maintainerr](https://github.com/Maintainerr/Maintainerr) and [Janitorr](https://github.com/Schaka/janitorr) do the same job. Maintainerr facts were checked against Maintainerr v3.30.2 (its README and [docs](https://docs.maintainerr.info/)). Janitorr facts were checked against its [README on main](https://github.com/Schaka/janitorr/blob/main/README.md) on 23 November 2026, at commit [30e8f8f](https://github.com/Schaka/janitorr/commit/30e8f8f9c813c4b87313a8e81256d5bb858eceb2), which matches release [v2.2.2](https://github.com/Schaka/janitorr/releases/tag/v2.2.2).

| Feature | Deleterr | Maintainerr | Janitorr |
| --- | --- | --- | --- |
| Plex | Yes | Yes | No |
| Jellyfin | No | Yes | Yes |
| Emby | No | Yes | Yes |
| Web UI | No | Yes | No |
| YAML config | Yes, the whole setup | Rule import and export | Yes, the whole setup |
| Dry run | Yes, on by default | No dedicated switch | Yes, on by default |
| Leaving soon | Yes, Plex collections | Yes, including a Plex home shelf | Yes, on the Jellyfin home screen |
| Seerr | Yes | Yes | Yes |
| Ombi | No | Yes | No |
| Disk-space-aware deletion | Yes | Yes | Yes |
| Trakt, MDBList, or JustWatch list exclusions | Yes | No | No |
| Actions other than delete | Partly (unmonitor and delete files) | Yes (unmonitor, quality profile, overlays) | No |
| Watch history | Tautulli, Tracearr, or Plex | Media server, plus Tautulli, Streamystats, or Tracearr | Optional, via Jellystat, Streamystats, or janitorr-stats |

Janitorr's README says Emby is implemented and tested, but the author does not use Emby and relies on bug reports for it. The README also says Janitorr does not delete items after they were watched.

Pick **Maintainerr** if you:

- want a web UI to build rules, browse collections and test a rule against a title
- run Jellyfin or Emby and want a web UI (Deleterr only works with Plex)
- use Ombi, or want rules based on Sportarr or Streamystats
- want actions that keep the files, such as a quality profile change, or poster overlays

Pick **Deleterr** if you:

- want your whole setup in one YAML file you can keep in Git and review like code
- want exclusions from Trakt lists, MDBList lists or JustWatch streaming availability
- want a dry run switch: `dry_run` is on by default and logs what would be deleted without deleting anything

Pick **Janitorr** if you:

- run Jellyfin or Emby and want the setup in a YAML file, without a web UI
- want disk-space-aware deletion, tag-based delete schedules, or season-by-season TV cleanup
- want a Leaving Soon collection on the Jellyfin home screen

Deleterr and Maintainerr can put titles in a Plex collection for a grace period before removing them. Janitorr can show a Leaving Soon collection on the Jellyfin home screen. All three work with Seerr.

## Install on Unraid

Deleterr is available in Unraid Community Applications. Open the **Apps** tab, search for **Deleterr**, and install it from [Community Applications](https://ca.unraid.net/apps/deleterr-1o9d2r40bg7au4).

1. Open the **Apps** tab and search for **Deleterr**.
2. Open the Deleterr listing and click **Install**.
3. Confirm the **Config** host path (default `/mnt/user/appdata/deleterr`). This is `/config` in the container. Logs go in `logs/` under that path.
4. Set **Timezone** if you want container time to match the server. The scheduler timezone is set in `settings.yaml`.
5. Click **Apply**.

### Alternative: user template

If Community Applications is unavailable, install the repository template as a user template instead.

1. Copy [templates/deleterr.xml](templates/deleterr.xml) to `/boot/config/plugins/dockerMan/templates-user/deleterr.xml` on your Unraid server.
2. Open the **Docker** tab and click **Add Container**.
3. Select **deleterr** from the **Template** dropdown.
4. Confirm the **Config** host path, **Timezone**, and other fields as above.
5. Click **Apply**.

### Add settings.yaml

The container reads `/config/settings.yaml`. If that file is missing, Deleterr logs an error and stays idle.

1. Copy [config/settings.yaml.example](config/settings.yaml.example) to `/mnt/user/appdata/deleterr/settings.yaml` on the Unraid server.
2. Edit that file. Set your Plex, Radarr, and/or Sonarr URLs and keys. Use the Unraid host IP, or another container name if they share a custom network. On the default bridge network, `localhost` inside the container is not your Unraid server.
3. Remove the instances and optional services you do not run before the first start, and keep `dry_run: true`.
4. Also remove any library that names an instance you removed.
5. Restart the container.

The app pulls `rfsbraz/deleterr:latest` from Docker Hub (the same image is on GitHub Container Registry). The built-in scheduler is on by default and runs weekly at 3 AM UTC. Set `scheduler.timezone` in `settings.yaml` to use local time.

## Leaving Soon: Give Users Time to Watch

The **Leaving Soon** feature implements a "death row" pattern that warns users before content is removed:

1. **First run**: Items matching deletion criteria are tagged with a "Leaving Soon" collection/label
2. **Users get notified**: Via email, Discord, Slack, or Telegram with a list of expiring content
3. **Grace period**: Users can watch the content before the next scheduled run
4. **Next run**: Previously tagged items are deleted, new candidates are tagged

This creates a Netflix-like experience where users see what's leaving and can prioritize their watchlist.

You can also keep an item by removing it from Leaving Soon in Plex before the next run. If you configured both a collection and a label, remove the item from both. That is not a permanent exclusion. The [Leaving Soon](https://rfsbraz.github.io/deleterr/features/leaving-soon/) docs describe when Deleterr can tag the item again.

```yaml
# Example: Enable Leaving Soon with notifications
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    max_actions_per_run: 20
    leaving_soon:
      collection:
        name: "Leaving Soon"
      labels:
        name: "leaving-soon"
        # days_left: true  # Optional leaving-<N>d labels for Kometa "Leaving in N days" overlays

notifications:
  leaving_soon:
    subject: "Content leaving your Plex server soon!"
    email:
      smtp_server: "smtp.gmail.com"
      to_addresses: ["family@example.com"]
```

## Keep Franchises Together

Plex collections group a film series. By default Deleterr can remove one film of a series and leave the rest. Turn on `keep_collections_together` for a movie library to delete a collection only when every movie in it qualifies, and then delete them all at once. One protected or excluded movie keeps the whole collection.

```yaml
libraries:
  - name: "Movies"
    radarr: "Radarr"
    action_mode: "delete"
    last_watched_threshold: 90
    keep_collections_together: true  # off by default
```

It also applies to `--free-up`, which deletes a whole collection or skips it. See [Keep Collections Together](https://rfsbraz.github.io/deleterr/features/collections/) for batch sizes, Leaving Soon and `--free-up` behaviour.

## Keep Entries in Radarr and Sonarr

`action_mode: "delete"` removes an item from Radarr or Sonarr together with its files. With `action_mode: "delete_unmonitor"` Deleterr unmonitors the item and deletes only its files, so the entry stays. With `action_mode: "move"` Deleterr asks Radarr or Sonarr to move the files to `move.root_folder`, then scans Plex so the item stays playable. It works for movies and shows, with Leaving Soon and with `--free-up`. See [Action Modes](https://rfsbraz.github.io/deleterr/features/action-modes/).

## Let Your AI Agent Write the Config

Describe what you want deleted in plain words and let your agent write the `settings.yaml`. The `deleterr-config` [agent skill](skills/deleterr-config/SKILL.md) lists your real libraries, tags and profiles with `--inventory`, drafts the config, checks it with `--validate`, runs a dry-run report and shows you the list. It keeps `dry_run: true` until you say otherwise.

```text
Install the deleterr-config skill from https://github.com/rfsbraz/deleterr/tree/main/skills/deleterr-config
```

Other installs, the [recipes](https://rfsbraz.github.io/deleterr/recipes) and the rest are in the [agent guide](https://rfsbraz.github.io/deleterr/agents).

## Configuration

Deleterr is configured via a YAML file. An example configuration file, `settings.example.yaml`, is provided. Copy this file to `settings.yaml` and adjust the settings as needed. A [JSON Schema](https://rfsbraz.github.io/deleterr/settings.schema.json) lists every setting, so editors can check the file as you type.

Please refer to the [configuration guide](https://rfsbraz.github.io/deleterr/CONFIGURATION) for a full list of options and their descriptions.

To check a config before a run, use `deleterr --validate` (add `--json` for machine readable output). It checks the file against the schema and the startup rules, then checks that Plex, Tautulli, Radarr and Sonarr answer. It is read only and exits with 1 when something is wrong. `deleterr --inventory` lists the real Plex libraries, tags, quality profiles and Tautulli users and flags names in your config that do not exist. `deleterr --dry-run --report-json /tmp/report.json` writes a JSON dry-run report with what would be deleted, which rule caught each title and what each exclusion kept. After you review that plan, `deleterr --apply /tmp/report.json` deletes or moves only the titles in the file. See the [command line guide](https://rfsbraz.github.io/deleterr/cli).

## Image Availability

The image is available through:

* [GitHub Container Registry](https://github.com/rfsbraz/deleterr/pkgs/container/deleterr): `ghcr.io/rfsbraz/deleterr:<tag>`
* [Docker Hub](https://hub.docker.com/r/rfsbraz/deleterr): `rfsbraz/deleterr:<tag>`

### Tags

* `latest`: The latest stable release
* `edge`: The latest development build (from main branch)
* `X.Y.Z`: A specific version
* `X.Y`: The latest release in the vX.Y series
* `X`: The latest release in the vX series

## Support

If you find this useful and want to support development, you can [buy me a coffee](https://buymeacoffee.com/rfsbraz) - no pressure at all, just a nice way to say thanks.
