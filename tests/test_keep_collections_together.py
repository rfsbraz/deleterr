"""keep_collections_together: treat a Plex collection as one unit (#425)."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.constants import COLLECTION_GROUP_KEY
from app.media_cleaner import MediaCleaner
from app.modules.notifications.models import DeletedItem


@pytest.fixture
def media_cleaner():
    config = MagicMock(settings={"plex": {"url": "http://plex", "token": "t"}, "dry_run": True})
    with patch("app.media_cleaner.PlexServer"), \
            patch("app.modules.plex_watch_provider.PlexServer"):
        yield MediaCleaner(config)


def _plex_item(rating_key, title):
    return MagicMock(
        guid=f"plex://movie/{rating_key}", guids=[], ratingKey=rating_key,
        title=title, year=2001, collections=[], genres=[], labels=[],
        studio=None, addedAt=datetime(2015, 1, 1),
    )


def _collection(title, items):
    collection = MagicMock(title=title)
    collection.items.return_value = items
    return collection


def _radarr_movie(rating_key, title):
    return {"id": rating_key, "title": title, "year": 2001, "alternateTitles": [],
            "movieFileId": 1, "sizeOnDisk": 100, "path": f"/movies/{title}"}


LIBRARY = {"name": "Movies", "radarr": "Radarr", "keep_collections_together": True}


def _setup(media_cleaner, titles, collections, watched=(), in_radarr=None):
    """titles: {ratingKey: title}; collections: {name: [ratingKeys]}."""
    items = {k: _plex_item(k, t) for k, t in titles.items()}
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = list(items.values())
    plex_library.collections.return_value = [
        _collection(name, [items[k] for k in keys]) for name, keys in collections.items()
    ]
    media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
    media_cleaner.watch_provider = MagicMock()
    media_cleaner.watch_provider.get_activity.return_value = {
        f"plex://movie/{k}": {
            "last_watched": datetime.now() - timedelta(days=5),
            "title": titles[k], "year": 2001,
        }
        for k in watched
    }
    radarr = MagicMock()
    radarr.get_movies.return_value = [
        _radarr_movie(k, t) for k, t in titles.items()
        if in_radarr is None or k in in_radarr
    ]
    return plex_library, radarr


def _candidates(media_cleaner, radarr, library=LIBRARY):
    return media_cleaner.get_ordered_candidates(library, radarr, "movie")


def _titles(candidates):
    return [c["title"] for c in candidates]


JOHN_WICK = {1: "John Wick", 2: "John Wick 2", 3: "John Wick 3", 4: "Heat"}
WICK_COLLECTION = {"John Wick Collection": [1, 2, 3]}


def test_off_keeps_current_behaviour(media_cleaner):
    """Without the setting a collection is split as before and not even fetched."""
    plex_library, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION, watched=[2])
    library = {"name": "Movies", "radarr": "Radarr", "last_watched_threshold": 30}

    candidates = _candidates(media_cleaner, radarr, library)

    assert sorted(_titles(candidates)) == ["Heat", "John Wick", "John Wick 3"]
    plex_library.collections.assert_not_called()
    assert all(COLLECTION_GROUP_KEY not in c for c in candidates)


def test_all_members_qualify_all_are_candidates_as_a_group(media_cleaner):
    _, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION)

    candidates = _candidates(media_cleaner, radarr)

    assert sorted(_titles(candidates)) == ["Heat", "John Wick", "John Wick 2", "John Wick 3"]
    grouped = [c for c in candidates if c.get(COLLECTION_GROUP_KEY)]
    assert sorted(_titles(grouped)) == ["John Wick", "John Wick 2", "John Wick 3"]
    assert {c[COLLECTION_GROUP_KEY] for c in grouped} == {"John Wick Collection"}
    heat = next(c for c in candidates if c["title"] == "Heat")
    assert COLLECTION_GROUP_KEY not in heat


def test_group_members_are_adjacent_in_order(media_cleaner):
    titles = {1: "A1", 2: "B", 3: "A2", 4: "C"}
    _, radarr = _setup(media_cleaner, titles, {"A": [1, 3]})
    library = LIBRARY

    assert _titles(_candidates(media_cleaner, radarr, library)) == ["A1", "A2", "B", "C"]


def test_one_member_not_qualifying_keeps_all(media_cleaner):
    _, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION, watched=[2])
    library = dict(LIBRARY, last_watched_threshold=30)

    assert _titles(_candidates(media_cleaner, radarr, library)) == ["Heat"]


def test_one_member_excluded_keeps_all(media_cleaner):
    _, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION)
    library = dict(LIBRARY, exclude={"titles": ["John Wick 3"]})

    assert _titles(_candidates(media_cleaner, radarr, library)) == ["Heat"]


def test_member_not_in_radarr_keeps_all(media_cleaner):
    _, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION, in_radarr=[1, 2, 4])

    assert _titles(_candidates(media_cleaner, radarr)) == ["Heat"]


def test_movie_in_no_collection_is_unaffected(media_cleaner):
    _, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION, watched=[1])
    library = dict(LIBRARY, last_watched_threshold=30)

    candidates = _candidates(media_cleaner, radarr, library)

    assert _titles(candidates) == ["Heat"]
    assert COLLECTION_GROUP_KEY not in candidates[0]


def test_leaving_soon_collection_is_ignored(media_cleaner):
    """Films tagged Leaving Soon must not tie unrelated films together."""
    titles = {1: "Heat", 2: "Alien", 3: "Up"}
    _, radarr = _setup(
        media_cleaner, titles, {"Leaving Soon": [1, 2, 3], "Pixar": [3]}, watched=[2],
    )
    library = dict(LIBRARY, last_watched_threshold=30)

    assert sorted(_titles(_candidates(media_cleaner, radarr, library))) == ["Heat", "Up"]


def test_custom_leaving_soon_name_is_ignored(media_cleaner):
    titles = {1: "Heat", 2: "Alien"}
    _, radarr = _setup(media_cleaner, titles, {"Going Away": [1, 2]}, watched=[2])
    library = dict(
        LIBRARY, last_watched_threshold=30,
        leaving_soon={"collection": {"name": "Going Away"}},
    )

    assert _titles(_candidates(media_cleaner, radarr, library)) == ["Heat"]


def test_overlapping_collections_form_one_group(media_cleaner):
    titles = {1: "A", 2: "B", 3: "C", 4: "D"}
    collections = {"AB": [1, 2], "BC": [2, 3]}
    _, radarr = _setup(media_cleaner, titles, collections)
    candidates = _candidates(media_cleaner, radarr)
    assert len({c[COLLECTION_GROUP_KEY] for c in candidates if c["title"] != "D"}) == 1

    _, radarr = _setup(media_cleaner, titles, collections, watched=[3])
    library = dict(LIBRARY, last_watched_threshold=30)
    assert _titles(_candidates(media_cleaner, radarr, library)) == ["D"]


def test_collections_fetch_failure_deletes_nothing(media_cleaner):
    plex_library, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION)
    plex_library.collections.side_effect = Exception("Plex down")

    assert _candidates(media_cleaner, radarr) == []


def test_collections_fetched_once_with_both_settings(media_cleaner):
    plex_library, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION, watched=[4])
    library = dict(LIBRARY, apply_last_watch_threshold_to_collections=True,
                   last_watched_threshold=30)

    _candidates(media_cleaner, radarr, library)

    plex_library.collections.assert_called_once()


def _run_movies(media_cleaner, radarr, plex_library, library, max_actions, preview_next=0):
    return media_cleaner.process_movies(
        library, radarr, plex_library, media_cleaner.watch_provider.get_activity(1), {},
        max_actions, preview_next,
    )


def test_collection_that_does_not_fit_waits_for_next_run(media_cleaner):
    titles = {1: "Solo", 2: "W1", 3: "W2", 4: "W3"}
    plex_library, radarr = _setup(media_cleaner, titles, {"Wick": [2, 3, 4]})
    library = LIBRARY

    _, deleted, preview = _run_movies(media_cleaner, radarr, plex_library, library, 2, 5)

    assert _titles(deleted) == ["Solo"]
    assert _titles(preview) == ["W1", "W2", "W3"]


def test_collection_larger_than_limit_gets_its_own_run(media_cleaner):
    titles = {1: "W1", 2: "W2", 3: "W3", 4: "Solo"}
    plex_library, radarr = _setup(media_cleaner, titles, {"Wick": [1, 2, 3]})
    library = LIBRARY

    _, deleted, _ = _run_movies(media_cleaner, radarr, plex_library, library, 2)

    assert _titles(deleted) == ["W1", "W2", "W3"]


def test_dry_run_logs_the_collection(media_cleaner):
    plex_library, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION)

    with patch("app.media_cleaner.logger") as mock_logger:
        _run_movies(media_cleaner, radarr, plex_library, LIBRARY, 10)

    extras = {
        c.kwargs["title"]: c.kwargs.get("extra_info")
        for c in mock_logger.log_deletion.call_args_list
    }
    assert extras["John Wick 2"] == "collection: John Wick Collection"
    assert extras["Heat"] is None


def test_off_runs_the_same_as_main(media_cleaner):
    """Default off: same candidates and deletions as the setting never existing."""
    plex_library, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION, watched=[2])
    library = {"name": "Movies", "radarr": "Radarr", "last_watched_threshold": 30}

    _, deleted, preview = _run_movies(media_cleaner, radarr, plex_library, library, 2, 5)

    assert _titles(deleted) == ["John Wick", "John Wick 3"]
    assert _titles(preview) == ["Heat"]
    radarr.del_movie.assert_not_called()


def test_deleted_item_shows_collection():
    item = DeletedItem.from_radarr(
        {"title": "John Wick", "year": 2014, "sizeOnDisk": 1, COLLECTION_GROUP_KEY: "John Wick Collection"},
        "Movies", "Radarr",
    )
    assert item.format_title() == "John Wick (2014) [collection: John Wick Collection]"
    assert item.format_title_with_library() == "[Movies] John Wick (2014) [collection: John Wick Collection]"


def test_deleted_item_without_collection_is_unchanged():
    item = DeletedItem.from_radarr({"title": "Heat", "year": 1995}, "Movies", "Radarr")
    assert item.format_title() == "Heat (1995)"
    assert item.format_title_with_library() == "[Movies] Heat (1995)"


# --- Deleterr layer: leaving soon batches, dry-run output ---------------------


@pytest.fixture
def deleterr_instance():
    from app.deleterr import Deleterr

    instance = object.__new__(Deleterr)
    instance.config = MagicMock(settings={"dry_run": True, "libraries": []})
    instance.media_server = MagicMock()
    instance.media_cleaner = MagicMock()
    instance.state_manager = MagicMock()
    instance.notifications = MagicMock()
    instance.libraries_processed = 0
    instance.libraries_failed = 0
    return instance


def _candidate(movie_id, title, group=None):
    movie = {"id": movie_id, "title": title, "year": 2020, "tmdbId": movie_id, "sizeOnDisk": 10}
    if group:
        movie[COLLECTION_GROUP_KEY] = group
    return movie


def _death_row(deleterr, candidates, library):
    deleterr._get_death_row_items = MagicMock(return_value=[])
    deleterr._get_deletion_candidates = MagicMock(return_value=candidates)
    deleterr.media_server.find_item.side_effect = lambda lib, tmdb_id=None, **kw: MagicMock(ratingKey=tmdb_id)
    return deleterr._process_death_row(library, MagicMock(), "movie")


LEAVING_SOON = {"collection": {"name": "Leaving Soon"}, "batch_size": 2}


def test_leaving_soon_batch_never_splits_a_collection(deleterr_instance):
    candidates = [_candidate(1, "W1", "Wick"), _candidate(2, "W2", "Wick"),
                  _candidate(3, "W3", "Wick"), _candidate(4, "Solo")]
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON,
               "keep_collections_together": True}

    _, _, preview, *_ = _death_row(deleterr_instance, candidates, library)

    assert [m["title"] for m in preview] == ["W1", "W2", "W3"]


def test_leaving_soon_collection_that_does_not_fit_waits(deleterr_instance):
    candidates = [_candidate(1, "Solo"), _candidate(2, "W1", "Wick"),
                  _candidate(3, "W2", "Wick"), _candidate(4, "W3", "Wick")]
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON,
               "keep_collections_together": True}

    _, _, preview, *_ = _death_row(deleterr_instance, candidates, library)

    assert [m["title"] for m in preview] == ["Solo"]


def test_leaving_soon_batch_without_collections_is_a_plain_slice(deleterr_instance):
    candidates = [_candidate(i, f"M{i}") for i in range(1, 5)]
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON,
               "keep_collections_together": True}

    _, _, preview, *_ = _death_row(deleterr_instance, candidates, library)

    assert [m["title"] for m in preview] == ["M1", "M2"]


def test_dry_run_leaving_soon_lists_collection(deleterr_instance):
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON,
               "keep_collections_together": True}
    preview = [_candidate(1, "W1", "Wick"), _candidate(4, "Solo")]

    with patch("app.deleterr.logger") as mock_logger:
        deleterr_instance._process_library_leaving_soon(library, preview, "movie")

    lines = [c.args[0] % c.args[1:] for c in mock_logger.info.call_args_list if c.args]
    assert any("W1 (2020) [collection: Wick]" in line for line in lines)
    assert any(line.endswith("Solo (2020)") for line in lines)


def test_preview_log_lists_collection(deleterr_instance):
    with patch("app.deleterr.logger") as mock_logger:
        deleterr_instance._log_preview([_candidate(1, "W1", "Wick")], "movie")

    lines = [c.args[0] % c.args[1:] for c in mock_logger.info.call_args_list if c.args]
    assert any("W1" in line and "[collection: Wick]" in line for line in lines)


def test_death_row_deletion_log_names_the_collection(deleterr_instance):
    movie = _candidate(1, "W1", "Wick")
    deleterr_instance._get_death_row_items = MagicMock(return_value=[MagicMock(ratingKey=1)])
    deleterr_instance._get_deletion_candidates = MagicMock(return_value=[movie])
    deleterr_instance.media_server.find_item.side_effect = lambda lib, **kw: MagicMock(ratingKey=1)

    with patch("app.deleterr.logger") as mock_logger:
        deleterr_instance._process_death_row(
            {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON}, MagicMock(), "movie"
        )

    assert mock_logger.log_deletion.call_args.kwargs["extra_info"] == "collection: Wick"


# --- review follow-ups: partial death row, previews, on-demand ----------------


def test_death_row_with_only_part_of_a_collection_deletes_nothing(deleterr_instance):
    group = [_candidate(i, f"W{i}", "Wick") for i in (1, 2, 3)]
    deleterr_instance._get_death_row_items = MagicMock(return_value=[MagicMock(ratingKey=1)])
    deleterr_instance._get_deletion_candidates = MagicMock(return_value=group)
    deleterr_instance.media_server.find_item.side_effect = (
        lambda lib, tmdb_id=None, **kw: MagicMock(ratingKey=tmdb_id)
    )
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON,
               "keep_collections_together": True}

    _, deleted, preview, *_ = deleterr_instance._process_death_row(library, MagicMock(), "movie")

    assert deleted == []
    assert [m["title"] for m in preview] == ["W1", "W2", "W3"]


def test_death_row_with_a_whole_collection_deletes_all(deleterr_instance):
    group = [_candidate(i, f"W{i}", "Wick") for i in (1, 2, 3)]
    deleterr_instance._get_death_row_items = MagicMock(
        return_value=[MagicMock(ratingKey=i) for i in (1, 2, 3)]
    )
    deleterr_instance._get_deletion_candidates = MagicMock(return_value=group)
    deleterr_instance.media_server.find_item.side_effect = (
        lambda lib, tmdb_id=None, **kw: MagicMock(ratingKey=tmdb_id)
    )
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON,
               "keep_collections_together": True}

    _, deleted, *_ = deleterr_instance._process_death_row(library, MagicMock(), "movie")

    assert [m["title"] for m in deleted] == ["W1", "W2", "W3"]


def test_preview_candidates_do_not_split_a_collection(media_cleaner):
    titles = {1: "Solo", 2: "W1", 3: "W2", 4: "W3"}
    plex_library, radarr = _setup(media_cleaner, titles, {"Wick": [2, 3, 4]})

    _, deleted, preview = _run_movies(media_cleaner, radarr, plex_library, LIBRARY, 2, 1)

    assert _titles(deleted) == ["Solo"]
    assert _titles(preview) == ["W1", "W2", "W3"]


def test_free_up_ignores_the_option():
    """--free-up deletes one movie at a time, so it does not group collections."""
    from app.on_demand import OnDemandCleaner

    config = MagicMock(settings={
        "dry_run": True, "sonarr": [], "radarr": [], "plex": {"url": "http://p", "token": "t"},
        "libraries": [{"name": "Movies", "radarr": "R", "keep_collections_together": True}],
    })
    with patch("app.on_demand.PlexMediaServer"), patch("app.on_demand.MediaCleaner"), \
            patch("app.on_demand.NotificationManager"):
        cleaner = OnDemandCleaner(config)
    cleaner.radarr = {"R": MagicMock()}
    cleaner.media_cleaner.get_ordered_candidates.return_value = []

    cleaner._gather_candidates([{"path": "/data", "libraries": []}], target_bytes=1)

    asked = cleaner.media_cleaner.get_ordered_candidates.call_args.args[0]
    assert asked["keep_collections_together"] is False


def test_collection_load_warning_names_the_option_in_use(media_cleaner):
    plex_library, radarr = _setup(media_cleaner, JOHN_WICK, WICK_COLLECTION)
    plex_library.collections.side_effect = Exception("Plex down")

    with patch("app.media_cleaner.logger") as mock_logger:
        _candidates(media_cleaner, radarr)

    message = mock_logger.warning.call_args.args[0]
    assert "keep_collections_together can't be verified" in message
    assert "apply_last_watch_threshold_to_collections" not in message


def test_failed_delete_keeps_the_rest_of_the_collection(deleterr_instance):
    group = [_candidate(i, f"W{i}", "Wick") for i in (1, 2, 3)]
    deleterr_instance.config.settings["dry_run"] = False
    deleterr_instance._get_death_row_items = MagicMock(
        return_value=[MagicMock(ratingKey=i) for i in (1, 2, 3)]
    )
    deleterr_instance._get_deletion_candidates = MagicMock(return_value=group)
    deleterr_instance.media_server.find_item.side_effect = (
        lambda lib, tmdb_id=None, **kw: MagicMock(ratingKey=tmdb_id)
    )
    radarr = MagicMock()
    radarr.del_movie.side_effect = Exception("Radarr down")
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": LEAVING_SOON,
               "keep_collections_together": True}

    _, deleted, *_ = deleterr_instance._process_death_row(library, radarr, "movie")

    assert deleted == []
    assert radarr.del_movie.call_count == 1


def test_take_batch_none_limit_takes_everything():
    from app.media_cleaner import take_batch

    items = [{"id": 1}, {"id": 2}]
    assert take_batch(items, None) == items
