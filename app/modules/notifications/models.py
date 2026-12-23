# encoding: utf-8
"""Data models for the notification system."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from app.constants import COLLECTION_GROUP_KEY


@dataclass
class LibraryStats:
    """Statistics for a single library during a run."""

    name: str
    instance_name: str
    instance_type: str  # "radarr" or "sonarr"
    items_found: int = 0
    items_deleted: int = 0
    items_unmatched: int = 0
    bytes_freed: int = 0


@dataclass
class DeletedItem:
    """Represents a deleted or preview media item."""

    title: str
    year: Optional[int]
    media_type: str  # "movie" or "show"
    size_bytes: int
    library_name: str
    instance_name: str
    collection: Optional[str] = None  # set when deleted together with a Plex collection

    def _suffix(self) -> str:
        return f" [collection: {self.collection}]" if self.collection else ""

    def format_title(self) -> str:
        """Format title with year if available."""
        if self.year:
            return f"{self.title} ({self.year}){self._suffix()}"
        return f"{self.title}{self._suffix()}"

    def format_title_with_library(self) -> str:
        """Format title with library name prefix and year."""
        prefix = f"[{self.library_name}] " if self.library_name else ""
        if self.year:
            return f"{prefix}{self.title} ({self.year}){self._suffix()}"
        return f"{prefix}{self.title}{self._suffix()}"

    @classmethod
    def from_radarr(cls, data: dict, library_name: str, instance_name: str) -> "DeletedItem":
        """Create DeletedItem from Radarr movie data."""
        return cls(
            title=data.get("title", "Unknown"),
            year=data.get("year"),
            media_type="movie",
            size_bytes=data.get("sizeOnDisk", 0),
            library_name=library_name,
            instance_name=instance_name,
            collection=data.get(COLLECTION_GROUP_KEY),
        )

    @classmethod
    def from_sonarr(cls, data: dict, library_name: str, instance_name: str) -> "DeletedItem":
        """Create DeletedItem from Sonarr series data."""
        return cls(
            title=data.get("title", "Unknown"),
            year=data.get("year"),
            media_type="show",
            size_bytes=data.get("statistics", {}).get("sizeOnDisk", 0),
            library_name=library_name,
            instance_name=instance_name,
        )


@dataclass
class LibraryFailure:
    """A library that failed during an otherwise completed run."""

    name: str
    error: str  # Already redacted


@dataclass
class SkippedItem:
    """A planned title that --apply left alone after re-checking the current rules."""

    title: str
    year: Optional[int]
    library_name: str
    reason: str
    arr_id: Optional[int] = None

    def format_line(self) -> str:
        """Title, library and skip reason for logs and notifications."""
        title = f"{self.title} ({self.year})" if self.year else self.title
        library = f"[{self.library_name}] " if self.library_name else ""
        return f"{library}{title}: {self.reason}"


@dataclass
class RunResult:
    """Aggregates results from a Deleterr run."""

    is_dry_run: bool = True
    is_leaving_soon: bool = False
    deleted_items: list[DeletedItem] = field(default_factory=list)
    moved_items: list[DeletedItem] = field(default_factory=list)
    preview_items: list[DeletedItem] = field(default_factory=list)
    moving_to_archive: bool = False
    saved_items: list[DeletedItem] = field(default_factory=list)
    skipped_items: list[SkippedItem] = field(default_factory=list)
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    library_stats: list[LibraryStats] = field(default_factory=list)
    deletion_date: Optional[datetime] = None
    deletion_date_str: Optional[str] = None
    error: Optional[str] = None  # Set when the run crashed
    failed_libraries: list[LibraryFailure] = field(default_factory=list)  # Set on partial runs

    def add_deleted(self, item: DeletedItem) -> None:
        """Add a deleted item to the results."""
        self.deleted_items.append(item)

    def add_moved(self, item: DeletedItem) -> None:
        """Add an item moved to the archive root folder."""
        self.moved_items.append(item)

    def add_preview(self, item: DeletedItem) -> None:
        """Add a preview item to the results."""
        self.preview_items.append(item)

    def add_skipped(self, item: SkippedItem) -> None:
        """Add a planned item that apply skipped."""
        self.skipped_items.append(item)

    @property
    def total_freed_bytes(self) -> int:
        """Calculate total bytes freed by deletions."""
        return sum(item.size_bytes for item in self.deleted_items)

    @property
    def total_moved_bytes(self) -> int:
        """Calculate total bytes moved to the archive."""
        return sum(item.size_bytes for item in self.moved_items)

    @property
    def total_preview_bytes(self) -> int:
        """Calculate total bytes in preview items."""
        return sum(item.size_bytes for item in self.preview_items)

    @property
    def deleted_movies(self) -> list[DeletedItem]:
        """Get deleted movies only."""
        return [item for item in self.deleted_items if item.media_type == "movie"]

    @property
    def deleted_shows(self) -> list[DeletedItem]:
        """Get deleted shows only."""
        return [item for item in self.deleted_items if item.media_type == "show"]

    @property
    def moved_movies(self) -> list[DeletedItem]:
        """Get moved movies only."""
        return [item for item in self.moved_items if item.media_type == "movie"]

    @property
    def moved_shows(self) -> list[DeletedItem]:
        """Get moved shows only."""
        return [item for item in self.moved_items if item.media_type == "show"]

    @property
    def preview_movies(self) -> list[DeletedItem]:
        """Get preview movies only."""
        return [item for item in self.preview_items if item.media_type == "movie"]

    @property
    def preview_shows(self) -> list[DeletedItem]:
        """Get preview shows only."""
        return [item for item in self.preview_items if item.media_type == "show"]

    def has_content(self) -> bool:
        """Check if there's any content to report."""
        return bool(
            self.deleted_items or self.moved_items or self.preview_items
            or self.saved_items or self.skipped_items
        )

    @property
    def duration_seconds(self) -> Optional[float]:
        """Calculate run duration in seconds."""
        if self.start_time and self.end_time:
            return (self.end_time - self.start_time).total_seconds()
        return None

    @property
    def total_items_found(self) -> int:
        """Total items found across all libraries."""
        return sum(stats.items_found for stats in self.library_stats)

    @property
    def total_unmatched(self) -> int:
        """Total unmatched items across all libraries."""
        return sum(stats.items_unmatched for stats in self.library_stats)

    def add_library_stats(self, stats: LibraryStats) -> None:
        """Add statistics for a library."""
        self.library_stats.append(stats)
