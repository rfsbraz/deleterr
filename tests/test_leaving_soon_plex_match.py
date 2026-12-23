# encoding: utf-8
"""Leaving Soon must tag and delete the Plex item that belongs to the candidate (#494)."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from plexapi.exceptions import NotFound

from app.deleterr import Deleterr
from app.media_cleaner import MediaCleaner
from app.modules.plex import PlexMediaServer
from app.state import StateManager, leaving_soon_state_key

IDS = {"movie": ("tmdbId", "tmdb"), "show": ("tvdbId", "tvdb")}


class FakePlexLibrary:
    """Plex section where, as on a real server, only the title search finds something."""

    key = 1
    title = "Media"

    def __init__(self, items):
        self._items = items
        self.totalSize = len(items)
        self.collection_items = []

    def all(self):
        return list(self._items)

    def search(self, guid=None, title=None, label=None, **_kwargs):
        if title is None:
            return []
        return [item for item in self._items if title.lower() in item.title.lower()]

    def fetchItem(self, rating_key):
        for item in self._items:
            if item.ratingKey == rating_key:
                return item
        raise NotFound(rating_key)

    def collection(self, _name):
        collection = MagicMock()
        collection.items.side_effect = lambda: list(self.collection_items)
        collection.addItems.side_effect = self.collection_items.extend
        collection.removeItems.side_effect = lambda items: self.collection_items.clear()
        return collection


def _plex_item(rating_key, title, year, guid):
    return SimpleNamespace(
        ratingKey=rating_key, title=title, year=year, guid=f"plex://item/{rating_key}",
        guids=[SimpleNamespace(id=guid)], labels=[], collections=[], media=[],
        addedAt=datetime.now() - timedelta(days=400),
    )


def _arr_item(media_type, item_id, title, year, external_id):
    item = {
        "id": item_id, "title": title, "year": year, "alternateTitles": [],
        IDS[media_type][0]: external_id, "monitored": True,
    }
    if media_type == "movie":
        item.update(sizeOnDisk=1000, hasFile=True, movieFileId=item_id)
    else:
        item.update(statistics={"sizeOnDisk": 1000, "episodeFileCount": 1}, seriesType="standard")
    return item


@pytest.fixture(params=["movie", "show"])
def media_type(request):
    return request.param


@pytest.fixture
def setup(tmp_path, media_type):
    """Real rule scan, lookup, tagging and state. Only Plex and Radarr/Sonarr are fake."""
    prefix = IDS[media_type][1]
    other = _plex_item(100, "The Alpha Story", 2020, f"{prefix}://1000")
    wanted = _plex_item(200, "Alpha", 2022, f"{prefix}://2000")
    candidate = _arr_item(media_type, 2, "Alpha", 2022, 2000)
    plex_library = FakePlexLibrary([other, wanted])

    server = PlexMediaServer.__new__(PlexMediaServer)
    server.server = MagicMock()
    server.server.library.section.return_value = plex_library

    arr = "radarr" if media_type == "movie" else "sonarr"
    library = {
        "name": "Media", arr: "Arr", "action_mode": "delete",
        "leaving_soon": {"collection": {"name": "Leaving Soon"}},
    }
    config = MagicMock(settings={
        "dry_run": False, "libraries": [library],
        "plex": {"url": "http://localhost:32400", "token": "test"},
    })

    with patch("app.media_cleaner.create_watch_provider"), patch("app.media_cleaner.Trakt"), \
         patch("app.media_cleaner.PlexServer"):
        cleaner = MediaCleaner(config, media_server=server)
    for name in ("get_trakt_items", "get_mdblist_items", "get_imdb_items", "get_plex_watchlist_items"):
        setattr(cleaner, name, MagicMock(return_value={}))
    cleaner.get_movie_activity = cleaner.get_show_activity = MagicMock(return_value={})
    cleaner.guard_empty_watch_activity = MagicMock()
    cleaner.filter_shows = MagicMock(side_effect=lambda _library, data: data)
    cleaner.is_movie_actionable = MagicMock(return_value=True)
    cleaner.delete_series = MagicMock(return_value=True)

    deleterr = object.__new__(Deleterr)
    deleterr.config = config
    deleterr.media_server = server
    deleterr.media_cleaner = cleaner
    deleterr.state_manager = StateManager(str(tmp_path / "state.json"))
    deleterr.notifications = MagicMock()
    deleterr.notifications.is_leaving_soon_enabled.return_value = False
    deleterr.report = None

    instance = MagicMock()
    instance.get_movies.return_value = [candidate]

    def run():
        with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
            _space, deleted, preview, saved, prior, foreign = deleterr._process_death_row(
                library, instance, media_type, [candidate]
            )
        if preview is not None:
            deleterr._process_library_leaving_soon(
                library, preview, media_type, saved_plex_items=saved,
                death_row_plex_items=prior, foreign_plex_items=foreign,
            )
        return deleted, saved

    return SimpleNamespace(
        run=run, library=library, plex_library=plex_library, other=other, wanted=wanted,
        candidate=candidate, state=deleterr.state_manager, cleaner=cleaner,
        state_key=leaving_soon_state_key(library, [library]),
    )


def test_tags_the_candidate_and_deletes_it_on_the_next_run(setup):
    deleted, _ = setup.run()
    assert deleted == []
    assert setup.plex_library.collection_items == [setup.wanted]
    assert set(setup.state.get_tagged_dates(setup.state_key)) == {"200"}

    deleted, _ = setup.run()
    assert [item["id"] for item in deleted] == [2]


def test_translated_plex_title_is_still_tagged(setup):
    setup.wanted.title = "Alfa"

    setup.run()

    assert setup.plex_library.collection_items == [setup.wanted]


@pytest.mark.parametrize("duration", [None, "14d"])
def test_title_tagged_by_mistake_does_not_delete_the_candidate(setup, duration):
    """A collection and state written before the fix can still hold the wrong title."""
    if duration:
        setup.library["leaving_soon"]["duration"] = duration
    setup.plex_library.collection_items.append(setup.other)
    setup.state.set_tagged_dates(
        setup.state_key, {"100": (datetime.now() - timedelta(days=20)).isoformat()}
    )

    deleted, saved = setup.run()
    assert deleted == []
    assert saved == [setup.other]
    assert setup.other not in setup.plex_library.collection_items
    assert "100" not in setup.state.get_tagged_dates(setup.state_key)

    if duration:
        # The old batch blocks new titles for the run that clears it.
        assert setup.plex_library.collection_items == []
        setup.run()
    assert setup.plex_library.collection_items == [setup.wanted]


def test_title_gone_from_plex_is_not_replaced(setup):
    """The matched item can disappear between the rule scan and the tagging."""
    setup.plex_library.fetchItem = MagicMock(side_effect=NotFound("gone"))

    setup.run()

    assert setup.plex_library.collection_items == []
    assert setup.state.get_tagged_dates(setup.state_key) == {}


def test_days_left_preview_uses_the_matched_item(setup):
    candidate = next(iter(setup.cleaner.process_library_rules(
        setup.library, setup.plex_library, [setup.candidate], {}, {}, radarr_instance=MagicMock(),
    )))
    setup.library["leaving_soon"]["labels"] = {"name": "leaving-soon", "days_left": True}
    setup.cleaner._sync_days_left_labels = MagicMock()

    setup.cleaner.preview_days_left_labels(setup.library, setup.plex_library, [candidate])

    assert setup.cleaner._sync_days_left_labels.call_args.args[1] == [setup.wanted]
