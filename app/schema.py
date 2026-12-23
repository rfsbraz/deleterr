# encoding: utf-8
"""
Pydantic schema for Deleterr configuration.

This module serves as the single source of truth for:
1. Configuration validation
2. Documentation generation
3. Type hints

Run `python -m scripts.generate_docs` to regenerate documentation from this schema.
"""

import difflib
import types
import typing
from dataclasses import dataclass
from typing import Optional, Literal
from pydantic import BaseModel, Field, StrictInt, field_validator, model_validator


class PlexConfig(BaseModel):
    """Plex server connection settings."""

    url: str = Field(
        ...,
        description="URL of your Plex server",
        json_schema_extra={"example": "http://localhost:32400"},
    )
    token: str = Field(
        ...,
        description="Plex authentication token. [How to get](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/)",
        json_schema_extra={"example": "YOUR_PLEX_TOKEN"},
    )


class TautulliConfig(BaseModel):
    """Tautulli connection settings for watch history tracking."""

    url: str = Field(
        ...,
        description="URL of your Tautulli server",
        json_schema_extra={"example": "http://localhost:8181"},
    )
    api_key: str = Field(
        ...,
        description="Tautulli API key",
        json_schema_extra={"example": "YOUR_TAUTULLI_API_KEY"},
    )


class TracearrConfig(BaseModel):
    """Tracearr connection settings for watch history tracking."""

    url: str = Field(
        ...,
        description="URL of your Tracearr server",
        json_schema_extra={"example": "http://localhost:3000"},
    )
    api_key: str = Field(
        ...,
        description="Tracearr API key (trr_pub_...). Generate it in Settings > Data & API > API.",
        json_schema_extra={"example": "trr_pub_YOUR_TRACEARR_API_KEY"},
    )
    server_name: Optional[str] = Field(
        default=None,
        description="Optional name of the Tracearr-monitored server to query. If omitted, plays from every monitored server are included",
        json_schema_extra={"example": "Plex"},
    )


class RadarrInstance(BaseModel):
    """Radarr instance connection settings."""

    name: str = Field(
        ...,
        description="Identifier for this Radarr instance (used in library config)",
        json_schema_extra={"example": "Radarr"},
    )
    url: str = Field(
        ...,
        description="URL of your Radarr server",
        json_schema_extra={"example": "http://localhost:7878"},
    )
    api_key: str = Field(
        ...,
        description="Radarr API key",
        json_schema_extra={"example": "YOUR_RADARR_API_KEY"},
    )


class SonarrInstance(BaseModel):
    """Sonarr instance connection settings."""

    name: str = Field(
        ...,
        description="Identifier for this Sonarr instance (used in library config)",
        json_schema_extra={"example": "Sonarr"},
    )
    url: str = Field(
        ...,
        description="URL of your Sonarr server",
        json_schema_extra={"example": "http://localhost:8989"},
    )
    api_key: str = Field(
        ...,
        description="Sonarr API key",
        json_schema_extra={"example": "YOUR_SONARR_API_KEY"},
    )


class TraktConfig(BaseModel):
    """Trakt API credentials. Required only for Trakt list exclusions."""

    client_id: str = Field(
        ...,
        description="Trakt client ID. Create an app at [trakt.tv/oauth/applications](https://trakt.tv/oauth/applications)",
        json_schema_extra={"example": "YOUR_TRAKT_CLIENT_ID"},
    )
    client_secret: str = Field(
        ...,
        description="Trakt client secret",
        json_schema_extra={"example": "YOUR_TRAKT_CLIENT_SECRET"},
    )


class MdblistConfig(BaseModel):
    """Mdblist API credentials. Required only for Mdblist list exclusions."""

    api_key: str = Field(
        ...,
        description="Mdblist API key from https://mdblist.com/preferences/",
        json_schema_extra={"example": "YOUR_MDBLIST_API_KEY"},
    )


class JustWatchGlobalConfig(BaseModel):
    """Global JustWatch settings for streaming availability lookups."""

    country: Optional[str] = Field(
        default=None,
        description="ISO 3166-1 alpha-2 country code (e.g., US, GB, DE)",
        json_schema_extra={"example": "US"},
    )
    language: str = Field(
        default="en",
        description="Language code for API responses",
        json_schema_extra={"example": "en"},
    )


class SchedulerConfig(BaseModel):
    """
    Built-in scheduler configuration.

    Provides an alternative to external schedulers like Ofelia or system cron.
    When enabled, Deleterr runs as a long-lived process and executes on the
    configured schedule.
    """

    enabled: bool = Field(
        default=True,
        description="Enable built-in scheduler. Set to false for external schedulers (Ofelia, cron) where Deleterr should run once and exit",
    )
    schedule: str = Field(
        default="weekly",
        description="Cron expression or preset (hourly, daily, weekly, monthly). Examples: 'weekly', '0 3 * * 0' (Monday 3 AM). Numeric day-of-week: 0 is Monday, 6 is Sunday",
        json_schema_extra={"example": "weekly"},
    )
    timezone: str = Field(
        default="UTC",
        description="Timezone for schedule (e.g., 'America/New_York', 'Europe/London')",
        json_schema_extra={"example": "UTC"},
    )
    run_on_startup: bool = Field(
        default=False,
        description="Run immediately when container starts, in addition to scheduled runs",
    )


class DiskSizeThreshold(BaseModel):
    """Disk size threshold configuration."""

    path: str = Field(
        ...,
        description="Path accessible by Sonarr/Radarr to check disk space",
        json_schema_extra={"example": "/data/media"},
    )
    threshold: str = Field(
        ...,
        description="Size threshold. Units: B, KB, MB, GB, TB, PB, EB",
        json_schema_extra={"example": "1TB"},
    )


class SortConfig(BaseModel):
    """Sorting configuration for deletion order."""

    field: str = Field(
        default="title",
        description="Field(s) to sort by. Comma-separated for multi-level sorting. "
                    "Options: title, size, release_year, runtime, added_date, rating, "
                    "seasons, episodes, last_watched. "
                    "Example: 'last_watched,size' sorts by watch status first, then size",
    )
    order: str = Field(
        default="asc",
        description="Sort order(s): asc (ascending), desc (descending). "
                    "Comma-separated to match fields. If fewer orders than fields, "
                    "last order is reused. Example: 'desc,asc' or just 'desc'",
    )

    @model_validator(mode="after")
    def validate_sort_fields(self):
        valid_fields = {"title", "size", "release_year", "runtime", "added_date",
                        "rating", "seasons", "episodes", "last_watched"}
        valid_orders = {"asc", "desc"}

        fields = [f.strip() for f in self.field.split(",")]
        for f in fields:
            if f not in valid_fields:
                raise ValueError(f"Invalid sort field: {f}. Valid: {', '.join(sorted(valid_fields))}")

        orders = [o.strip() for o in self.order.split(",")]
        for o in orders:
            if o not in valid_orders:
                raise ValueError(f"Invalid sort order: {o}. Valid: asc, desc")

        return self


class LeavingSoonCollectionConfig(BaseModel):
    """Configuration for Leaving Soon collection in Plex."""

    name: str = Field(
        default="Leaving Soon",
        description="Name of the collection to create in Plex",
    )
    promote_home: bool = Field(
        default=True,
        description="Promote collection to appear on your Plex Home page",
    )
    promote_shared: bool = Field(
        default=True,
        description="Promote collection to appear on shared users' Home pages (Friends' Home)",
    )


class LeavingSoonLabelConfig(BaseModel):
    """Configuration for Leaving Soon labels in Plex."""

    name: str = Field(
        default="leaving-soon",
        description="Label/tag to add to items scheduled for deletion",
    )
    days_left: bool = Field(
        default=False,
        description="Also write a per-item leaving-<N>d label with whole days remaining "
                    "until deletion, for Kometa overlays. Off by default. Requires labels.name "
                    "(the default leaving-soon label counts). labels.name cannot itself be a "
                    "leaving-<N>d countdown label. Updated each run and removed when "
                    "the item leaves Leaving Soon",
    )

    @model_validator(mode="after")
    def reject_reserved_countdown_name(self):
        """Countdown refresh replaces leaving-<N>d labels, so the base label cannot use that form."""
        if self.days_left and self.name:
            from app.media_cleaner import is_days_left_label

            if is_days_left_label(str(self.name).lower()):
                raise ValueError(
                    "leaving_soon.labels.name cannot be a leaving-<N>d countdown label "
                    "when leaving_soon.labels.days_left is enabled"
                )
        return self


class LeavingSoonConfig(BaseModel):
    """
    Configuration for marking media that is scheduled for deletion.

    Implements a "death row" pattern: items are first tagged to the collection/label,
    then deleted on the next run. This gives users a warning period before deletion.

    First run: Tag preview candidates, no deletions
    Subsequent runs: Delete previously tagged items, then tag new candidates.
    With duration set, the run that deletes a batch tags nothing new; the next batch
    is tagged on the following run, so a cycle is the duration plus one run.
    """

    duration: Optional[str] = Field(
        default=None,
        description="How long items stay in 'Leaving Soon' before deletion. "
                    "Used to display the deletion date in notifications and collection descriptions. "
                    "Examples: '7d', '24h', '30d'. Defaults to schedule interval if not set. "
                    "The next batch is tagged on the run after a batch is deleted, "
                    "so a cycle is the duration plus one run",
        json_schema_extra={"example": "7d"},
    )
    collection: Optional[LeavingSoonCollectionConfig] = Field(
        default=None,
        description="Configuration for the Leaving Soon collection",
    )
    labels: Optional[LeavingSoonLabelConfig] = Field(
        default=None,
        description="Configuration for the Leaving Soon labels",
    )
    batch_size: Optional[int] = Field(
        default=None,
        ge=1,
        description="Number of items to add to the Leaving Soon collection per cycle. "
                    "Defaults to the library's max_actions_per_run if not set",
    )
    respect_manual_removals: bool = Field(
        default=False,
        description="When true, a title Deleterr tagged and someone then removed from the "
                    "Leaving Soon collection and label is skipped while it still matches the "
                    "deletion rules. Default false keeps the previous behavior: the title is "
                    "not deleted on the next run, and Deleterr can tag it again later",
    )


class TraktExclusions(BaseModel):
    """Trakt list exclusions."""

    max_items_per_list: int = Field(
        default=100,
        description="Maximum items to fetch from each Trakt list",
    )
    lists: list[str] = Field(
        default_factory=list,
        description="Trakt list URLs to exclude. Supports official lists (trending, popular) and user lists",
        json_schema_extra={"example": ["https://trakt.tv/movies/trending", "https://trakt.tv/users/justin/lists/imdb-top-rated-movies"]},
    )


class MdblistExclusions(BaseModel):
    """Mdblist list exclusions."""

    max_items_per_list: int = Field(
        default=1000,
        description="Maximum items to fetch from each Mdblist list",
    )
    lists: list[str] = Field(
        default_factory=list,
        description="Mdblist list URLs to exclude",
        json_schema_extra={"example": ["https://mdblist.com/lists/username/listname"]},
    )


class ImdbExclusions(BaseModel):
    """IMDb list exclusions. No API key required; lists must be public."""

    # StrictInt rejects bools (Pydantic otherwise coerces True→1 / False→0).
    max_items_per_list: StrictInt = Field(
        default=1000,
        ge=1,
        description="Maximum items to fetch from each IMDb list",
    )
    lists: list[str] = Field(
        default_factory=list,
        description="IMDb list URLs or list IDs (ls…) to exclude. Lists must be public",
        json_schema_extra={
            "example": [
                "https://www.imdb.com/list/ls006405458/",
                "ls006405458",
            ]
        },
    )


class JustWatchExclusions(BaseModel):
    """JustWatch streaming availability exclusions."""

    country: Optional[str] = Field(
        default=None,
        description="Override global country setting for this library",
        json_schema_extra={"example": "US"},
    )
    language: Optional[str] = Field(
        default=None,
        description="Override global language setting for this library",
    )
    available_on: Optional[list[str]] = Field(
        default=None,
        description="Exclude media available on these providers. Use ['any'] for any service. Mutually exclusive with not_available_on",
        json_schema_extra={"example": ["netflix", "disneyplus"]},
    )
    not_available_on: Optional[list[str]] = Field(
        default=None,
        description="Exclude media NOT available on these providers. Mutually exclusive with available_on",
        json_schema_extra={"example": ["any"]},
    )

    @model_validator(mode="after")
    def check_mutual_exclusivity(self):
        if self.available_on and self.not_available_on:
            raise ValueError("available_on and not_available_on are mutually exclusive")
        return self


class SeerrConfig(BaseModel):
    """Seerr/Overseerr connection settings for request-based exclusions."""

    url: str = Field(
        ...,
        description="URL of your Seerr (or Overseerr) server",
        json_schema_extra={"example": "http://localhost:5055"},
    )
    api_key: str = Field(
        ...,
        description="Seerr API key. Found in Seerr Settings → General",
        json_schema_extra={"example": "YOUR_SEERR_API_KEY"},
    )


class ProtectUnwatchedRequesters(BaseModel):
    """
    Protect content that hasn't been watched by the person who requested it via Seerr/Overseerr.

    Combines Seerr request data with Tautulli per-user watch history.
    If the requester hasn't watched the content yet, it's protected from deletion.
    """

    enabled: bool = Field(
        default=True,
        description="Enable requester watch protection",
    )
    min_request_age_days: int = Field(
        default=0,
        description="Grace period: always protect requests younger than this many days, regardless of watch status",
    )
    max_protection_days: Optional[int] = Field(
        default=None,
        description="Expiry: allow deletion after this many days regardless of watch status. If not set, protection never expires",
    )
    user_mapping: dict[str, str] = Field(
        default_factory=dict,
        description="Manual mapping from Seerr username to Tautulli username, for cases where usernames differ between systems",
        json_schema_extra={"example": {"seerr_user": "tautulli_user"}},
    )


class SeerrExclusions(BaseModel):
    """Seerr/Overseerr request-based exclusions."""

    mode: Literal["exclude", "include_only"] = Field(
        default="exclude",
        description="How to handle requested media. `exclude` protects requested items from deletion. `include_only` deletes ONLY requested items",
    )
    users: list[str] = Field(
        default_factory=list,
        description="Only consider requests from these users (username, email, or Plex username). If empty, all requests are considered",
        json_schema_extra={"example": ["user1", "admin"]},
    )
    include_pending: bool = Field(
        default=True,
        description="Whether to include pending (not yet approved) requests",
    )
    request_status: list[str] = Field(
        default_factory=list,
        description="Only consider requests with these statuses: `pending`, `approved`, `declined`. If empty, all statuses are considered",
        json_schema_extra={"example": ["approved"]},
    )
    min_request_age_days: int = Field(
        default=0,
        description="Only consider requests older than this many days",
    )
    update_status: bool = Field(
        default=False,
        description="After deletion, mark the media as deleted in Seerr so it can be requested again",
    )
    protect_unwatched_requesters: Optional[ProtectUnwatchedRequesters] = Field(
        default=None,
        description="Protect content that hasn't been watched by the requester. "
                    "Combines Seerr request data with Tautulli per-user watch history",
    )


class QualityRules(BaseModel):
    """Match files by resolution, video codec and bitrate from Radarr or Sonarr file info."""

    resolutions: list[str] = Field(
        default_factory=list,
        description="Resolutions to match, such as 4320p, 2160p, 1080p, 8k, 4k or 1920x1080. A file matches if its resolution is in this list",
        json_schema_extra={"example": ["2160p", "1080p"]},
    )
    video_codecs: list[str] = Field(
        default_factory=list,
        description="Video codecs to match, such as hevc, h265, x265, h264, x264 or av1. Names that mean the same codec are treated as equal",
        json_schema_extra={"example": ["hevc", "av1"]},
    )
    min_bitrate: Optional[int] = Field(
        default=None,
        ge=0,
        description="Match files whose video bitrate is at least this many kbps. Remuxes usually sit well above a typical encode",
        json_schema_extra={"example": 40000},
    )
    max_bitrate: Optional[int] = Field(
        default=None,
        ge=0,
        description="Match files whose video bitrate is at most this many kbps",
        json_schema_extra={"example": 15000},
    )

    @model_validator(mode="after")
    def min_bitrate_not_above_max(self):
        if (
            self.min_bitrate is not None
            and self.max_bitrate is not None
            and self.min_bitrate > self.max_bitrate
        ):
            raise ValueError("min_bitrate cannot be greater than max_bitrate")
        return self


class RadarrExclusions(BaseModel):
    """Radarr-specific exclusions. Only applies to movie libraries."""

    tags: list[str] = Field(
        default_factory=list,
        description="Radarr tags to exclude (case-insensitive)",
        json_schema_extra={"example": ["4K", "keep", "favorite"]},
    )
    quality_profiles: list[str] = Field(
        default_factory=list,
        description="Quality profiles to exclude (exact match)",
        json_schema_extra={"example": ["Remux-2160p", "Bluray-2160p"]},
    )
    paths: list[str] = Field(
        default_factory=list,
        description="Paths to exclude (substring match)",
        json_schema_extra={"example": ["/data/media/4k"]},
    )
    monitored: Optional[bool] = Field(
        default=None,
        description="True to exclude monitored movies, False to exclude unmonitored",
    )


class SonarrExclusions(BaseModel):
    """Sonarr-specific exclusions. Only applies to TV show libraries."""

    status: list[str] = Field(
        default_factory=list,
        description="Sonarr series status to exclude: continuing, ended, upcoming, deleted",
        json_schema_extra={"example": ["continuing", "upcoming"]},
    )
    tags: list[str] = Field(
        default_factory=list,
        description="Sonarr tags to exclude (case-insensitive)",
        json_schema_extra={"example": ["4K", "keep", "favorite"]},
    )
    quality_profiles: list[str] = Field(
        default_factory=list,
        description="Quality profiles to exclude (exact match)",
        json_schema_extra={"example": ["Remux-2160p", "Bluray-2160p"]},
    )
    paths: list[str] = Field(
        default_factory=list,
        description="Paths to exclude (substring match)",
        json_schema_extra={"example": ["/data/media/4k"]},
    )
    monitored: Optional[bool] = Field(
        default=None,
        description="True to exclude monitored shows, False to exclude unmonitored",
    )


class Exclusions(BaseModel):
    """Exclusion rules to protect media from deletion."""

    titles: list[str] = Field(
        default_factory=list,
        description="Exact titles to exclude",
        json_schema_extra={"example": ["Forrest Gump", "The Godfather"]},
    )
    plex_labels: list[str] = Field(
        default_factory=list,
        description="Plex labels to exclude",
        json_schema_extra={"example": ["favorite", "keep"]},
    )
    genres: list[str] = Field(
        default_factory=list,
        description="Genres to exclude",
        json_schema_extra={"example": ["documentary", "horror"]},
    )
    collections: list[str] = Field(
        default_factory=list,
        description="Collections to exclude",
        json_schema_extra={"example": ["Marvel Cinematic Universe"]},
    )
    actors: list[str] = Field(
        default_factory=list,
        description="Actors to exclude",
        json_schema_extra={"example": ["Tom Hanks", "Brad Pitt"]},
    )
    producers: list[str] = Field(
        default_factory=list,
        description="Producers to exclude",
        json_schema_extra={"example": ["Steven Spielberg"]},
    )
    directors: list[str] = Field(
        default_factory=list,
        description="Directors to exclude",
        json_schema_extra={"example": ["Christopher Nolan"]},
    )
    writers: list[str] = Field(
        default_factory=list,
        description="Writers to exclude",
        json_schema_extra={"example": ["Aaron Sorkin"]},
    )
    studios: list[str] = Field(
        default_factory=list,
        description="Studios to exclude",
        json_schema_extra={"example": ["Studio Ghibli", "A24"]},
    )
    release_years: int = Field(
        default=0,
        description="Exclude media released within last X years",
        json_schema_extra={"example": 2},
    )
    trakt: Optional[TraktExclusions] = Field(
        default=None,
        description="Trakt list exclusions",
    )
    mdblist: Optional[MdblistExclusions] = Field(
        default=None,
        description="Mdblist list exclusions",
    )
    imdb: Optional[ImdbExclusions] = Field(
        default=None,
        description="IMDb list exclusions (public lists; no API key required)",
    )
    justwatch: Optional[JustWatchExclusions] = Field(
        default=None,
        description="JustWatch streaming availability exclusions",
    )
    radarr: Optional[RadarrExclusions] = Field(
        default=None,
        description="Radarr-specific exclusions (movies only)",
    )
    sonarr: Optional[SonarrExclusions] = Field(
        default=None,
        description="Sonarr-specific exclusions (TV shows only)",
    )
    seerr: Optional[SeerrExclusions] = Field(
        default=None,
        description="Seerr/Overseerr request-based exclusions",
    )
    plex_watchlist: bool = Field(
        default=False,
        description="When true, protect media that is on the Plex watchlist of the token owner "
                    "or of a Plex friend who has access to the server and whose watchlist is visible to that account. "
                    "Default false keeps existing configs unchanged",
    )
    quality: Optional[QualityRules] = Field(
        default=None,
        description="Protect titles whose files match these resolution, video codec and bitrate rules. "
                    "Read from the file info Radarr and Sonarr already keep. For a TV show, a match on any episode file keeps the whole show",
    )


class RadarrInclusions(BaseModel):
    """Radarr tags that mark movies for deletion. Only applies to movie libraries."""

    tags: list[str] = Field(
        default_factory=list,
        description="Radarr tags that mark a movie for deletion (case-insensitive)",
        json_schema_extra={"example": ["remove"]},
    )


class SonarrInclusions(BaseModel):
    """Sonarr tags that mark shows for deletion. Only applies to TV show libraries."""

    tags: list[str] = Field(
        default_factory=list,
        description="Sonarr tags that mark a show for deletion (case-insensitive)",
        json_schema_extra={"example": ["remove"]},
    )


class Inclusions(BaseModel):
    """Force-delete rules that mark media for deletion. Exclusions still win."""

    plex_labels: list[str] = Field(
        default_factory=list,
        description="Plex labels that mark a title for deletion (case-insensitive)",
        json_schema_extra={"example": ["remove"]},
    )
    radarr: Optional[RadarrInclusions] = Field(
        default=None,
        description="Radarr tags that mark a movie for deletion (movies only)",
    )
    sonarr: Optional[SonarrInclusions] = Field(
        default=None,
        description="Sonarr tags that mark a show for deletion (TV shows only)",
    )


class MoveConfig(BaseModel):
    """Where action_mode `move` sends media, and the optional later delete from that folder."""

    root_folder: str = Field(
        ...,
        description="Archive root folder that already exists in the Radarr or Sonarr instance. Matched items are moved here",
        json_schema_extra={"example": "/data/archive/movies"},
    )
    last_watched_threshold: Optional[int] = Field(
        default=None,
        description="Days since last watch before an item already in the archive root folder is deleted. Same-library second stage",
        json_schema_extra={"example": 365},
    )
    added_at_threshold: Optional[int] = Field(
        default=None,
        description="Days since added before an item already in the archive root folder is deleted. Same-library second stage",
        json_schema_extra={"example": 365},
    )


class LibraryConfig(BaseModel):
    """Configuration for a Plex library."""

    name: str = Field(
        ...,
        description="Name of the Plex library (must match exactly)",
        json_schema_extra={"example": "Movies"},
    )
    id: Optional[str] = Field(
        default=None,
        description="Optional stable id for this library rule. Required (and must be "
                    "unique) when multiple leaving_soon rules share a Plex library name "
                    "and the same Radarr/Sonarr instance and series_type; otherwise "
                    "timers would collide. When omitted and fingerprints differ, "
                    "Deleterr derives a key from the instance and series_type",
        json_schema_extra={"example": "tv-shows-daily"},
    )
    radarr: Optional[str] = Field(
        default=None,
        description="Name of the Radarr instance to use. Mutually exclusive with sonarr",
        json_schema_extra={"example": "Radarr"},
    )
    sonarr: Optional[str] = Field(
        default=None,
        description="Name of the Sonarr instance to use. Mutually exclusive with radarr",
        json_schema_extra={"example": "Sonarr"},
    )
    series_type: Literal["standard", "anime", "daily"] = Field(
        default="standard",
        description="Series type filter for Sonarr libraries",
    )
    action_mode: Literal["delete", "delete_unmonitor", "move"] = Field(
        ...,
        description=(
            "Action to perform on matching media. `delete` removes the item and its files from Radarr/Sonarr. "
            "`delete_unmonitor` unmonitors the item and deletes only its files, so the entry stays in Radarr/Sonarr. "
            "`move` sends the item to `move.root_folder` and leaves it playable in Plex"
        ),
    )
    move: Optional[MoveConfig] = Field(
        default=None,
        description="Required when action_mode is `move`. `root_folder` must already exist in the Radarr or Sonarr instance",
    )
    root_folder: Optional[str] = Field(
        default=None,
        description="Only act on items whose Radarr/Sonarr path is this root folder. Use with a delete library to remove items already in the archive. Must be a non-empty path when set",
        json_schema_extra={"example": "/data/archive/movies"},
    )
    watch_status: Optional[Literal["watched", "unwatched"]] = Field(
        default=None,
        description="Filter by watch status. If not set, both watched and unwatched media are considered",
    )
    last_watched_threshold: Optional[int] = Field(
        default=None,
        description="Days since last watch. Media watched within this period is protected",
        json_schema_extra={"example": 90},
    )
    added_at_threshold: Optional[int] = Field(
        default=None,
        description="Days since added to Plex. Media added within this period is protected",
        json_schema_extra={"example": 180},
    )
    allow_empty_watch_history: bool = Field(
        default=False,
        description=(
            "Allow watch-based rules to run when the library has zero watch history. Off by default: empty "
            "history makes everything look unwatched, so the library is skipped to avoid mass deletion"
        ),
    )
    apply_last_watch_threshold_to_collections: bool = Field(
        default=False,
        description="Apply last watched threshold to all items in the same collection",
    )
    keep_collections_together: bool = Field(
        default=False,
        description=(
            "Treat each Plex collection as one unit. A movie in a collection is only deleted when every movie "
            "in that collection qualifies, and then they are all deleted together. Any excluded or protected "
            "member keeps the whole collection. Radarr only"
        ),
    )
    add_list_exclusion_on_delete: bool = Field(
        default=False,
        description="Prevent Radarr or Sonarr from re-importing deleted media from lists. action_mode `delete` only",
    )
    max_actions_per_run: int = Field(
        default=10,
        description="Maximum deletions per run",
    )
    preview_next: Optional[int] = Field(
        default=None,
        ge=0,
        description="Number of items to preview for next run. Defaults to max_actions_per_run. Set to 0 to disable",
    )
    disk_size_threshold: list[DiskSizeThreshold] = Field(
        default_factory=list,
        description="Only delete when disk space is below threshold",
    )
    sort: Optional[SortConfig] = Field(
        default=None,
        description="Sorting configuration for deletion order",
    )
    quality: Optional[QualityRules] = Field(
        default=None,
        description="Only delete titles whose files match these resolution, video codec and bitrate rules. "
                    "Read from the file info Radarr and Sonarr already keep. For a TV show, every episode file must match",
    )
    exclude: Optional[Exclusions] = Field(
        default=None,
        description="Exclusion rules to protect media",
    )
    @field_validator("root_folder")
    @classmethod
    def _root_folder_is_a_path(cls, value):
        if value is None:
            return value
        if not isinstance(value, str) or not value.strip():
            raise ValueError("root_folder must be a non-empty path")
        return value.strip()

    @field_validator("exclude", mode="before")
    @classmethod
    def _exclude_is_not_null(cls, value):
        # Startup crashes on 'exclude: null', so say so here. Leave the key out to exclude nothing.
        if value is None:
            raise ValueError("exclude must be a mapping of rules, or left out")
        return value

    include: Optional[Inclusions] = Field(
        default=None,
        description="Force-delete rules. Titles with a matching Plex label or Radarr/Sonarr tag "
                    "become deletion candidates without last_watched_threshold, added_at_threshold, "
                    "watch_status or apply_last_watch_threshold_to_collections, and come first. "
                    "Exclusions still win",
    )
    leaving_soon: Optional[LeavingSoonConfig] = Field(
        default=None,
        description="Configuration for 'death row' deletion pattern. Items are first "
                    "tagged to collection/label, then deleted on the next run. "
                    "Presence of this config enables the feature (no 'enabled' field needed)",
    )

    @model_validator(mode="after")
    def check_instance_set(self):
        if not self.radarr and not self.sonarr:
            raise ValueError("Either radarr or sonarr must be set")
        if self.radarr and self.sonarr:
            raise ValueError("Only one of radarr or sonarr can be set")
        return self

    @model_validator(mode="after")
    def check_move_requires_root_folder(self):
        if self.action_mode == "move":
            if self.move is None or not (self.move.root_folder or "").strip():
                raise ValueError("action_mode 'move' requires move.root_folder")
        elif self.move is not None:
            raise ValueError("move can only be set when action_mode is 'move'")
        return self

    @model_validator(mode="after")
    def check_leaving_soon_requires_preview(self):
        if self.leaving_soon is not None:
            # When batch_size is set, preview_next=0 is allowed (batch_size takes over)
            if self.leaving_soon.batch_size is not None:
                pass
            elif self.preview_next is not None and self.preview_next == 0:
                raise ValueError(
                    "leaving_soon requires preview_next > 0 (cannot be explicitly set to 0)"
                )
        return self


class DiscordNotificationConfig(BaseModel):
    """Discord webhook notification settings."""

    webhook_url: Optional[str] = Field(
        default=None,
        description="Discord webhook URL. Create one in Server Settings → Integrations → Webhooks",
        json_schema_extra={"example": "https://discord.com/api/webhooks/..."},
    )
    username: str = Field(
        default="Deleterr",
        description="Bot username displayed in Discord",
    )
    avatar_url: Optional[str] = Field(
        default=None,
        description="URL to avatar image for the bot",
    )


class SlackNotificationConfig(BaseModel):
    """Slack webhook notification settings."""

    webhook_url: Optional[str] = Field(
        default=None,
        description="Slack Incoming Webhook URL. Create one at api.slack.com/apps",
        json_schema_extra={"example": "https://hooks.slack.com/services/..."},
    )
    channel: Optional[str] = Field(
        default=None,
        description="Override the default channel for this webhook",
        json_schema_extra={"example": "#media-cleanup"},
    )
    username: str = Field(
        default="Deleterr",
        description="Bot username displayed in Slack",
    )
    icon_emoji: str = Field(
        default=":wastebasket:",
        description="Emoji icon for the bot",
    )


class TelegramNotificationConfig(BaseModel):
    """Telegram Bot API notification settings."""

    bot_token: Optional[str] = Field(
        default=None,
        description="Telegram bot token from @BotFather",
        json_schema_extra={"example": "123456789:ABCdefGHIjklMNOpqrsTUVwxyz"},
    )
    chat_id: Optional[str] = Field(
        default=None,
        description="Telegram chat ID (user, group, or channel). Use @userinfobot to find your ID",
        json_schema_extra={"example": "-1001234567890"},
    )
    parse_mode: str = Field(
        default="MarkdownV2",
        description="Message parsing mode: MarkdownV2, HTML, or Markdown",
    )


class WebhookNotificationConfig(BaseModel):
    """Generic webhook notification settings."""

    url: Optional[str] = Field(
        default=None,
        description="Webhook URL to receive JSON payloads",
        json_schema_extra={"example": "https://example.com/webhook"},
    )
    method: str = Field(
        default="POST",
        description="HTTP method: POST or PUT",
    )
    headers: Optional[dict[str, str]] = Field(
        default=None,
        description="Custom HTTP headers to include with requests",
        json_schema_extra={"example": {"Authorization": "Bearer token"}},
    )
    timeout: int = Field(
        default=30,
        description="Request timeout in seconds",
    )


class EmailNotificationConfig(BaseModel):
    """Email notification settings via SMTP."""

    smtp_server: Optional[str] = Field(
        default=None,
        description="SMTP server hostname",
        json_schema_extra={"example": "smtp.gmail.com"},
    )
    smtp_port: int = Field(
        default=587,
        description="SMTP port (587 for TLS, 465 for SSL)",
    )
    smtp_username: Optional[str] = Field(
        default=None,
        description="SMTP username for authentication",
    )
    smtp_password: Optional[str] = Field(
        default=None,
        description="SMTP password for authentication",
    )
    use_tls: bool = Field(
        default=True,
        description="Use TLS encryption (STARTTLS on port 587)",
    )
    use_ssl: bool = Field(
        default=False,
        description="Use SSL encryption (implicit SSL on port 465)",
    )
    from_address: Optional[str] = Field(
        default=None,
        description="Sender email address",
        json_schema_extra={"example": "deleterr@yourdomain.com"},
    )
    to_addresses: list[str] = Field(
        default_factory=list,
        description="Recipient email addresses",
        json_schema_extra={"example": ["user1@example.com", "user2@example.com"]},
    )
    subject: str = Field(
        default="Deleterr Run Complete",
        description="Email subject line",
    )


class LeavingSoonNotificationConfig(BaseModel):
    """
    Dedicated notifications for leaving soon items (user-facing).

    These notifications inform users about content scheduled for deletion,
    giving them a chance to watch before items are removed.

    Note: Presence of this config = enabled (no explicit 'enabled' field).
    Providers must be explicitly configured here - they do NOT inherit
    from the main notification config.
    """

    include_saved_items: bool = Field(
        default=True,
        description="Include items that were saved from deletion (watched or no longer matching) in the notification",
    )
    template: Optional[str] = Field(
        default=None,
        description="Path to custom HTML template for emails. Uses built-in template if not specified",
        json_schema_extra={"example": "/config/my-custom-template.html"},
    )
    subject: str = Field(
        default="Leaving Soon - Content scheduled for removal",
        description="Email subject for leaving soon notifications",
    )
    # Provider configs - EXPLICIT ONLY, no inheritance from parent
    email: Optional[EmailNotificationConfig] = Field(
        default=None,
        description="Email notification settings for leaving soon alerts",
    )
    discord: Optional[DiscordNotificationConfig] = Field(
        default=None,
        description="Discord webhook settings for leaving soon alerts",
    )
    slack: Optional[SlackNotificationConfig] = Field(
        default=None,
        description="Slack webhook settings for leaving soon alerts",
    )
    telegram: Optional[TelegramNotificationConfig] = Field(
        default=None,
        description="Telegram settings for leaving soon alerts",
    )
    webhook: Optional[WebhookNotificationConfig] = Field(
        default=None,
        description="Generic webhook settings for leaving soon alerts",
    )


class NotificationConfig(BaseModel):
    """
    Notification settings for alerting about deletions.

    Configure one or more notification providers to receive alerts when
    Deleterr deletes media or has items scheduled for deletion.
    """

    enabled: bool = Field(
        default=True,
        description="Enable/disable all notifications",
    )
    notify_on_dry_run: bool = Field(
        default=True,
        description="Send notifications even in dry-run mode",
    )
    include_preview: bool = Field(
        default=True,
        description="Include next scheduled deletions in notifications",
    )
    min_deletions_to_notify: int = Field(
        default=0,
        ge=0,
        description="Minimum number of deletions required to send a notification. Set to 0 to always notify",
    )
    discord: Optional[DiscordNotificationConfig] = Field(
        default=None,
        description="Discord webhook notification settings",
    )
    slack: Optional[SlackNotificationConfig] = Field(
        default=None,
        description="Slack webhook notification settings",
    )
    telegram: Optional[TelegramNotificationConfig] = Field(
        default=None,
        description="Telegram Bot API notification settings",
    )
    webhook: Optional[WebhookNotificationConfig] = Field(
        default=None,
        description="Generic webhook notification settings",
    )
    email: Optional[EmailNotificationConfig] = Field(
        default=None,
        description="Email notification settings via SMTP",
    )
    leaving_soon: Optional[LeavingSoonNotificationConfig] = Field(
        default=None,
        description="User-facing notifications for items scheduled for deletion. "
                    "Presence of this config enables the feature (no 'enabled' field needed)",
    )


class DeleterrConfig(BaseModel):
    """
    Root configuration for Deleterr.

    Deleterr uses Radarr, Sonarr, and Tautulli or Tracearr to identify and delete media files
    based on user-specified criteria.
    """

    # General settings
    dry_run: bool = Field(
        default=True,
        description="If true, actions are only logged, not performed",
    )
    ssl_verify: bool = Field(
        default=False,
        description="Enable SSL certificate verification for API connections",
    )
    action_delay: int = Field(
        default=0,
        description="Delay (in seconds) between actions. Increase if Plex/Sonarr/Radarr timeout on remote mounts",
    )
    plex_library_scan_after_actions: bool = Field(
        default=False,
        description="Trigger a Plex library scan after actions are performed",
    )
    tautulli_library_scan_after_actions: bool = Field(
        default=False,
        description="Trigger a Tautulli library scan after actions are performed",
    )

    # Service connections
    plex: PlexConfig = Field(
        ...,
        description="Plex server connection settings",
    )
    tautulli: Optional[TautulliConfig] = Field(
        default=None,
        description="Tautulli connection settings. If configured, Tautulli is used for watch history. Otherwise Tracearr is used when configured, or the Plex API as a final fallback",
    )
    tracearr: Optional[TracearrConfig] = Field(
        default=None,
        description="Tracearr connection settings. Used for watch history when Tautulli is not configured. Requires Tracearr 2.0 or later (public API v2)",
    )
    radarr: list[RadarrInstance] = Field(
        default_factory=list,
        description="Radarr instance connections. Configure multiple for 4K instances",
    )
    sonarr: list[SonarrInstance] = Field(
        default_factory=list,
        description="Sonarr instance connections. Configure multiple for 4K instances",
    )
    trakt: Optional[TraktConfig] = Field(
        default=None,
        description="Trakt API credentials. Required only for Trakt list exclusions",
    )
    mdblist: Optional[MdblistConfig] = Field(
        default=None,
        description="Mdblist API credentials. Required only for Mdblist list exclusions",
    )
    justwatch: Optional[JustWatchGlobalConfig] = Field(
        default=None,
        description="Global JustWatch settings for streaming availability lookups",
    )
    seerr: Optional[SeerrConfig] = Field(
        default=None,
        description="Seerr/Overseerr connection settings for request-based exclusions",
    )

    # Scheduler
    scheduler: Optional[SchedulerConfig] = Field(
        default=None,
        description="Built-in scheduler configuration. Alternative to external schedulers like Ofelia",
    )

    # Notifications
    notifications: Optional[NotificationConfig] = Field(
        default=None,
        description="Notification settings for alerting about deletions via Discord, Slack, Telegram, or webhooks",
    )

    # Libraries
    libraries: list[LibraryConfig] = Field(
        ...,
        description="Configuration for each Plex library to manage",
        min_length=1,
    )

    @model_validator(mode="after")
    def check_instances_exist(self):
        if not self.radarr and not self.sonarr:
            raise ValueError("At least one Radarr or Sonarr instance must be configured")
        return self



@dataclass(frozen=True)
class UnknownKey:
    path: str
    suggestions: tuple[str, ...] = ()

    def message(self) -> str:
        key = self.path.rsplit(".", 1)[-1]
        where = "the top level" if key == self.path else self.path
        text = f"Unknown config key '{key}' at {where}"
        if self.suggestions:
            text += ", did you mean " + " or ".join(f"'{s}'" for s in self.suggestions) + "?"
        return text


def _nested_model(annotation):
    """Return (model, is_list) when the annotation holds a schema model."""
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        for arg in typing.get_args(annotation):
            found = _nested_model(arg)
            if found:
                return found
        return None
    if origin is list:
        found = _nested_model(typing.get_args(annotation)[0])
        return (found[0], True) if found else None
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, False
    return None


# Keys that old examples documented but the code never read (#316).
FORMER_KEYS = {Exclusions: {"tags": "plex_labels"}}


def _suggest(key: str, model: type[BaseModel], path: str) -> list[str]:
    # A valid key placed one level too high, e.g. exclude at the root, beats a fuzzy match.
    homes = [
        f"{_join(path, name)}{'[]' if nested[1] else ''}.{key}"
        for name, field in model.model_fields.items()
        if (nested := _nested_model(field.annotation)) and key in nested[0].model_fields
    ]
    former = FORMER_KEYS.get(model, {}).get(key)
    if former:
        return [former, *homes]
    return homes or difflib.get_close_matches(key, list(model.model_fields), n=1)


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def find_unknown_keys(data, model: type[BaseModel] = DeleterrConfig, path: str = "") -> list[UnknownKey]:
    """Every key in a raw config mapping that the schema does not define."""
    if not isinstance(data, dict):
        return []
    unknown = []
    for raw_key, value in data.items():
        key = str(raw_key)
        key_path = _join(path, key)
        field = model.model_fields.get(key)
        if field is None:
            unknown.append(UnknownKey(key_path, tuple(_suggest(key, model, path))))
            continue
        nested = _nested_model(field.annotation)
        if not nested:
            continue
        nested_model, is_list = nested
        if is_list and isinstance(value, list):
            for index, item in enumerate(value):
                unknown += find_unknown_keys(item, nested_model, f"{key_path}[{index}]")
        else:
            unknown += find_unknown_keys(value, nested_model, key_path)
    return unknown
