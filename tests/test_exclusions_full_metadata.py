"""Exclusions must use full Plex metadata, not partial listing items (#317, #453)."""

from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from app.media_cleaner import MediaCleaner


@pytest.fixture
def media_cleaner():
    config = MagicMock(settings={"plex": {"url": "http://plex", "token": "t"}})
    with patch("app.media_cleaner.PlexServer"), \
            patch("app.modules.plex_watch_provider.PlexServer"):
        yield MediaCleaner(config)


def _tag(name):
    tag = MagicMock()
    tag.tag = name
    return tag


def _partial_plex_item(partial_genres, full_genres, **full_tags):
    """A Plex item as returned by library listings: partial tags until reload()."""
    item = MagicMock(
        title="Spirited Away", year=2001, guid="plex://movie/sa", guids=[],
        ratingKey=1, studio=None, addedAt=datetime(2015, 1, 1),
    )
    item.genres = [_tag(g) for g in partial_genres]
    for attr in ("collections", "labels", "producers", "directors", "writers", "roles"):
        setattr(item, attr, [])
    state = {"partial": True}
    item.isPartialObject.side_effect = lambda: state["partial"]

    def reload():
        state["partial"] = False
        item.genres = [_tag(g) for g in full_genres]
        for attr, values in full_tags.items():
            setattr(item, attr, [_tag(v) for v in values])
        return item

    item.reload.side_effect = reload
    return item


class _AutoReloadPlexItem:
    """Partial Plex item whose truncated tags expand when trigger_attr is read.

    Mirrors plexapi: library listings include only the first two collections,
    and accessing an unloaded field such as labels reloads the shared object
    in place so isPartialObject() becomes False before the full-item pass.
    """

    _TAG_ATTRS = (
        "collections", "genres", "labels", "producers", "directors", "writers", "roles",
    )

    def __init__(self, *, truncated, full, trigger_attr="labels", title="Doctor Strange", year=2016):
        self.title = title
        self.year = year
        self.guid = f"plex://movie/{title}"
        self.guids = []
        self.ratingKey = 1
        self.studio = None
        self.addedAt = datetime(2015, 1, 1)
        self._trigger_attr = trigger_attr
        self._partial = True
        self._tags = {
            attr: [_tag(v) for v in truncated.get(attr, [])] for attr in self._TAG_ATTRS
        }
        self._full = full
        self.reload = MagicMock(side_effect=self._reload)

    def isPartialObject(self):
        return self._partial

    def _apply_full(self):
        self._partial = False
        for attr in self._TAG_ATTRS:
            values = self._full.get(attr)
            if values is None:
                values = [t.tag for t in self._tags[attr]]
            self._tags[attr] = [_tag(v) for v in values]

    def _reload(self):
        self._apply_full()
        return self

    def _read(self, attr):
        if self._partial and attr == self._trigger_attr:
            self._apply_full()
        return self._tags[attr]

    @property
    def collections(self):
        return self._read("collections")

    @property
    def genres(self):
        return self._read("genres")

    @property
    def labels(self):
        return self._read("labels")

    @property
    def producers(self):
        return self._read("producers")

    @property
    def directors(self):
        return self._read("directors")

    @property
    def writers(self):
        return self._read("writers")

    @property
    def roles(self):
        return self._read("roles")


def _auto_reload_item_truncated_then_full(**kwargs):
    return _AutoReloadPlexItem(**kwargs)


class TestExclusionsUseFullPlexMetadata:
    """Exclusions must not miss tags truncated in partial Plex listings (#317)."""

    media_data = {"title": "Spirited Away", "year": 2001}

    def test_genre_beyond_partial_listing_excludes(self, media_cleaner):
        item = _partial_plex_item(["Animation", "Adventure"], ["Animation", "Adventure", "Family"])
        library = {"exclude": {"genres": ["Family"]}}

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False
        item.reload.assert_called_once()

    @pytest.mark.parametrize(
        "exclude_key, attr",
        [
            ("collections", "collections"),
            ("plex_labels", "labels"),
            ("producers", "producers"),
            ("directors", "directors"),
            ("writers", "writers"),
            ("actors", "roles"),
        ],
    )
    def test_other_tag_exclusions_use_full_item(self, media_cleaner, exclude_key, attr):
        item = _partial_plex_item([], [], **{attr: ["Keep Me"]})
        library = {"exclude": {exclude_key: ["Keep Me"]}}

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False

    def test_no_reload_without_tag_exclusions(self, media_cleaner):
        item = _partial_plex_item(["Animation"], ["Animation", "Family"])
        library = {"exclude": {"titles": ["Other"], "release_years": 0}}

        assert media_cleaner.check_exclusions(library, self.media_data, item) is True
        item.reload.assert_not_called()

    def test_no_reload_when_partial_tags_already_match(self, media_cleaner):
        item = _partial_plex_item(["Animation"], ["Animation", "Family"])
        library = {"exclude": {"genres": ["Animation"]}}

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False
        item.reload.assert_not_called()

    def test_reloads_at_most_once_per_item(self, media_cleaner):
        item = _partial_plex_item(["Animation"], ["Animation", "Family"])
        library = {"exclude": {"genres": ["Horror"]}}

        assert media_cleaner.check_exclusions(library, self.media_data, item) is True
        assert media_cleaner.check_exclusions(library, self.media_data, item) is True
        item.reload.assert_called_once()

    def test_reload_failure_fails_safe(self, media_cleaner):
        item = _partial_plex_item(["Animation"], ["Animation", "Family"])
        item.reload.side_effect = Exception("Plex unavailable")
        library = {"exclude": {"genres": ["Family"]}}

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False
        assert media_cleaner._metadata_reload_failed is True

    def test_free_up_candidates_respect_full_genres(self, media_cleaner):
        """get_ordered_candidates (--free-up) runs the same exclusion checks."""
        item = _partial_plex_item(["Animation", "Adventure"], ["Animation", "Adventure", "Family"])
        plex_library = MagicMock(key=1, totalSize=1)
        plex_library.all.return_value = [item]
        media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
        media_cleaner.watch_provider = MagicMock()
        media_cleaner.watch_provider.get_activity.return_value = {}
        radarr = MagicMock()
        radarr.get_movies.return_value = [{
            "title": "Spirited Away", "year": 2001, "alternateTitles": [],
            "tmdbId": 129, "movieFileId": 1, "sizeOnDisk": 1, "path": "/movies/sa",
        }]
        library = {"name": "Movies", "radarr": "Radarr", "exclude": {"genres": ["Family"]}}

        assert media_cleaner.get_ordered_candidates(library, radarr, "movie") == []


class TestExclusionsSurviveMidPassAutoReload:
    """Tag exclusions must still match after plexapi auto-reloads mid-pass (#453)."""

    media_data = {"title": "Doctor Strange", "year": 2016}

    def test_excluded_collection_kept_when_labels_auto_reload(self, media_cleaner):
        """Issue #453: excluded collection is third; reading labels reloads first."""
        item = _auto_reload_item_truncated_then_full(
            truncated={
                "collections": ["Time Travel Movies", "Superhero Movies"],
                "labels": [],
            },
            full={
                "collections": [
                    "Time Travel Movies",
                    "Superhero Movies",
                    "Marvel Studios",
                ],
                "labels": [],
            },
            trigger_attr="labels",
        )
        library = {
            "exclude": {
                "plex_labels": ["keep"],
                "collections": ["Marvel Studios"],
            }
        }

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False
        assert media_cleaner._full_item_match == "collections"

    @pytest.mark.parametrize(
        "exclude_key, excluded_value",
        [
            ("collections", "Marvel Studios"),
            ("genres", "Fantasy"),
        ],
    )
    def test_truncated_tag_before_labels_kept_after_auto_reload(
        self, media_cleaner, exclude_key, excluded_value
    ):
        """Tags checked before labels can miss on the listing and must be re-checked."""
        item = _auto_reload_item_truncated_then_full(
            truncated={
                "collections": ["Time Travel Movies", "Superhero Movies"],
                "genres": ["Action", "Adventure"],
                "labels": [],
            },
            full={
                "collections": [
                    "Time Travel Movies",
                    "Superhero Movies",
                    "Marvel Studios",
                ],
                "genres": ["Action", "Adventure", "Fantasy"],
                "labels": [],
            },
            trigger_attr="labels",
        )
        library = {
            "exclude": {
                "plex_labels": ["keep"],
                exclude_key: [excluded_value],
            }
        }

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False
        assert media_cleaner._full_item_match == exclude_key

    def test_truncated_producers_kept_when_directors_auto_reload(self, media_cleaner):
        """Same gap for people tags when a later people-field access reloads."""
        item = _auto_reload_item_truncated_then_full(
            truncated={
                "producers": ["Someone Else"],
                "directors": [],
            },
            full={
                "producers": ["Someone Else", "Kevin Feige"],
                "directors": ["Scott Derrickson"],
            },
            trigger_attr="directors",
        )
        library = {
            "exclude": {
                "directors": ["Unused"],
                "producers": ["Kevin Feige"],
            }
        }

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False
        assert media_cleaner._full_item_match == "producers"

    def test_existing_collection_and_label_exclusions_still_match(self, media_cleaner):
        """Backward compat: matches on partial data still short-circuit without reload."""
        item = _partial_plex_item([], [])
        item.collections = [_tag("Marvel Studios")]
        item.labels = [_tag("keep")]
        item.isPartialObject.side_effect = lambda: True

        library = {
            "exclude": {
                "plex_labels": ["keep"],
                "collections": ["Marvel Studios"],
            }
        }

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False
        item.reload.assert_not_called()

    def test_label_exclusion_still_matches_after_auto_reload(self, media_cleaner):
        """Backward compat: plex_labels alone still excludes when reload fills labels."""
        item = _auto_reload_item_truncated_then_full(
            truncated={"labels": [], "collections": ["A", "B"]},
            full={"labels": ["keep"], "collections": ["A", "B", "C"]},
            trigger_attr="labels",
        )
        library = {"exclude": {"plex_labels": ["keep"]}}

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False

    def test_collection_only_exclusion_still_reloads_when_partial(self, media_cleaner):
        """Backward compat: collections alone still uses the #317 full-item reload."""
        item = _partial_plex_item([], [], collections=["Marvel Studios"])
        # Listing only has the first two collections; excluded one is third.
        item.collections = [_tag("Time Travel Movies"), _tag("Superhero Movies")]
        library = {"exclude": {"collections": ["Marvel Studios"]}}

        assert media_cleaner.check_exclusions(library, self.media_data, item) is False
        item.reload.assert_called_once()
        assert media_cleaner._full_item_match == "collections"

    def test_no_match_after_auto_reload_still_actionable(self, media_cleaner):
        item = _auto_reload_item_truncated_then_full(
            truncated={
                "collections": ["Time Travel Movies", "Superhero Movies"],
                "labels": [],
            },
            full={
                "collections": [
                    "Time Travel Movies",
                    "Superhero Movies",
                    "Marvel Studios",
                ],
                "labels": [],
            },
            trigger_attr="labels",
        )
        library = {
            "exclude": {
                "plex_labels": ["keep"],
                "collections": ["DC Comics"],
            }
        }

        assert media_cleaner.check_exclusions(library, self.media_data, item) is True
