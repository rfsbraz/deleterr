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


# --- Copilot follow-ups: staggered expiry, partial death row, free-up, previews ---

from datetime import datetime, timedelta  # noqa: E402

OLD = (datetime.now() - timedelta(days=30)).isoformat()
RECENT = datetime.now().isoformat()
KEEP_DURATION = {
    "name": "Movies", "radarr": "Radarr", "keep_collections_together": True,
    "leaving_soon": {"collection": {"name": "Leaving Soon"}, "duration": "7d", "batch_size": 5},
}


def _death_row_with_dates(deleterr, group, tagged, dates, library=KEEP_DURATION):
    """tagged: ratingKeys on death row; dates: {ratingKey: iso timestamp} in state."""
    deleterr._get_death_row_items = MagicMock(
        return_value=[MagicMock(ratingKey=k, title=f"W{k}") for k in tagged]
    )
    deleterr._get_deletion_candidates = MagicMock(return_value=group)
    deleterr.state_manager.get_tagged_dates.return_value = {str(k): v for k, v in dates.items()}
    deleterr.media_server.find_item.side_effect = lambda lib, tmdb_id=None, **kw: MagicMock(ratingKey=tmdb_id)
    return deleterr._process_death_row(library, MagicMock(), "movie")


def _wick():
    return [_candidate(i, f"W{i}", "Wick") for i in (1, 2, 3)]


def test_staggered_expiry_holds_the_whole_collection(deleterr_instance):
    result = _death_row_with_dates(
        deleterr_instance, _wick(), [1, 2, 3], {1: OLD, 2: OLD, 3: RECENT},
    )
    _, deleted, preview, saved, *_ = result

    assert deleted == []
    assert sorted(m["title"] for m in preview) == ["W1", "W2", "W3"]
    assert saved == []


def test_collection_is_deleted_once_every_member_has_expired(deleterr_instance):
    _, deleted, *_ = _death_row_with_dates(
        deleterr_instance, _wick(), [1, 2, 3], {1: OLD, 2: OLD, 3: OLD},
    )
    assert sorted(m["title"] for m in deleted) == ["W1", "W2", "W3"]


def test_partially_tagged_collection_is_completed_not_saved(deleterr_instance):
    """Two of three are on death row and expired: nothing is deleted, the third joins."""
    _, deleted, preview, saved, *_ = _death_row_with_dates(
        deleterr_instance, _wick(), [1, 2], {1: OLD, 2: OLD},
    )

    assert deleted == []
    assert sorted(m["title"] for m in preview) == ["W1", "W2", "W3"]
    assert saved == []


def test_partially_tagged_waiting_collection_is_completed(deleterr_instance):
    """One member is waiting on its duration and two are untagged: the whole group is previewed."""
    _, deleted, preview, saved, *_ = _death_row_with_dates(
        deleterr_instance, _wick(), [1], {1: RECENT},
    )

    assert deleted == []
    assert sorted(m["title"] for m in preview) == ["W1", "W2", "W3"]
    assert saved == []


def test_mixed_expiry_without_the_option_deletes_the_expired_as_on_main(deleterr_instance):
    library = {k: v for k, v in KEEP_DURATION.items() if k != "keep_collections_together"}
    plain = [_candidate(i, f"W{i}") for i in (1, 2, 3)]
    deleterr_instance.config.settings["dry_run"] = True

    _, deleted, preview, *_ = _death_row_with_dates(
        deleterr_instance, plain, [1, 2, 3], {1: OLD, 2: OLD, 3: RECENT}, library,
    )

    assert sorted(m["title"] for m in deleted) == ["W1", "W2"]
    assert [m["title"] for m in preview] == ["W3"]


def test_preview_keeps_the_collection_whole_through_process_library_movies(media_cleaner):
    titles = {1: "Solo", 2: "W1", 3: "W2", 4: "W3"}
    plex_library, radarr = _setup(media_cleaner, titles, {"Wick": [2, 3, 4]})
    library = dict(LIBRARY, max_actions_per_run=2, preview_next=1)
    media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
    plex_library.totalSize = 4
    media_cleaner.get_trakt_items = MagicMock(return_value={})
    media_cleaner.get_mdblist_items = MagicMock(return_value={})
    media_cleaner.get_imdb_items = MagicMock(return_value={})
    media_cleaner.get_movie_activity = MagicMock(return_value={})
    media_cleaner.guard_empty_watch_activity = MagicMock()

    with patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True):
        _, deleted, preview = media_cleaner.process_library_movies(library, radarr)

    assert _titles(deleted) == ["Solo"]
    assert _titles(preview) == ["W1", "W2", "W3"]


# --- on-demand --free-up -----------------------------------------------------


def _free_up_cleaner(libraries, dry_run=False):
    from app.on_demand import OnDemandCleaner

    config = MagicMock(settings={
        "dry_run": dry_run, "sonarr": [], "radarr": [], "plex": {"url": "http://p", "token": "t"},
        "libraries": libraries,
    })
    with patch("app.on_demand.PlexMediaServer"), patch("app.on_demand.MediaCleaner"), \
            patch("app.on_demand.NotificationManager"):
        cleaner = OnDemandCleaner(config)
    cleaner.radarr = {"R": MagicMock()}
    return cleaner


def _wick_on_disk(paths, label="Wick"):
    movies = []
    for i, path in enumerate(paths, start=1):
        movie = {"id": i, "title": f"W{i}", "path": path, "sizeOnDisk": 100}
        if label:
            movie[COLLECTION_GROUP_KEY] = label
        movies.append(movie)
    return movies


FREE_UP_LIBRARY = {"name": "Movies", "radarr": "R", "keep_collections_together": True}


def _gathered(cleaner, candidates, disks=("/data",)):
    cleaner.media_cleaner.get_ordered_candidates.return_value = candidates
    targets = [{"path": p, "free_space": 0, "target": 1000, "deficit": 1000,
                "libraries": [], "instance": MagicMock()} for p in disks]
    cleaner.disks_by_instance = {("radarr", "R"): set(disks)}
    cleaner._gather_candidates(targets, target_bytes=1000)
    return targets


def test_free_up_queues_a_collection_on_one_disk_as_a_unit():
    cleaner = _free_up_cleaner([FREE_UP_LIBRARY])
    solo = {"id": 9, "title": "Solo", "path": "/data/Solo", "sizeOnDisk": 1}

    (disk,) = _gathered(cleaner, [solo] + _wick_on_disk(["/data/a", "/data/b", "/data/c"]))

    assert [i["title"] for i in disk["libraries"][0]["queue"]] == ["Solo", "W1", "W2", "W3"]
    asked = cleaner.media_cleaner.get_ordered_candidates.call_args.args[0]
    assert asked["keep_collections_together"] is True


def test_free_up_skips_a_collection_with_a_member_on_another_disk():
    cleaner = _free_up_cleaner([FREE_UP_LIBRARY])

    (disk,) = _gathered(cleaner, _wick_on_disk(["/data/a", "/data/b", "/elsewhere/c"]))

    assert disk["libraries"] == []


def test_free_up_skips_a_collection_split_across_targeted_disks():
    cleaner = _free_up_cleaner([FREE_UP_LIBRARY])

    disks = _gathered(cleaner, _wick_on_disk(["/data/a", "/data/b", "/more/c"]), ("/data", "/more"))

    assert all(d["libraries"] == [] for d in disks)


def test_free_up_deletes_the_whole_collection_even_when_the_target_is_met_early():
    cleaner = _free_up_cleaner([FREE_UP_LIBRARY])
    queue = _wick_on_disk(["/data/a", "/data/b", "/data/c"])
    disk = {"path": "/data", "free_space": 0, "target": 50, "deficit": 50, "instance": MagicMock(),
            "libraries": [{"library": FREE_UP_LIBRARY, "instance": MagicMock(),
                           "media_type": "movie", "queue": queue}]}

    cleaner._process_disk(disk)

    assert cleaner.media_cleaner.delete_movie_if_allowed.call_count == 3
    assert disk["freed"] == 300


def test_free_up_stops_a_collection_after_a_failed_delete():
    cleaner = _free_up_cleaner([FREE_UP_LIBRARY])
    queue = _wick_on_disk(["/data/a", "/data/b", "/data/c"])
    cleaner.media_cleaner.delete_movie_if_allowed.side_effect = [None, Exception("boom"), None]
    disk = {"path": "/data", "free_space": 0, "target": 1000, "deficit": 1000, "instance": MagicMock(),
            "libraries": [{"library": FREE_UP_LIBRARY, "instance": MagicMock(),
                           "media_type": "movie", "queue": queue}]}

    cleaner._process_disk(disk)

    assert cleaner.media_cleaner.delete_movie_if_allowed.call_count == 2


def test_free_up_without_the_option_deletes_one_at_a_time_as_before():
    library = {"name": "Movies", "radarr": "R"}
    cleaner = _free_up_cleaner([library])
    queue = _wick_on_disk(["/data/a", "/data/b", "/data/c"], label=None)
    disk = {"path": "/data", "free_space": 0, "target": 50, "deficit": 50, "instance": MagicMock(),
            "libraries": [{"library": library, "instance": MagicMock(),
                           "media_type": "movie", "queue": queue}]}

    cleaner._process_disk(disk)

    assert cleaner.media_cleaner.delete_movie_if_allowed.call_count == 1


# --- QA round 3: batch capacity, all-waiting shortcut, failed deletes ------------


def _run_death_row(deleterr, candidates, tagged, dates, library, instance=None, dry_run=True):
    """Death row with real tmdbIds, so the universe check treats tagged items as this entry's."""
    deleterr.config.settings["dry_run"] = dry_run
    instance = instance or MagicMock()
    instance.get_movies.return_value = candidates
    deleterr.media_server.get_guids.side_effect = lambda item: {"tmdb_id": item.ratingKey}
    deleterr.media_server.find_item.side_effect = lambda lib, tmdb_id=None, **kw: MagicMock(ratingKey=tmdb_id)
    deleterr._get_death_row_items = MagicMock(
        return_value=[MagicMock(ratingKey=k, title=f"W{k}") for k in tagged]
    )
    deleterr._get_deletion_candidates = MagicMock(return_value=candidates)
    deleterr.state_manager.get_tagged_dates.return_value = {str(k): v for k, v in dates.items()}
    return deleterr._process_death_row(library, instance, "movie")


def _library(batch_size, duration=None, keep=True):
    leaving_soon = {"collection": {"name": "Leaving Soon"}, "batch_size": batch_size}
    if duration:
        leaving_soon["duration"] = duration
    library = {"name": "Movies", "radarr": "Radarr", "leaving_soon": leaving_soon}
    if keep:
        library["keep_collections_together"] = True
    return library


def _four_film_collection_and_solos(solos=(5, 6)):
    return (
        [_candidate(i, f"W{i}", "Wick") for i in (1, 2, 3, 4)]
        + [_candidate(i, f"S{i}") for i in solos]
    )


def test_held_collection_fills_the_batch(deleterr_instance):
    """Three of four tagged, batch_size 2: the collection is the whole preview."""
    _, _, preview, *_ = _run_death_row(
        deleterr_instance, _four_film_collection_and_solos(), [1, 2, 3], {}, _library(2),
    )

    assert sorted(m["title"] for m in preview) == ["W1", "W2", "W3", "W4"]


def test_new_candidates_only_fill_the_slots_a_held_collection_leaves(deleterr_instance):
    """A held collection of four takes four of five slots, so one solo film is added."""
    _, _, preview, *_ = _run_death_row(
        deleterr_instance, _four_film_collection_and_solos((5, 6, 7)), [1, 2, 3], {}, _library(5),
    )

    assert sorted(m["title"] for m in preview) == ["S5", "W1", "W2", "W3", "W4"]


def test_oversized_new_collection_is_not_added_beside_a_held_one(deleterr_instance):
    held = [_candidate(i, f"H{i}", "Held") for i in (1, 2)]
    other = [_candidate(i, f"O{i}", "Other") for i in (3, 4, 5)]
    _, _, preview, *_ = _run_death_row(deleterr_instance, held + other, [1], {}, _library(2))

    assert sorted(m["title"] for m in preview) == ["H1", "H2"]


def test_waiting_member_still_completes_its_collection(deleterr_instance):
    """One tagged member is waiting on its duration: untagged members are tagged now."""
    result = _run_death_row(
        deleterr_instance, _four_film_collection_and_solos(()), [1], {1: RECENT},
        _library(5, duration="7d"),
    )
    _, deleted, preview, saved, *_ = result

    assert preview is not None
    assert deleted == [] and saved == []
    assert sorted(m["title"] for m in preview) == ["W1", "W2", "W3", "W4"]


def test_waiting_members_without_the_option_still_skip_the_scan(deleterr_instance):
    plain = [_candidate(i, f"M{i}") for i in (1, 2)]
    result = _run_death_row(
        deleterr_instance, plain, [1], {1: RECENT}, _library(5, duration="7d", keep=False),
    )

    assert result[2] is None
    deleterr_instance._get_deletion_candidates.assert_not_called()


def test_failed_collection_delete_keeps_the_rest_tagged_with_their_dates(deleterr_instance):
    instance = MagicMock()

    def del_movie(movie_id, **kwargs):
        if movie_id == 2:
            raise Exception("Radarr down")

    instance.del_movie.side_effect = del_movie
    _, deleted, preview, saved, *_ = _run_death_row(
        deleterr_instance, _four_film_collection_and_solos(()), [1, 2, 3, 4],
        {1: OLD, 2: OLD, 3: OLD, 4: OLD}, _library(5, duration="7d"), instance, dry_run=False,
    )

    assert [m["title"] for m in deleted] == ["W1"]
    assert sorted(m["title"] for m in preview) == ["W2", "W3", "W4"]
    assert saved == []
    removed = deleterr_instance.state_manager.remove_items.call_args.args[1]
    assert removed == [1]


def test_failed_delete_with_duration_stays_tagged_without_the_option(deleterr_instance):
    """A failed delete stays in Leaving Soon when duration is set (#465).

    keep_collections_together is off. The titles keep their original dates:
    nothing is removed from state, so the next run retries them.
    """
    instance = MagicMock()
    instance.del_movie.side_effect = Exception("Radarr down")
    plain = [_candidate(i, f"M{i}") for i in (1, 2)]

    _, deleted, preview, *_ = _run_death_row(
        deleterr_instance, plain, [1, 2], {1: OLD, 2: OLD},
        _library(5, duration="7d", keep=False), instance, dry_run=False,
    )

    assert deleted == []
    assert sorted(m["title"] for m in preview) == ["M1", "M2"]
    deleterr_instance.state_manager.remove_items.assert_not_called()


def test_blank_limits_with_the_option_on_preview_everything(deleterr_instance):
    library = {"name": "Movies", "radarr": "Radarr", "keep_collections_together": True,
               "max_actions_per_run": None, "leaving_soon": {"collection": {"name": "Leaving Soon"}}}

    _, _, preview, *_ = _run_death_row(
        deleterr_instance, _four_film_collection_and_solos(), [1], {}, library,
    )

    assert len(preview) == 6
