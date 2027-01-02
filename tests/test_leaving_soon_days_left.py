"""Per-item leaving-<N>d countdown labels for Kometa overlays (#308)."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from xml.etree.ElementTree import Element, SubElement

import pytest
import yaml
from plexapi.video import Movie

from app.media_cleaner import (
    COLLECTIONS_UNAVAILABLE,
    MediaCleaner,
    compute_days_left,
    days_left_label_name,
    is_days_left_label,
    parse_leaving_soon_duration,
)
from app.modules.plex import PlexMediaServer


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


def _collection(title, rating_keys):
    collection = MagicMock()
    collection.title = title
    children = []
    for key in rating_keys:
        child = MagicMock()
        child.ratingKey = key
        children.append(child)
    collection.items.return_value = children
    return collection


def _plex_library(key, collections=None, fail=False):
    library = MagicMock()
    library.key = key
    library.title = f"Library {key}"
    library.listFilterChoices.return_value = []
    if fail:
        library.collections.side_effect = RuntimeError("collections unavailable")
    else:
        library.collections.return_value = list(collections or [])
    return library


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
        media_server.find_item.side_effect = [early, late]
        plex_library = _plex_library(
            "movies",
            [
                _collection("Saga", [1, 2]),
                _collection("Leaving Soon", [1, 2]),
            ],
        )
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


def _refresh_library_two(cleaner, media_server, library_one):
    early = _item(1, "Film A", ["leaving-soon", "leaving-2d"])
    late = _item(2, "Film B", ["leaving-soon", "leaving-6d"])
    library_two = _plex_library(
        "4k",
        [
            _collection("Saga", [1, 2]),
            _collection("Leaving Soon", [1, 2]),
        ],
    )
    tagged = {
        "1": (datetime.now() - timedelta(days=5)).isoformat(),
        "2": datetime.now().isoformat(),
    }
    cleaner.refresh_days_left_labels(
        _library(keep=True),
        library_two,
        [early, late],
        tagged_dates=tagged,
        dry_run=False,
    )
    added = {(call.args[0].ratingKey, call.args[1]) for call in media_server.add_label.call_args_list}
    return added, library_one


class TestCollectionMembershipCache:
    def test_waiting_refresh_uses_second_library_collections(self, cleaner, media_server):
        library_one = _plex_library("movies", [_collection("Other Saga", [10, 11])])
        cleaner._store_collection_membership(
            library_one, cleaner.load_collection_membership(library_one)
        )

        added, _ = _refresh_library_two(cleaner, media_server, library_one)

        assert (1, "leaving-7d") in added
        assert (2, "leaving-7d") in added
        assert (1, "leaving-2d") not in added

    def test_waiting_refresh_does_not_reuse_unavailable_cache_from_other_library(
        self, cleaner, media_server
    ):
        library_one = _plex_library("movies", fail=True)
        membership = cleaner.load_collection_membership(library_one)
        assert membership is COLLECTIONS_UNAVAILABLE
        cleaner._store_collection_membership(library_one, membership)

        added, _ = _refresh_library_two(cleaner, media_server, library_one)

        assert (1, "leaving-7d") in added
        assert (2, "leaving-7d") in added
        assert (1, "leaving-2d") not in added


def _rule(rule_id, duration="7d", label="leaving-soon"):
    return {
        "id": rule_id,
        "name": "Movies",
        "radarr": "Radarr",
        "keep_collections_together": True,
        "leaving_soon": {
            "duration": duration,
            "collection": {"name": "Leaving Soon"},
            "labels": {"name": label, "days_left": True},
        },
    }


def _deleterr(libraries, tagged, dry_run=False, media_cleaner=None):
    from app.deleterr import Deleterr

    instance = object.__new__(Deleterr)
    instance.config = MagicMock(settings={
        "dry_run": dry_run,
        "libraries": libraries,
        "scheduler": {},
    })
    instance.media_server = MagicMock()
    instance.media_cleaner = media_cleaner or MagicMock()
    instance.state_manager = MagicMock()
    instance.state_manager.resolve_tagged_dates.return_value = None
    instance.state_manager.get_tagged_dates.side_effect = (
        lambda key: dict(tagged.get(key, {}))
    )
    instance.state_manager.begin_memory_session = MagicMock()
    instance._death_row_read_failed = False
    instance._leaving_soon_waiting_skip = True
    instance.items_tagged = 0
    return instance


class TestDaysLeftDeleterrWiring:
    def test_days_left_label_context_keeps_own_timers_and_protects_siblings(self):
        rule_a = _rule("rule-a", duration="7d")
        rule_b = _rule("rule-b", duration="30d", label="other-soon")
        tagged = {
            "rule-a": {"1": "2026-12-20T00:00:00"},
            "rule-b": {"2": "2026-12-10T00:00:00"},
        }
        deleterr = _deleterr([rule_a, rule_b], tagged)

        context = deleterr._days_left_label_context(rule_a, "rule-a", False)

        assert context["tagged_dates"] == {"1": "2026-12-20T00:00:00"}
        assert "2" not in context["tagged_dates"]
        assert context["protected_keys"] == {"2"}

    def test_refresh_waiting_days_left_labels_skips_sibling_items(self):
        rule_a = _rule("rule-a")
        rule_b = _rule("rule-b", duration="30d", label="other-soon")
        own = _item(1, "Own Movie", ["leaving-soon"])
        sibling = _item(2, "Sibling Movie", ["other-soon", "leaving-20d"])
        tagged = {
            "rule-a": {"1": datetime.now().isoformat()},
            "rule-b": {"2": (datetime.now() - timedelta(days=10)).isoformat()},
        }
        deleterr = _deleterr([rule_a, rule_b], tagged)
        plex_library = _plex_library("movies")
        deleterr.media_server.get_library.return_value = plex_library

        deleterr._refresh_waiting_days_left_labels(rule_a, [own, sibling], [sibling])

        deleterr.media_cleaner.refresh_days_left_labels.assert_called_once()
        kwargs = deleterr.media_cleaner.refresh_days_left_labels.call_args
        assert kwargs.args[2] == [own]
        assert kwargs.kwargs["protected_keys"] == {"2"}
        assert kwargs.kwargs["tagged_dates"] == tagged["rule-a"]
        assert kwargs.kwargs["dry_run"] is False

    def test_waiting_refresh_dry_run_makes_zero_writes(self, media_server):
        config = MagicMock(settings={
            "dry_run": True,
            "scheduler": {},
            "plex": {"url": "http://localhost:32400", "token": "test_token"},
            "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
        })
        with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
            cleaner = MediaCleaner(config, media_server=media_server)
        rule = _rule("rule-a")
        item = _item(1, "Waiting Movie", ["leaving-soon", "leaving-7d"])
        tagged = {"rule-a": {"1": (datetime.now() - timedelta(days=2)).isoformat()}}
        deleterr = _deleterr([rule], tagged, dry_run=True, media_cleaner=cleaner)
        plex_library = _plex_library("movies")
        deleterr.media_server.get_library.return_value = plex_library

        deleterr._refresh_waiting_days_left_labels(rule, [item], [])

        media_server.add_label.assert_not_called()
        media_server.remove_label.assert_not_called()

    def test_process_library_leaving_soon_passes_protected_keys(self):
        rule_a = _rule("rule-a")
        rule_b = _rule("rule-b", duration="30d", label="other-soon")
        tagged = {
            "rule-a": {"1": "2026-12-20T00:00:00"},
            "rule-b": {"2": "2026-12-10T00:00:00"},
        }
        deleterr = _deleterr([rule_a, rule_b], tagged)
        deleterr.notifications = MagicMock()
        deleterr.notifications.is_leaving_soon_enabled.return_value = False
        plex_library = _plex_library("movies")
        deleterr.media_server.get_library.return_value = plex_library
        deleterr.media_cleaner.process_leaving_soon.return_value = []
        deleterr._get_death_row_items = MagicMock(return_value=[])
        deleterr._death_row_read_failed = False

        deleterr._process_library_leaving_soon(
            rule_a, [], "movie", foreign_plex_items=[_item(2, "Sibling Movie")]
        )

        kwargs = deleterr.media_cleaner.process_leaving_soon.call_args.kwargs
        assert kwargs["protected_keys"] == {"2"}
        assert kwargs["tagged_dates"] == tagged["rule-a"]
        assert kwargs["sync_days_left"] is False

    def test_countdown_written_only_after_death_row_confirmation(self, media_server):
        config = MagicMock(settings={
            "dry_run": False,
            "scheduler": {},
            "plex": {"url": "http://localhost:32400", "token": "test_token"},
            "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
        })
        with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
            cleaner = MediaCleaner(config, media_server=media_server)
        rule = _rule("rule-a")
        item = _item(1, "New Movie")
        media_server.find_item.return_value = item
        tagged = {"rule-a": {}}
        deleterr = _deleterr([rule], tagged, media_cleaner=cleaner)
        deleterr.notifications = MagicMock()
        deleterr.notifications.is_leaving_soon_enabled.return_value = False
        plex_library = _plex_library("movies")
        deleterr.media_server.get_library.return_value = plex_library
        deleterr.state_manager.get_tagged_dates.side_effect = (
            lambda key: dict(tagged.get(key, {}))
        )
        deleterr._get_death_row_items = MagicMock(return_value=[item])

        deleterr._process_library_leaving_soon(
            rule, [{"title": "New Movie", "year": 2020}], "movie"
        )

        added = [call.args[1] for call in media_server.add_label.call_args_list]
        assert "leaving-soon" in added
        assert "leaving-7d" in added

    def test_failed_death_row_confirmation_skips_countdown_writes(self, media_server):
        config = MagicMock(settings={
            "dry_run": False,
            "scheduler": {},
            "plex": {"url": "http://localhost:32400", "token": "test_token"},
            "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
        })
        with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
            cleaner = MediaCleaner(config, media_server=media_server)
        rule = _rule("rule-a")
        item = _item(1, "New Movie")
        media_server.find_item.return_value = item
        tagged = {"rule-a": {}}
        deleterr = _deleterr([rule], tagged, media_cleaner=cleaner)
        deleterr.notifications = MagicMock()
        deleterr.notifications.is_leaving_soon_enabled.return_value = False
        plex_library = _plex_library("movies")
        deleterr.media_server.get_library.return_value = plex_library

        reads = {"count": 0}

        def failed_confirmation(library, plex_library):
            # The pre-rewrite sibling refresh must succeed. Only the later
            # confirmation read fails, so the base label is written and the
            # countdown label is not.
            reads["count"] += 1
            if reads["count"] == 1:
                deleterr._death_row_read_failed = False
                return []
            deleterr._death_row_read_failed = True
            return []

        deleterr._get_death_row_items = failed_confirmation

        deleterr._process_library_leaving_soon(
            rule, [{"title": "New Movie", "year": 2020}], "movie"
        )

        added = [call.args[1] for call in media_server.add_label.call_args_list]
        assert "leaving-soon" in added
        assert "leaving-7d" not in added

    def test_unconfirmed_tag_does_not_get_countdown_label(self, media_server):
        config = MagicMock(settings={
            "dry_run": False,
            "scheduler": {},
            "plex": {"url": "http://localhost:32400", "token": "test_token"},
            "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
        })
        with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
            cleaner = MediaCleaner(config, media_server=media_server)
        rule = _rule("rule-a")
        item = _item(1, "New Movie")
        media_server.find_item.return_value = item
        tagged = {"rule-a": {}}
        deleterr = _deleterr([rule], tagged, media_cleaner=cleaner)
        deleterr.notifications = MagicMock()
        deleterr.notifications.is_leaving_soon_enabled.return_value = False
        plex_library = _plex_library("movies")
        deleterr.media_server.get_library.return_value = plex_library
        deleterr._get_death_row_items = MagicMock(return_value=[])

        deleterr._process_library_leaving_soon(
            rule, [{"title": "New Movie", "year": 2020}], "movie"
        )

        added = [call.args[1] for call in media_server.add_label.call_args_list]
        assert "leaving-soon" in added
        assert "leaving-7d" not in added

    def test_read_failed_guard_keeps_existing_countdown_labels(self, media_server):
        """A failed confirmation must not strip countdown labels already on Plex."""
        config = MagicMock(settings={
            "dry_run": False,
            "scheduler": {},
            "plex": {"url": "http://localhost:32400", "token": "test_token"},
            "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
        })
        with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
            cleaner = MediaCleaner(config, media_server=media_server)
        rule = _rule("rule-a")
        item = _item(1, "Waiting Movie", ["leaving-soon", "leaving-5d"])
        choice = MagicMock()
        choice.title = "leaving-5d"
        plex_library = _plex_library("movies")
        plex_library.listFilterChoices.return_value = [choice]
        media_server.get_items_with_label.side_effect = (
            lambda library, label, raise_errors=False: [item] if label == "leaving-5d" else []
        )
        tagged = {"rule-a": {"1": (datetime.now() - timedelta(days=2)).isoformat()}}
        deleterr = _deleterr([rule], tagged, media_cleaner=cleaner)

        deleterr._sync_confirmed_days_left_labels(
            rule, plex_library, [], [], True
        )

        media_server.remove_label.assert_not_called()
        media_server.add_label.assert_not_called()

    def test_confirmed_sync_protects_foreign_countdown_labels(self, media_server):
        """Foreign death-row items must keep their countdown labels."""
        config = MagicMock(settings={
            "dry_run": False,
            "scheduler": {},
            "plex": {"url": "http://localhost:32400", "token": "test_token"},
            "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
        })
        with patch("app.media_cleaner.PlexServer", return_value=MagicMock()):
            cleaner = MediaCleaner(config, media_server=media_server)
        rule = _rule("rule-a")
        own = _item(1, "Own Movie", ["leaving-soon"])
        foreign = _item(2, "Foreign Movie", ["leaving-soon", "leaving-20d"])
        choice = MagicMock()
        choice.title = "leaving-20d"
        plex_library = _plex_library("movies")
        plex_library.listFilterChoices.return_value = [choice]
        media_server.get_items_with_label.side_effect = (
            lambda library, label, raise_errors=False: [foreign] if label == "leaving-20d" else []
        )
        tagged = {"rule-a": {"1": datetime.now().isoformat()}}
        deleterr = _deleterr([rule], tagged, media_cleaner=cleaner)

        deleterr._sync_confirmed_days_left_labels(
            rule, plex_library, [own, foreign], [foreign], False
        )

        foreign_calls = [
            call.args[1]
            for call in media_server.add_label.call_args_list + media_server.remove_label.call_args_list
            if call.args[0] is foreign
        ]
        assert foreign_calls == []
        media_server.add_label.assert_any_call(own, "leaving-7d")

    def test_process_radarr_refreshes_waiting_countdown_labels(self):
        rule = _rule("rule-a")
        rule["radarr"] = "Radarr"
        waiting = _item(1, "Waiting Movie", ["leaving-soon", "leaving-5d"])
        foreign = _item(2, "Foreign Movie", ["leaving-soon", "leaving-20d"])
        deleterr = _deleterr([rule], {"rule-a": {"1": datetime.now().isoformat()}})
        deleterr.radarr = {"Radarr": MagicMock()}
        deleterr.sonarr = {}
        deleterr.run_result = MagicMock()
        deleterr.report = None
        deleterr.libraries_processed = 0
        deleterr.libraries_failed = 0
        deleterr._process_death_row = MagicMock(
            return_value=(0, [], None, [], [waiting], [foreign])
        )
        deleterr._refresh_waiting_days_left_labels = MagicMock()

        deleterr.process_radarr()

        deleterr._refresh_waiting_days_left_labels.assert_called_once_with(
            rule, [waiting], [foreign]
        )

    def test_process_sonarr_refreshes_waiting_countdown_labels(self):
        rule = {
            "id": "rule-a",
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "leaving_soon": {
                "duration": "7d",
                "collection": {"name": "Leaving Soon"},
                "labels": {"name": "leaving-soon", "days_left": True},
            },
        }
        waiting = _item(1, "Waiting Show", ["leaving-soon", "leaving-5d"])
        foreign = _item(2, "Foreign Show", ["leaving-soon", "leaving-20d"])
        deleterr = _deleterr([rule], {"rule-a": {"1": datetime.now().isoformat()}})
        deleterr.radarr = {}
        sonarr = MagicMock()
        sonarr.get_series.return_value = []
        deleterr.sonarr = {"Sonarr": sonarr}
        deleterr.run_result = MagicMock()
        deleterr.report = None
        deleterr.libraries_processed = 0
        deleterr.libraries_failed = 0
        deleterr._process_death_row = MagicMock(
            return_value=(0, [], None, [], [waiting], [foreign])
        )
        deleterr._refresh_waiting_days_left_labels = MagicMock()

        deleterr.process_sonarr()

        deleterr._refresh_waiting_days_left_labels.assert_called_once_with(
            rule, [waiting], [foreign]
        )

    def test_waiting_move_stage_keeps_countdown_refresh_after_archive_stage(self):
        """An archive death-row pass must not clear the move stage's waiting flag."""
        rule = _rule("rule-a")
        rule["action_mode"] = "move"
        rule["move"] = {
            "root_folder": "/data/archive/movies",
            "last_watched_threshold": 365,
        }
        waiting = _item(1, "Waiting Movie", ["leaving-soon", "leaving-5d"])
        archive_waiting = _item(2, "Archive Movie", ["leaving-soon", "leaving-3d"])
        deleterr = _deleterr([rule], {"rule-a": {"1": datetime.now().isoformat()}})
        deleterr.radarr = {"Radarr": MagicMock()}
        deleterr.sonarr = {}
        deleterr.run_result = MagicMock()
        deleterr.report = None
        deleterr.libraries_processed = 0
        deleterr.libraries_failed = 0

        def death_row(library, media_instance, media_type, all_data=None):
            deleterr._death_row_read_failed = False
            if library.get("_archive_stage"):
                # Archive still has eligible work, so it clears the waiting flag.
                deleterr._leaving_soon_waiting_skip = False
                return (0, [], [], [], [archive_waiting], [])
            deleterr._leaving_soon_waiting_skip = True
            return (0, [], None, [], [waiting], [])

        deleterr._process_death_row = death_row
        deleterr._process_library_leaving_soon = MagicMock()
        deleterr._refresh_waiting_days_left_labels = MagicMock()

        deleterr.process_radarr()

        deleterr._refresh_waiting_days_left_labels.assert_called_once_with(
            rule, [waiting], []
        )
        deleterr._process_library_leaving_soon.assert_called_once()

    def test_waiting_archive_stage_refreshes_its_countdown_labels(self):
        rule = _rule("rule-a")
        rule["action_mode"] = "move"
        rule["move"] = {
            "root_folder": "/data/archive/movies",
            "last_watched_threshold": 365,
        }
        preview = [{"title": "Next Movie", "year": 2020}]
        archive_waiting = _item(2, "Archive Movie", ["leaving-soon", "leaving-3d"])
        deleterr = _deleterr([rule], {"rule-a": {}})
        deleterr.radarr = {"Radarr": MagicMock()}
        deleterr.sonarr = {}
        deleterr.run_result = MagicMock()
        deleterr.report = None
        deleterr.libraries_processed = 0
        deleterr.libraries_failed = 0

        def death_row(library, media_instance, media_type, all_data=None):
            deleterr._death_row_read_failed = False
            if library.get("_archive_stage"):
                deleterr._leaving_soon_waiting_skip = True
                return (0, [], None, [], [archive_waiting], [])
            deleterr._leaving_soon_waiting_skip = False
            return (0, [], preview, [], [], [])

        deleterr._process_death_row = death_row
        deleterr._process_library_leaving_soon = MagicMock()
        deleterr._refresh_waiting_days_left_labels = MagicMock()

        deleterr.process_radarr()

        archive_calls = [
            call for call in deleterr._refresh_waiting_days_left_labels.call_args_list
            if call.args[0].get("_archive_stage")
        ]
        assert len(archive_calls) == 1
        assert archive_calls[0].args[1] == [archive_waiting]
        deleterr._process_library_leaving_soon.assert_called_once()


# Real plexapi objects returned by Plex listings (#499).
class FakePlex:
    """Stores labels on the server. Listings return only the first two labels."""

    key = 1
    title = "Movies"

    def __init__(self, labels):
        self.labels = list(labels)
        self.reads = 0
        self.writes = []
        self.fail_read = False
        self.library = SimpleNamespace(sectionByID=lambda _: self)

    def _xml(self, labels):
        elem = Element(
            "Video", ratingKey="1", key="/library/metadata/1", type="movie",
            title="Alpha", librarySectionID="1",
        )
        for index, label in enumerate(labels):
            SubElement(elem, "Label", id=str(index + 1), tag=label)
        return elem

    def item(self, full=False):
        item = Movie(self, self._xml(self.labels if full else self.labels[:2]),
                     initpath="/library/collections/2/children")
        if full:
            item._initpath = item._details_key
        return item

    def query(self, key, **_kwargs):
        self.reads += 1
        if self.fail_read:
            raise RuntimeError("Plex unavailable")
        root = Element("MediaContainer")
        root.append(self._xml(self.labels))
        return root

    def _edit(self, items=None, **kwargs):
        self.writes.append(kwargs)
        for name, value in kwargs.items():
            if name == "label[].tag.tag-":
                removed = str(value).split(",")
                self.labels = [label for label in self.labels if label not in removed]
            elif name.startswith("label[") and name.endswith(".tag.tag"):
                if str(value) not in self.labels:
                    self.labels.append(str(value))

    def search(self, label=None, **_kwargs):
        return [self.item()] if label in self.labels else []

    def listFilterChoices(self, _name):
        return [SimpleNamespace(title=label) for label in self.labels]

    def collections(self):
        return []


@pytest.fixture
def plex_cleaner(cleaner, media_server):
    server = PlexMediaServer.__new__(PlexMediaServer)
    media_server.add_label.side_effect = server.add_label
    media_server.remove_label.side_effect = server.remove_label
    media_server.get_items_with_label.side_effect = server.get_items_with_label
    return cleaner


def _plex_countdown_library(days_left=True):
    labels = {"name": "leaving-soon"}
    if days_left is not None:
        labels["days_left"] = days_left
    return {"name": "Movies", "leaving_soon": {"duration": "14d", "labels": labels}}


def _refresh(cleaner, plex, item, library=None, dry_run=False):
    cleaner.refresh_days_left_labels(
        library or _plex_countdown_library(),
        plex,
        [item],
        tagged_dates={"1": (datetime.now() - timedelta(days=12)).isoformat()},
        dry_run=dry_run,
    )


@pytest.mark.parametrize("full", [False, True], ids=["partial-listing", "full-metadata"])
def test_replaces_all_stale_countdown_labels_on_plex(plex_cleaner, full, caplog):
    plex = FakePlex(["Remove", "leaving-soon", "leaving-4d", "leaving-3d", "leaving-7days"])
    cleaner = plex_cleaner
    item = plex.item(full=full)
    assert item.isPartialObject() is (not full)

    with caplog.at_level("DEBUG"):
        _refresh(cleaner, plex, item)

    assert plex.labels == ["Remove", "leaving-soon", "leaving-7days", "leaving-2d"]
    assert "Removed stale days-left label 'leaving-3d'" in caplog.text


def test_clears_countdown_from_departed_partial_item(plex_cleaner):
    plex = FakePlex(["favorite", "leaving-7days", "leaving-3d"])
    cleaner = plex_cleaner

    cleaner.refresh_days_left_labels(_plex_countdown_library(), plex, [])

    assert plex.labels == ["favorite", "leaving-7days"]


def test_dry_run_reports_hidden_stale_label_without_writing(plex_cleaner, caplog):
    plex = FakePlex(["Remove", "leaving-soon", "leaving-3d"])
    cleaner = plex_cleaner

    with caplog.at_level("INFO"):
        _refresh(cleaner, plex, plex.item(), dry_run=True)

    assert "[DRY-RUN] Would remove label 'leaving-3d' from 'Alpha'" in caplog.text
    assert plex.writes == []


def test_reload_failure_leaves_countdown_labels_unchanged(plex_cleaner, caplog):
    plex = FakePlex(["Remove", "leaving-soon", "leaving-3d"])
    cleaner = plex_cleaner
    item = plex.item()
    plex.fail_read = True

    with caplog.at_level("WARNING"):
        _refresh(cleaner, plex, item)

    assert plex.labels == ["Remove", "leaving-soon", "leaving-3d"]
    assert plex.writes == []
    assert "Could not load full Plex metadata" in caplog.text


@pytest.mark.parametrize("legacy_config", [True, False], ids=["existing-config", "days-left-false"])
def test_existing_config_without_countdown_leaves_partial_item_labels_as_before(plex_cleaner, legacy_config):
    plex = FakePlex(["Remove", "leaving-soon", "leaving-3d", "leaving-7days"])
    cleaner = plex_cleaner
    if legacy_config:
        with open("tests/configs/0.3.6_leaving_soon_labels.yaml") as f:
            library = yaml.safe_load(f)["libraries"][0]
    else:
        library = _plex_countdown_library(days_left=False)

    item = plex.item()
    cleaner._update_leaving_soon_labels(plex, [item], library["leaving_soon"]["labels"], library_config=library)
    cleaner.refresh_days_left_labels(library, plex, [item])

    assert plex.labels == ["Remove", "leaving-soon", "leaving-3d", "leaving-7days"]
    assert plex.writes == []
    assert plex.reads == 0


def test_current_countdown_label_is_left_alone_on_repeated_run(plex_cleaner):
    plex = FakePlex(["leaving-2d", "leaving-soon", "Remove", "leaving-7days", "Leaving Soon 2"])
    cleaner = plex_cleaner
    item = plex.item(full=True)

    _refresh(cleaner, plex, item)

    assert plex.writes == []
    assert plex.reads == 0
    assert plex.labels == ["leaving-2d", "leaving-soon", "Remove", "leaving-7days", "Leaving Soon 2"]
