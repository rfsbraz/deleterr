"""Per-item leaving-<N>d countdown labels for Kometa overlays (#308)."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.media_cleaner import (
    MediaCleaner,
    compute_days_left,
    days_left_label_name,
    is_days_left_label,
)


NOW = datetime(2026, 12, 23, 12, 0, 0)


def _label(tag):
    label = MagicMock()
    label.tag = tag
    return label


def _item(key, title, labels=None):
    item = MagicMock()
    item.ratingKey = key
    item.title = title
    item.labels = [_label(tag) for tag in (labels or [])]
    return item


@pytest.fixture
def media_server():
    server = MagicMock()
    server.set_collection_items.side_effect = (
        lambda collection, items, library=None: (collection, items)
    )
    server.get_items_with_label.return_value = []
    return server


@pytest.fixture
def cleaner(media_server):
    config = MagicMock(settings={
        "dry_run": False,
        "scheduler": {},
        "plex": {"url": "http://localhost:32400", "token": "test_token"},
        "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
    })
    with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
        return MediaCleaner(config, media_server=media_server)


def _library(days_left=True, duration="7d", keep=False):
    library = {
        "name": "Movies",
        "radarr": "Radarr",
        "leaving_soon": {
            "duration": duration,
            "labels": {"name": "leaving-soon", "days_left": days_left},
        },
    }
    if duration is None:
        del library["leaving_soon"]["duration"]
    if keep:
        library["keep_collections_together"] = True
        library["leaving_soon"]["collection"] = {"name": "Leaving Soon"}
    return library


def _run(cleaner, media_server, plex_item, tagged_dates=None, library=None, extra_items=None):
    plex_library = MagicMock()
    plex_library.listFilterChoices.return_value = []
    media_server.find_item.return_value = plex_item
    items = [{"title": plex_item.title, "year": 2020}]
    cleaner.process_leaving_soon(
        library or _library(),
        plex_library,
        items,
        "movie",
        tagged_dates=tagged_dates,
        preserve_plex_items=extra_items,
    )
    return plex_library


class TestDaysLeftCalculation:
    def test_whole_days_are_floored(self):
        deadline = NOW + timedelta(days=6, hours=12)
        assert compute_days_left(deadline, now=NOW) == 6

    def test_exact_day_boundary(self):
        assert compute_days_left(NOW + timedelta(days=7), now=NOW) == 7
        assert compute_days_left(NOW + timedelta(days=1), now=NOW) == 1

    def test_less_than_one_day_and_overdue_clamp_to_zero(self):
        assert compute_days_left(NOW + timedelta(hours=23), now=NOW) == 0
        assert compute_days_left(NOW, now=NOW) == 0
        assert compute_days_left(NOW - timedelta(hours=3), now=NOW) == 0

    def test_missing_deadline_returns_none(self):
        assert compute_days_left(None, now=NOW) is None

    def test_label_name_and_exact_match(self):
        assert days_left_label_name(7) == "leaving-7d"
        assert days_left_label_name(-2) == "leaving-0d"
        assert is_days_left_label("leaving-7d")
        assert is_days_left_label("leaving-0d")
        assert not is_days_left_label("leaving-soon")
        assert not is_days_left_label("leaving-7days")
        assert not is_days_left_label("Leaving-7d")
        assert not is_days_left_label("leaving-d")


class TestDaysLeftLabels:
    def test_writes_whole_days_remaining(self, cleaner, media_server):
        item = _item(1001, "Movie 1", ["leaving-soon"])
        tagged = {"1001": (datetime.now() - timedelta(days=2) + timedelta(hours=1)).isoformat()}

        _run(cleaner, media_server, item, tagged_dates=tagged)

        media_server.add_label.assert_any_call(item, "leaving-5d")

    def test_replaces_stale_countdown_so_exactly_one_remains(self, cleaner, media_server):
        item = _item(1001, "Movie 1", ["leaving-soon", "leaving-7d", "leaving-6d", "keep-me"])
        tagged = {"1001": (datetime.now() - timedelta(days=2) + timedelta(hours=1)).isoformat()}

        _run(cleaner, media_server, item, tagged_dates=tagged)

        removed = [call.args[1] for call in media_server.remove_label.call_args_list]
        added = [call.args[1] for call in media_server.add_label.call_args_list]
        assert "leaving-7d" in removed
        assert "leaving-6d" in removed
        assert "keep-me" not in removed
        assert "leaving-5d" in added
        remaining = {"leaving-soon", "keep-me", "leaving-5d"}
        assert remaining.isdisjoint(set(removed) - {"leaving-7d", "leaving-6d"})

    def test_removes_countdown_when_item_leaves_leaving_soon(self, cleaner, media_server):
        gone = _item(9999, "Saved Movie", ["leaving-soon", "leaving-3d", "favorite"])
        media_server.get_items_with_label.return_value = [gone]
        plex_library = MagicMock()
        plex_library.listFilterChoices.return_value = []

        cleaner.process_leaving_soon(_library(), plex_library, [], "movie")

        media_server.remove_label.assert_any_call(gone, "leaving-soon")
        media_server.remove_label.assert_any_call(gone, "leaving-3d")
        removed = [call.args[1] for call in media_server.remove_label.call_args_list]
        assert "favorite" not in removed

    def test_unrelated_labels_are_never_touched(self, cleaner, media_server):
        item = _item(1001, "Movie 1", ["leaving-soon", "leaving-7days", "leaving-soon-2"])
        tagged = {"1001": datetime.now().isoformat()}

        _run(cleaner, media_server, item, tagged_dates=tagged)

        removed = [call.args[1] for call in media_server.remove_label.call_args_list]
        assert "leaving-7days" not in removed
        assert "leaving-soon-2" not in removed

    def test_missing_deadline_skips_countdown_label(self, cleaner, media_server, caplog):
        item = _item(1001, "Movie 1")
        library = _library(duration=None)
        cleaner.config.settings["scheduler"] = {}

        with caplog.at_level("WARNING"):
            _run(cleaner, media_server, item, library=library)

        added = [call.args[1] for call in media_server.add_label.call_args_list]
        assert added == ["leaving-soon"]
        assert "no Leaving Soon deadline could be computed" in caplog.text

    def test_without_days_left_behaves_as_before(self, cleaner, media_server):
        item = _item(1001, "Movie 1")
        library = {
            "name": "Movies",
            "leaving_soon": {"labels": {"name": "leaving-soon"}},
        }

        _run(cleaner, media_server, item, library=library)

        media_server.add_label.assert_called_once_with(item, "leaving-soon")
        media_server.remove_label.assert_not_called()

    def test_dry_run_makes_zero_plex_label_calls(self, media_server):
        config = MagicMock(settings={
            "dry_run": True,
            "scheduler": {},
            "plex": {"url": "http://localhost:32400", "token": "test_token"},
            "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
        })
        with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
            cleaner = MediaCleaner(config, media_server=media_server)
        item = _item(1001, "Movie 1", ["leaving-soon", "leaving-7d"])
        tagged = {"1001": (datetime.now() - timedelta(days=2) + timedelta(hours=1)).isoformat()}
        plex_library = MagicMock()
        plex_library.listFilterChoices.return_value = []
        media_server.find_item.return_value = item

        cleaner.preview_days_left_labels(
            _library(), plex_library, [{"title": "Movie 1", "year": 2020}], tagged_dates=tagged
        )

        media_server.add_label.assert_not_called()
        media_server.remove_label.assert_not_called()

    def test_keep_collections_together_uses_latest_due_date(self, cleaner, media_server):
        early = _item(1, "Film A", ["leaving-soon"])
        late = _item(2, "Film B", ["leaving-soon"])
        cleaner._collection_membership = {
            "1": {"Saga", "Leaving Soon"},
            "2": {"Saga", "Leaving Soon"},
        }
        media_server.find_item.side_effect = [early, late]
        plex_library = MagicMock()
        plex_library.listFilterChoices.return_value = []
        tagged = {
            "1": (datetime.now() - timedelta(days=5) + timedelta(hours=1)).isoformat(),
            "2": (datetime.now() + timedelta(hours=1)).isoformat(),
        }

        cleaner.process_leaving_soon(
            _library(keep=True),
            plex_library,
            [
                {"title": "Film A", "year": 2020},
                {"title": "Film B", "year": 2020},
            ],
            "movie",
            tagged_dates=tagged,
        )

        added = {(call.args[0].ratingKey, call.args[1]) for call in media_server.add_label.call_args_list}
        assert (1, "leaving-7d") in added
        assert (2, "leaving-7d") in added
        assert (1, "leaving-2d") not in added
