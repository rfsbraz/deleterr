"""Per-item leaving-<N>d countdown labels for Kometa overlays (#308)."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.media_cleaner import (
    MediaCleaner,
    compute_days_left,
    days_left_label_name,
    is_days_left_label,
    parse_leaving_soon_duration,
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


def _run(cleaner, media_server, plex_item, tagged_dates=None, library=None, extra_items=None, protected_keys=None):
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
        protected_keys=protected_keys,
    )
    return plex_library


class TestDaysLeftCalculation:
    def test_whole_days_use_one_hour_tolerance(self):
        deadline = NOW + timedelta(days=6, hours=12)
        assert compute_days_left(deadline, now=NOW) == 6

    def test_exact_day_boundary(self):
        assert compute_days_left(NOW + timedelta(days=7), now=NOW) == 7
        assert compute_days_left(NOW + timedelta(days=1), now=NOW) == 1

    def test_one_hour_tolerance_and_overdue_clamp_to_zero(self):
        assert compute_days_left(NOW + timedelta(hours=23), now=NOW) == 1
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
        assert not is_days_left_label("leaving-٣d")

    @pytest.mark.parametrize("duration,expected", [("7d", 7), ("1d", 1), ("24h", 1)])
    def test_duration_at_tag_time_matches_full_countdown(self, duration, expected):
        deadline = NOW + parse_leaving_soon_duration(duration)
        assert compute_days_left(deadline, now=NOW) == expected

    @pytest.mark.parametrize("days_elapsed", list(range(8)))
    @pytest.mark.parametrize("jitter", [timedelta(seconds=-5), timedelta(0), timedelta(seconds=5)])
    def test_seven_day_countdown_is_stable_across_jitter(self, days_elapsed, jitter):
        tagged_at = NOW - timedelta(days=days_elapsed) + jitter
        deadline = tagged_at + timedelta(days=7)
        assert compute_days_left(deadline, now=NOW) == max(0, 7 - days_elapsed)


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

    def test_newly_tagged_item_starts_at_full_duration(self, cleaner, media_server):
        item = _item(1001, "Movie 1")

        _run(cleaner, media_server, item, tagged_dates={})

        media_server.add_label.assert_any_call(item, "leaving-7d")
        added = [call.args[1] for call in media_server.add_label.call_args_list]
        assert "leaving-6d" not in added

    @pytest.mark.parametrize("duration,label", [("1d", "leaving-1d"), ("24h", "leaving-1d")])
    def test_short_duration_starts_at_one_day(self, cleaner, media_server, duration, label):
        item = _item(1001, "Movie 1")

        _run(cleaner, media_server, item, tagged_dates={}, library=_library(duration=duration))

        media_server.add_label.assert_any_call(item, label)
        added = [call.args[1] for call in media_server.add_label.call_args_list]
        assert "leaving-0d" not in added

    @pytest.mark.parametrize("days_elapsed", list(range(8)))
    @pytest.mark.parametrize("jitter_seconds", [-5, 0, 5])
    def test_tagged_at_boundaries_write_stable_labels(
        self, cleaner, media_server, days_elapsed, jitter_seconds
    ):
        item = _item(1001, "Movie 1", ["leaving-soon"])
        tagged_at = datetime.now() - timedelta(days=days_elapsed, seconds=-jitter_seconds)
        expected = f"leaving-{max(0, 7 - days_elapsed)}d"

        _run(cleaner, media_server, item, tagged_dates={"1001": tagged_at.isoformat()})

        media_server.add_label.assert_any_call(item, expected)

    def test_days_left_absent_writes_no_countdown_even_with_deadline(self, cleaner, media_server):
        item = _item(1001, "Movie 1")
        library = {
            "name": "Movies",
            "leaving_soon": {
                "duration": "7d",
                "labels": {"name": "leaving-soon"},
            },
        }

        _run(cleaner, media_server, item, tagged_dates={}, library=library)

        added = [call.args[1] for call in media_server.add_label.call_args_list]
        assert added == ["leaving-soon"]
        media_server.remove_label.assert_not_called()

    def test_days_left_false_writes_no_countdown_even_with_deadline(self, cleaner, media_server):
        item = _item(1001, "Movie 1")

        _run(cleaner, media_server, item, tagged_dates={}, library=_library(days_left=False))

        added = [call.args[1] for call in media_server.add_label.call_args_list]
        assert added == ["leaving-soon"]
        media_server.remove_label.assert_not_called()

    def test_leftover_cleanup_dry_run_makes_zero_writes(self, media_server):
        config = MagicMock(settings={
            "dry_run": True,
            "scheduler": {},
            "plex": {"url": "http://localhost:32400", "token": "test_token"},
            "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
        })
        with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
            cleaner = MediaCleaner(config, media_server=media_server)
        gone = _item(9999, "Saved Movie", ["leaving-soon", "leaving-3d"])
        choice = MagicMock()
        choice.title = "leaving-3d"
        plex_library = MagicMock()
        plex_library.listFilterChoices.return_value = [choice]
        media_server.get_items_with_label.side_effect = (
            lambda library, label, raise_errors=False: [gone] if label == "leaving-3d" else []
        )

        cleaner.preview_days_left_labels(_library(), plex_library, [], tagged_dates={})

        media_server.add_label.assert_not_called()
        media_server.remove_label.assert_not_called()

    def test_sibling_duration_does_not_overwrite_foreign_countdown(self, cleaner, media_server):
        own = _item(1, "Own Movie", ["leaving-soon"])
        sibling = _item(2, "Sibling Movie", ["leaving-soon", "leaving-20d"])
        tagged = {
            "1": datetime.now().isoformat(),
            "2": (datetime.now() - timedelta(days=10)).isoformat(),
        }

        _run(
            cleaner,
            media_server,
            own,
            tagged_dates=tagged,
            extra_items=[sibling],
            protected_keys={"2"},
        )

        sibling_calls = [
            call.args[1]
            for call in media_server.add_label.call_args_list + media_server.remove_label.call_args_list
            if call.args[0] is sibling
        ]
        assert sibling_calls == []
        media_server.add_label.assert_any_call(own, "leaving-7d")
        assert "leaving-0d" not in [
            call.args[1] for call in media_server.add_label.call_args_list if call.args[0] is sibling
        ]

    def test_leftover_cleanup_does_not_strip_sibling_countdown_labels(self, cleaner, media_server):
        own = _item(1, "Own Movie", ["rule-a"])
        sibling = _item(2, "Sibling Movie", ["rule-b", "leaving-20d"])
        choice = MagicMock()
        choice.title = "leaving-20d"
        plex_library = MagicMock()
        plex_library.listFilterChoices.return_value = [choice]
        media_server.find_item.return_value = own
        media_server.get_items_with_label.side_effect = (
            lambda library, label, raise_errors=False: [sibling] if label == "leaving-20d" else []
        )

        cleaner.process_leaving_soon(
            {
                "name": "Movies",
                "leaving_soon": {
                    "duration": "7d",
                    "labels": {"name": "rule-a", "days_left": True},
                },
            },
            plex_library,
            [{"title": "Own Movie", "year": 2020}],
            "movie",
            tagged_dates={"1": datetime.now().isoformat()},
            protected_keys={"2"},
        )

        removed = [
            (call.args[0], call.args[1]) for call in media_server.remove_label.call_args_list
        ]
        assert (sibling, "leaving-20d") not in removed
        media_server.add_label.assert_any_call(own, "leaving-7d")
