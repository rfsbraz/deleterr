import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, Mock, patch

import pytest
from requests.exceptions import Timeout
from pyarr.exceptions import PyarrResourceNotFound, PyarrServerError

import app.media_cleaner
from app.config import Config
from app.media_cleaner import (
    ConfigurationError,
    DEFAULT_MAX_ACTIONS_PER_RUN,
    MediaCleaner,
    PlexLibraryIndex,
    WatchActivityIndex,
    PartialDeletionError,
    check_excluded_radarr_fields,
    find_watched_data,
    library_meets_disk_space_threshold,
    normalize_title,
)


@pytest.mark.parametrize("media", ["movies", "shows"])
@pytest.mark.parametrize("failure_stage", ["deletion", "candidate_iteration"])
def test_partial_library_failure_carries_only_confirmed_deletions(media, failure_stage, standard_config):
    cleaner = MediaCleaner(standard_config)
    cleaner.config.settings = {"action_delay": 0}
    first = {"title": "Confirmed", "sizeOnDisk": 100}
    second = {"title": "Unconfirmed", "sizeOnDisk": 200}
    failure = Timeout("Later request failed")

    def candidates():
        yield first
        if failure_stage == "candidate_iteration":
            raise failure
        yield second

    cleaner.process_library_rules = MagicMock(return_value=candidates())
    process_one = MagicMock(side_effect=[100, failure])
    setattr(cleaner, "process_movie" if media == "movies" else "process_show", process_one)
    args = [{}, MagicMock(), MagicMock(), MagicMock(), MagicMock(), 0]
    if media == "shows":
        args.insert(3, [])
    with pytest.raises(PartialDeletionError) as caught:
        getattr(cleaner, f"process_{media}")(*args)
    assert caught.value.error is failure
    assert caught.value.saved_space == 100
    assert caught.value.deleted_items == (first,)


@pytest.fixture
def standard_config():
    return MagicMock(
        settings={
            "max_actions_per_run": 10,
            "sonarr": {"api_key": "test_api_key", "url": "http://localhost:8989"},
            "plex": {
                "url": "http://localhost:32400",
                "api_key": "test_api_key",
            },
            "tautulli": {"url": "http://localhost:8181", "api_key": "test_api_key"},
        }
    )


@pytest.fixture
def media_cleaner(standard_config):
    return MediaCleaner(standard_config)


@patch("app.modules.imdb.requests.post")
@patch("app.modules.imdb.requests.get")
def test_imdb_verifies_tls_when_local_ssl_verify_is_false(
    mock_get, mock_post, standard_config, mock_plex_server
):
    """ssl_verify false stays on local Plex and does not apply to IMDb."""
    standard_config.settings["ssl_verify"] = False
    cleaner = MediaCleaner(standard_config)

    session = mock_plex_server.call_args.kwargs["session"]
    assert session.verify is False

    hash_response = MagicMock()
    hash_response.text = "ab" * 32
    hash_response.raise_for_status = MagicMock()
    mock_get.return_value = hash_response
    page = MagicMock(status_code=200)
    page.json.return_value = {
        "data": {
            "list": {
                "titleListItemSearch": {
                    "total": 0,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "edges": [],
                }
            }
        }
    }
    mock_post.return_value = page

    assert cleaner.imdb._fetch_list_items("ls006405458", 10) == []
    assert mock_get.call_args.kwargs["verify"] is True
    assert mock_post.call_args.kwargs["verify"] is True


@pytest.fixture(autouse=True)
def mock_plex_server():
    with patch("app.media_cleaner.PlexServer", return_value=MagicMock()) as mock_plex:
        yield mock_plex


class TestLibraryMeetsDiskSpaceThreshold(unittest.TestCase):
    def setUp(self):
        self.pyarr = Mock()
        self.library = {
            "disk_size_threshold": [{"path": "/data/media/local", "threshold": "1TB"}],
            "name": "Test Library",
        }

    def test_meets_threshold(self):
        self.pyarr.get_disk_space.return_value = [
            {"path": "/data/media/local", "freeSpace": 500000000000}  # 500GB
        ]
        self.assertTrue(library_meets_disk_space_threshold(self.library, self.pyarr))

    def test_does_not_meet_threshold(self):
        self.pyarr.get_disk_space.return_value = [
            {"path": "/data/media/local", "freeSpace": 2000000000000}  # 2TB
        ]
        self.assertFalse(library_meets_disk_space_threshold(self.library, self.pyarr))

    def test_folder_not_found(self):
        self.pyarr.get_disk_space.return_value = [
            {"path": "/data/media/other", "freeSpace": 500000000000}
        ]
        with self.assertRaises(ConfigurationError) as context:
            library_meets_disk_space_threshold(self.library, self.pyarr)
        self.assertIn("/data/media/local", str(context.exception))
        self.assertIn("Test Library", str(context.exception))

    def test_unset_disk_size_threshold(self):
        del self.library["disk_size_threshold"]
        self.assertTrue(library_meets_disk_space_threshold(self.library, self.pyarr))


class TestFindWatchedData(unittest.TestCase):
    def setUp(self):
        self.activity_data = {
            "guid1": {"title": "Title1", "year": 2000},
            "guid2": {"title": "Title2", "year": 2001},
            "guid3": {"title": "Title3", "year": 2002},
        }

    def test_guid_in_activity_data(self):
        plex_media_item = Mock()
        plex_media_item.guid = "guid1"
        plex_media_item.title = "Title1"
        plex_media_item.year = 2000
        self.assertEqual(
            find_watched_data(plex_media_item, self.activity_data),
            self.activity_data["guid1"],
        )

    def test_guid_in_guid(self):
        plex_media_item = Mock()
        plex_media_item.guid = "guid1"
        plex_media_item.title = "Title4"
        plex_media_item.year = 2003
        self.assertEqual(
            find_watched_data(plex_media_item, self.activity_data),
            self.activity_data["guid1"],
        )

    def test_title_match(self):
        plex_media_item = Mock()
        plex_media_item.guid = "guid2"
        plex_media_item.title = "Title2"
        plex_media_item.year = 2001
        self.assertEqual(
            find_watched_data(plex_media_item, self.activity_data),
            self.activity_data["guid2"],
        )

    def test_year_difference_less_than_one(self):
        plex_media_item = Mock()
        plex_media_item.guid = "guid4"
        plex_media_item.title = "Title3"
        plex_media_item.year = 2003
        self.assertEqual(
            find_watched_data(plex_media_item, self.activity_data),
            self.activity_data["guid3"],
        )

    def test_rating_key_match_episode_year_differs_from_show(self):
        """TV shows: episode GUID and year don't match the show, only rating key works.

        This is the real-world scenario from issue #247: Tautulli returns the
        episode's air year (e.g. 2026) but Plex has the show's premiere year
        (e.g. 1989). Neither GUID match nor title+year match can work here.
        """
        activity_data = {
            "plex://episode/abc123": {"title": "The Simpsons", "year": 2026},
            "12345": {"title": "The Simpsons", "year": 2026},
        }
        plex_media_item = Mock()
        plex_media_item.guid = "plex://show/def456"
        plex_media_item.ratingKey = 12345
        plex_media_item.title = "The Simpsons"
        plex_media_item.year = 1989  # Show premiere year, NOT episode year
        self.assertEqual(
            find_watched_data(plex_media_item, activity_data),
            activity_data["12345"],
        )

    def test_rating_key_match_no_guid_entry(self):
        """Rating key lookup works when activity data has no GUID entry at all."""
        activity_data = {
            "99999": {"title": "Breaking Bad", "year": 2013},
        }
        plex_media_item = Mock()
        plex_media_item.guid = "plex://show/xyz"
        plex_media_item.ratingKey = 99999
        plex_media_item.title = "Breaking Bad"
        plex_media_item.year = 2008  # Premiere year differs from last episode year
        self.assertEqual(
            find_watched_data(plex_media_item, activity_data),
            activity_data["99999"],
        )

    def test_no_match(self):
        plex_media_item = Mock()
        plex_media_item.guid = "guid4"
        plex_media_item.title = "Title4"
        plex_media_item.year = 2004
        self.assertIsNone(find_watched_data(plex_media_item, self.activity_data))

    def test_numeric_rating_key_does_not_substring_match_plex_guid(self):
        """Numeric activity keys must not match as a substring of a Plex GUID.

        Issue #406: Tautulli history for another title stored under rating key
        "40" was applied to The Batman because its GUID ends in ...7be040.
        """
        activity_data = {
            "40": {"title": "2012", "year": 2009},
        }
        plex_media_item = Mock()
        plex_media_item.guid = "plex://movie/5d776c8fad5437001f7be040"
        plex_media_item.ratingKey = 144005
        plex_media_item.title = "The Batman"
        plex_media_item.year = 2022
        self.assertIsNone(find_watched_data(plex_media_item, activity_data))

    def test_exact_rating_key_match_still_works_for_tv_show(self):
        """Exact rating-key matches still work for TV shows (issue #406)."""
        activity_data = {
            "plex://episode/abc123": {"title": "The Simpsons", "year": 2026},
            "12345": {"title": "The Simpsons", "year": 2026},
        }
        plex_media_item = Mock()
        plex_media_item.guid = "plex://show/def456"
        plex_media_item.ratingKey = 12345
        plex_media_item.title = "The Simpsons"
        plex_media_item.year = 1989
        self.assertEqual(
            find_watched_data(plex_media_item, activity_data),
            activity_data["12345"],
        )

    def test_real_guid_substring_match_still_works(self):
        """A non-numeric GUID fragment may still match as a substring (issue #406)."""
        guid_fragment = "5d776c8fad5437001f7be040"
        activity_data = {
            guid_fragment: {"title": "2012", "year": 2009},
        }
        plex_media_item = Mock()
        plex_media_item.guid = f"plex://movie/{guid_fragment}"
        plex_media_item.ratingKey = 144005
        plex_media_item.title = "The Batman"
        plex_media_item.year = 2022
        self.assertEqual(
            find_watched_data(plex_media_item, activity_data),
            activity_data[guid_fragment],
        )


@patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True)
@patch("app.media_cleaner._get_config_value", return_value=10)
@patch.object(MediaCleaner, "filter_shows")
@patch.object(MediaCleaner, "get_trakt_items")
@patch.object(MediaCleaner, "get_plex_library")
@patch.object(MediaCleaner, "get_show_activity")
@patch.object(MediaCleaner, "process_shows", return_value=(5, [{"title": "Show"}], []))
def test_process_library(
    mock_process_shows,
    mock_get_show_activity,
    mock_get_plex_library,
    mock_get_trakt_items,
    mock_filter_shows,
    mock_get_config_value,
    mock_library_meets_disk_space_threshold,
    standard_config,
):
    # Arrange
    library = {"name": "Test Library"}
    sonarr_instance = Mock()
    unfiltered_all_show_data = MagicMock()

    # Act
    media_cleaner = MediaCleaner(standard_config)

    result = media_cleaner.process_library(
        library, sonarr_instance, unfiltered_all_show_data
    )

    # Assert
    mock_library_meets_disk_space_threshold.assert_called_once_with(
        library, sonarr_instance
    )
    mock_get_config_value.assert_called_once_with(
        library, "max_actions_per_run", DEFAULT_MAX_ACTIONS_PER_RUN
    )
    mock_filter_shows.assert_called_once_with(library, unfiltered_all_show_data)
    mock_get_trakt_items.assert_called_once_with("show", library)
    mock_get_plex_library.assert_called_once_with(library)
    mock_get_show_activity.assert_called_once_with(
        library, mock_get_plex_library.return_value
    )
    # process_shows now receives an additional preview_next parameter
    mock_process_shows.assert_called_once_with(
        library,
        sonarr_instance,
        mock_get_plex_library.return_value,
        mock_filter_shows.return_value,
        mock_get_show_activity.return_value,
        mock_get_trakt_items.return_value,
        mock_get_config_value.return_value,
        mock_get_config_value.return_value,  # preview_next defaults to max_actions_per_run
        mdblist_items={},
        imdb_items={},
        plex_watchlist_items={},
    )
    assert result == (5, [{"title": "Show"}], [])


@patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=False)
@patch.object(MediaCleaner, "process_shows")
def test_process_library_no_threshold(
    mock_process_shows,
    mock_library_meets_disk_space_threshold,
    standard_config,
):
    # Arrange
    library = {"name": "Test Library"}
    sonarr_instance = Mock()
    unfiltered_all_show_data = MagicMock()

    # Act
    media_cleaner = MediaCleaner(standard_config)

    result = media_cleaner.process_library(
        library, sonarr_instance, unfiltered_all_show_data
    )

    # Assert
    mock_library_meets_disk_space_threshold.assert_called_once_with(
        library, sonarr_instance
    )
    mock_process_shows.assert_not_called()
    assert result == (0, [], [])


@patch.object(MediaCleaner, "process_library_rules", return_value=[{"title": "Show", "statistics": {"sizeOnDisk": 10}}])
@patch.object(MediaCleaner, "process_show", return_value=10)
def test_process_shows(mock_process_show, mock_process_library_rules, standard_config):
    # Arrange
    library = {}
    sonarr_instance = MagicMock()
    plex_library = MagicMock()
    all_show_data = MagicMock()
    show_activity = MagicMock()
    trakt_items = MagicMock()
    max_actions_per_run = 1

    media_cleaner = MediaCleaner(standard_config)

    # Act
    result = media_cleaner.process_shows(
        library,
        sonarr_instance,
        plex_library,
        all_show_data,
        show_activity,
        trakt_items,
        max_actions_per_run,
    )

    # Assert
    mock_process_library_rules.assert_called_once_with(
        library, plex_library, all_show_data, show_activity, trakt_items,
        sonarr_instance=sonarr_instance, mdblist_items={}, imdb_items={},
        plex_watchlist_items={},
    )
    mock_process_show.assert_called_once()
    saved_space, deleted_items, preview_candidates = result
    assert saved_space == 10
    assert len(deleted_items) == 1
    assert len(preview_candidates) == 0


@patch.object(MediaCleaner, "process_library_rules", return_value=[{"title": "Show", "statistics": {"sizeOnDisk": 10}}])
@patch.object(MediaCleaner, "process_show", return_value=10)
@patch("time.sleep")
def test_process_shows_with_delay(
    mock_sleep, mock_process_show, mock_process_library_rules, standard_config
):
    # Arrange
    library = {}
    sonarr_instance = MagicMock()
    plex_library = MagicMock()
    all_show_data = MagicMock()
    show_activity = MagicMock()
    trakt_items = MagicMock()
    max_actions_per_run = 1

    media_cleaner = MediaCleaner(standard_config)
    media_cleaner.config.settings = {"action_delay": 10}

    # Act
    result = media_cleaner.process_shows(
        library,
        sonarr_instance,
        plex_library,
        all_show_data,
        show_activity,
        trakt_items,
        max_actions_per_run,
    )

    # Assert
    mock_process_library_rules.assert_called_once_with(
        library, plex_library, all_show_data, show_activity, trakt_items,
        sonarr_instance=sonarr_instance, mdblist_items={}, imdb_items={},
        plex_watchlist_items={},
    )
    mock_process_show.assert_called_once()
    mock_sleep.assert_called_once_with(10)
    saved_space, deleted_items, preview_candidates = result
    assert saved_space == 10
    assert len(deleted_items) == 1
    assert len(preview_candidates) == 0


@patch.object(
    MediaCleaner,
    "process_library_rules",
    return_value=[{"title": f"Show{i}", "statistics": {"sizeOnDisk": 5}} for i in range(100)],
)
@patch.object(MediaCleaner, "process_show", return_value=5)
def test_process_shows_max_actions(
    mock_process_show, mock_process_library_rules, standard_config
):
    # Arrange
    library = {}
    sonarr_instance = MagicMock()
    plex_library = MagicMock()
    all_show_data = MagicMock()
    show_activity = MagicMock()
    trakt_items = MagicMock()
    max_actions_per_run = 10

    media_cleaner = MediaCleaner(standard_config)

    # Act
    result = media_cleaner.process_shows(
        library,
        sonarr_instance,
        plex_library,
        all_show_data,
        show_activity,
        trakt_items,
        max_actions_per_run,
    )

    # Assert
    mock_process_library_rules.assert_called_once_with(
        library, plex_library, all_show_data, show_activity, trakt_items,
        sonarr_instance=sonarr_instance, mdblist_items={}, imdb_items={},
        plex_watchlist_items={},
    )
    assert mock_process_show.call_count == 10
    # Returns 3-tuple (saved_space, deleted_items, preview_candidates) - preview is empty when preview_next=0 (default)
    saved_space, deleted_items, preview_candidates = result
    assert saved_space == 10 * 5
    assert len(deleted_items) == 10
    assert len(preview_candidates) == 0


def test_process_shows_does_not_count_skipped_show(standard_config):
    """A show Sonarr could not delete is not reported as deleted or freed."""
    skipped = {
        "id": 1,
        "title": "Show A",
        "statistics": {"sizeOnDisk": 5 * 1024 ** 3, "episodeFileCount": 2},
    }
    deleted = {
        "id": 2,
        "title": "Show B",
        "statistics": {"sizeOnDisk": 1024 ** 3, "episodeFileCount": 1},
    }
    sonarr = MagicMock()
    sonarr.get_episode.side_effect = lambda series_id, series=True: (
        [{"id": 11, "episodeFileId": 101}]
        if series_id == 1
        else [{"id": 21, "episodeFileId": 201}]
    )

    def delete_episode_file(file_id):
        if file_id == 101:
            raise PyarrServerError("Episode file is in use", {})

    sonarr.del_episode_file.side_effect = delete_episode_file

    media_cleaner = MediaCleaner(standard_config)
    media_cleaner.config.settings = {"dry_run": False}
    media_cleaner.process_library_rules = MagicMock(return_value=[skipped, deleted])

    saved_space, deleted_items, preview_candidates = media_cleaner.process_shows(
        {"name": "TV Shows", "action_mode": "delete"},
        sonarr,
        MagicMock(),
        [skipped, deleted],
        {},
        {},
        10,
    )

    sonarr.del_series.assert_called_once_with(deleted["id"], delete_files=True, add_exclusion=False)
    assert saved_space == deleted["statistics"]["sizeOnDisk"]
    assert [item["title"] for item in deleted_items] == ["Show B"]
    assert preview_candidates == []


@patch("time.sleep")
def test_process_shows_skipped_show_still_observes_action_delay(mock_sleep, standard_config):
    """A skipped show already called Sonarr, so it must still pause for action_delay."""
    skipped = {
        "id": 1,
        "title": "Show A",
        "statistics": {"sizeOnDisk": 5 * 1024 ** 3, "episodeFileCount": 2},
    }
    deleted = {
        "id": 2,
        "title": "Show B",
        "statistics": {"sizeOnDisk": 1024 ** 3, "episodeFileCount": 1},
    }
    sonarr = MagicMock()
    sonarr.get_episode.side_effect = lambda series_id, series=True: (
        [{"id": 11, "episodeFileId": 101}]
        if series_id == 1
        else [{"id": 21, "episodeFileId": 201}]
    )

    def delete_episode_file(file_id):
        if file_id == 101:
            raise PyarrServerError("Episode file is in use", {})

    sonarr.del_episode_file.side_effect = delete_episode_file

    media_cleaner = MediaCleaner(standard_config)
    media_cleaner.config.settings = {"dry_run": False, "action_delay": 10}
    media_cleaner.process_library_rules = MagicMock(return_value=[skipped, deleted])

    saved_space, deleted_items, preview_candidates = media_cleaner.process_shows(
        {"name": "TV Shows", "action_mode": "delete"},
        sonarr,
        MagicMock(),
        [skipped, deleted],
        {},
        {},
        10,
    )

    sonarr.del_series.assert_called_once_with(deleted["id"], delete_files=True, add_exclusion=False)
    assert saved_space == deleted["statistics"]["sizeOnDisk"]
    assert [item["title"] for item in deleted_items] == ["Show B"]
    assert preview_candidates == []
    assert mock_sleep.call_count == 2
    mock_sleep.assert_called_with(10)


@patch.object(MediaCleaner, "delete_show_if_allowed")
def test_process_show_dry_run(mock_delete_show_if_allowed, standard_config):
    # Arrange
    library = {}
    sonarr_instance = MagicMock()
    sonarr_show = {
        "title": "Test Show",
        "statistics": {"sizeOnDisk": 100, "episodeFileCount": 10},
    }
    actions_performed = 0
    max_actions_per_run = 1

    media_cleaner = MediaCleaner(standard_config)
    media_cleaner.config.settings = {"dry_run": True}

    # Act
    result = media_cleaner.process_show(
        library,
        sonarr_instance,
        sonarr_show,
        actions_performed,
        max_actions_per_run,
    )

    # Assert
    mock_delete_show_if_allowed.assert_not_called()
    assert result == 100


@patch.object(MediaCleaner, "delete_show_if_allowed")
def test_process_show_not_dry_run(mock_delete_show_if_allowed, standard_config):
    # Arrange
    library = {}
    sonarr_instance = MagicMock()
    sonarr_show = {
        "title": "Test Show",
        "statistics": {"sizeOnDisk": 100, "episodeFileCount": 10},
    }
    actions_performed = 0
    max_actions_per_run = 1

    media_cleaner_instance = MediaCleaner(standard_config)
    media_cleaner_instance.config.settings = {"dry_run": False}

    # Act
    result = media_cleaner_instance.process_show(
        library,
        sonarr_instance,
        sonarr_show,
        actions_performed,
        max_actions_per_run,
    )

    # Assert
    mock_delete_show_if_allowed.assert_called_once()
    assert result == 100


@patch.object(MediaCleaner, "delete_show_if_allowed", return_value=False)
def test_process_show_returns_none_when_deletion_skipped(
    mock_delete_show_if_allowed, standard_config
):
    library = {}
    sonarr_show = {
        "title": "Test Show",
        "statistics": {"sizeOnDisk": 100, "episodeFileCount": 10},
    }

    media_cleaner_instance = MediaCleaner(standard_config)
    media_cleaner_instance.config.settings = {"dry_run": False}

    result = media_cleaner_instance.process_show(
        library,
        MagicMock(),
        sonarr_show,
        0,
        1,
    )

    mock_delete_show_if_allowed.assert_called_once()
    assert result is None


@patch.object(MediaCleaner, "delete_show_if_allowed")
def test_process_show_missing_dry_run_defaults_to_dry_run(
    mock_delete_show_if_allowed, standard_config
):
    # Arrange
    library = {}
    sonarr_instance = MagicMock()
    sonarr_show = {
        "title": "Test Show",
        "statistics": {"sizeOnDisk": 100, "episodeFileCount": 10},
    }
    actions_performed = 0
    max_actions_per_run = 1

    media_cleaner = MediaCleaner(standard_config)
    media_cleaner.config.settings = {}

    # Act
    result = media_cleaner.process_show(
        library,
        sonarr_instance,
        sonarr_show,
        actions_performed,
        max_actions_per_run,
    )

    # Assert
    mock_delete_show_if_allowed.assert_not_called()
    assert result == 100


def test_check_exclusions(mocker, standard_config):
    # Arrange
    library = {"name": "Test Library", "exclude": {}}
    media_data = MagicMock()
    plex_media_item = MagicMock()

    # Mock plex server constructor
    mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())

    mock_check_excluded_titles = mocker.patch("app.media_cleaner.check_excluded_titles")
    mock_check_excluded_genres = mocker.patch("app.media_cleaner.check_excluded_genres")
    mock_check_excluded_collections = mocker.patch(
        "app.media_cleaner.check_excluded_collections"
    )
    mock_check_excluded_labels = mocker.patch("app.media_cleaner.check_excluded_labels")
    mock_check_excluded_release_years = mocker.patch(
        "app.media_cleaner.check_excluded_release_years"
    )
    mock_check_excluded_studios = mocker.patch(
        "app.media_cleaner.check_excluded_studios"
    )
    mock_check_excluded_producers = mocker.patch(
        "app.media_cleaner.check_excluded_producers"
    )
    mock_check_excluded_directors = mocker.patch(
        "app.media_cleaner.check_excluded_directors"
    )
    mock_check_excluded_writers = mocker.patch(
        "app.media_cleaner.check_excluded_writers"
    )
    mock_check_excluded_actors = mocker.patch("app.media_cleaner.check_excluded_actors")

    # Act
    media_cleaner = MediaCleaner(standard_config)
    media_cleaner.check_exclusions(library, media_data, plex_media_item)

    # Assert
    mock_check_excluded_titles.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )
    mock_check_excluded_genres.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )
    mock_check_excluded_collections.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )
    mock_check_excluded_labels.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )
    mock_check_excluded_release_years.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )
    mock_check_excluded_studios.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )
    mock_check_excluded_producers.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )
    mock_check_excluded_directors.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )
    mock_check_excluded_writers.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )
    mock_check_excluded_actors.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude")
    )


def test_check_excluded_titles(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.title = "Test Title"
    exclude = {"titles": ["Test Title"]}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_titles(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} has excluded title {exclude['titles'][0]}, skipping"
    )
    assert result is False


def test_check_excluded_genres(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.genres = [MagicMock(tag="Test Genre")]
    exclude = {"genres": ["Test Genre"]}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_genres(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} has excluded genre {exclude['genres'][0]}, skipping"
    )
    assert result is False


def test_check_excluded_collections(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.collections = [MagicMock(tag="Test collection")]
    exclude = {"collections": ["Test collection"]}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_collections(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} has excluded collection {exclude['collections'][0]}, skipping"
    )
    assert result is False


def test_check_excluded_labels(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.labels = [MagicMock(tag="Test label")]
    exclude = {"plex_labels": ["Test label"]}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_labels(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} has excluded label {exclude['plex_labels'][0]}, skipping"
    )
    assert result is False


def test_check_excluded_release_years(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.year = datetime.now().year
    exclude = {"release_years": 1}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_release_years(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} ({plex_media_item.year}) was released within the threshold years ({datetime.now().year} - {exclude.get('release_years', 0)} = {datetime.now().year - exclude.get('release_years', 0)}), skipping"
    )
    assert result is False


def test_check_excluded_studios(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.studio = "Test Studio"
    exclude = {"studios": ["test studio"]}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_studios(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} has excluded studio {plex_media_item.studio}, skipping"
    )
    assert result is False


def test_check_excluded_producers(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.producers = [MagicMock(tag="Test Producer")]
    exclude = {"producers": ["Test Producer"]}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_producers(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} [{plex_media_item}] has excluded producer {exclude['producers'][0]}, skipping"
    )
    assert result is False


def test_check_excluded_directors(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.directors = [MagicMock(tag="Test director")]
    exclude = {"directors": ["Test director"]}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_directors(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} [{plex_media_item}] has excluded director {exclude['directors'][0]}, skipping"
    )
    assert result is False


def test_check_excluded_writers(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.writers = [MagicMock(tag="Test writer")]
    exclude = {"writers": ["Test writer"]}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_writers(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} [{plex_media_item}] has excluded writer {exclude['writers'][0]}, skipping"
    )
    assert result is False


def test_check_excluded_actors(mocker):
    # Arrange
    media_data = {"title": "Test Title"}
    plex_media_item = MagicMock()
    plex_media_item.roles = [MagicMock(tag="Test actor")]
    exclude = {"actors": ["Test actor"]}

    mock_logger = mocker.patch("app.media_cleaner.logger")

    # Act
    result = app.media_cleaner.check_excluded_actors(
        media_data, plex_media_item, exclude
    )

    # Assert
    mock_logger.debug.assert_called_once_with(
        f"{media_data['title']} [{plex_media_item}] has excluded actor {exclude['actors'][0]}, skipping"
    )
    assert result is False


@pytest.mark.parametrize(
    "media_type, library, expected",
    [
        (
            "movies",
            {"exclude": {"trakt": {"titles": ["test_title"]}}},
            {"titles": ["test_title"]},
        ),
        (
            "shows",
            {"exclude": {"trakt": {"titles": ["test_title"]}}},
            {"titles": ["test_title"]},
        ),
        (
            "movies",
            {},
            {},
        ),
        (
            "shows",
            {},
            {},
        ),
    ],
)
@patch("app.media_cleaner.Trakt")
def test_get_trakt_items_with_exclusions(
    mock_trakt,
    standard_config,
    media_type,
    library,
    expected,
):
    # Arrange
    mock_trakt_instance = mock_trakt.return_value
    mock_trakt_instance.get_all_items_for_url.return_value = []

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    media_cleaner_instance.get_trakt_items(media_type, library)

    # Assert
    mock_trakt_instance.get_all_items_for_url.assert_called_once_with(
        media_type, expected
    )


@patch("app.media_cleaner.MediaCleaner.get_trakt_items")
@patch("app.media_cleaner.MediaCleaner.get_plex_library")
@patch("app.media_cleaner.MediaCleaner.get_movie_activity")
@patch("app.media_cleaner.MediaCleaner.process_movies", return_value=(10, [{"title": "Movie"}], []))
@patch("app.media_cleaner._get_config_value", return_value=1)
@patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=True)
def test_process_library_movies(
    mock_library_meets_disk_space_threshold,
    mock_get_config_value,
    mock_process_movies,
    mock_get_movie_activity,
    mock_get_plex_library,
    mock_get_trakt_items,
    standard_config,
):
    # Arrange
    library = {"name": "Test Library"}
    radarr_instance = MagicMock()

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.process_library_movies(
        library, radarr_instance
    )

    # Assert
    mock_library_meets_disk_space_threshold.assert_called_once_with(
        library, radarr_instance
    )
    mock_get_config_value.assert_called_once_with(
        library, "max_actions_per_run", app.media_cleaner.DEFAULT_MAX_ACTIONS_PER_RUN
    )
    mock_get_trakt_items.assert_called_once_with("movie", library)
    mock_get_plex_library.assert_called_once_with(library)
    mock_get_movie_activity.assert_called_once_with(
        library, mock_get_plex_library.return_value
    )
    mock_process_movies.assert_called_once()
    assert result == (10, [{"title": "Movie"}], [])


@patch("app.media_cleaner.MediaCleaner.get_trakt_items")
@patch("app.media_cleaner.MediaCleaner.get_plex_library")
@patch("app.media_cleaner.MediaCleaner.get_movie_activity")
@patch("app.media_cleaner.MediaCleaner.process_movies", return_value=(10, [{"title": "Movie"}], []))
@patch("app.media_cleaner._get_config_value", return_value=1)
@patch("app.media_cleaner.library_meets_disk_space_threshold", return_value=False)
def test_process_library_movies_no_space(
    mock_library_meets_disk_space_threshold,
    mock_get_config_value,
    mock_process_movies,
    mock_get_movie_activity,
    mock_get_plex_library,
    mock_get_trakt_items,
    standard_config,
):
    # Arrange
    library = {"name": "Test Library"}
    radarr_instance = MagicMock()
    all_movie_data = MagicMock()

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.process_library_movies(
        library, radarr_instance
    )

    # Assert
    mock_library_meets_disk_space_threshold.assert_called_once_with(
        library, radarr_instance
    )
    mock_get_config_value.assert_not_called()
    mock_get_trakt_items.assert_not_called()
    mock_get_plex_library.assert_not_called()
    mock_get_movie_activity.assert_not_called()
    mock_process_movies.assert_not_called()
    assert result == (0, [], [])


@patch("app.media_cleaner.MediaCleaner.process_library_rules")
@patch("app.media_cleaner.MediaCleaner.process_movie")
@patch("time.sleep")
def test_process_movies(
    mock_sleep,
    mock_process_movie,
    mock_process_library_rules,
    standard_config,
):
    # Arrange
    library = {"name": "Test Library"}
    radarr_instance = MagicMock()
    movies_library = MagicMock()
    movie_activity = MagicMock()
    trakt_movies = MagicMock()
    max_actions_per_run = 2

    mock_process_library_rules.return_value = [
        {"title": "Movie1", "sizeOnDisk": 100},
        {"title": "Movie2", "sizeOnDisk": 100},
        {"title": "Movie3", "sizeOnDisk": 100},
    ]
    mock_process_movie.return_value = 100

    media_cleaner_instance = MediaCleaner(standard_config)
    media_cleaner_instance.config.settings = {"action_delay": 1}

    # Act
    result = media_cleaner_instance.process_movies(
        library,
        radarr_instance,
        movies_library,
        movie_activity,
        trakt_movies,
        max_actions_per_run,
    )

    # Assert
    mock_process_library_rules.assert_called_once_with(
        library, movies_library, radarr_instance.get_movies(), movie_activity, trakt_movies,
        radarr_instance=radarr_instance, mdblist_items={}, imdb_items={},
        plex_watchlist_items={},
    )
    assert mock_process_movie.call_count == max_actions_per_run
    assert mock_sleep.call_count == max_actions_per_run
    # Returns 3-tuple (saved_space, deleted_items, preview_candidates) - preview is empty when preview_next=0 (default)
    saved_space, deleted_items, preview_candidates = result
    assert saved_space == 200
    assert len(deleted_items) == 2
    assert len(preview_candidates) == 0


@patch("app.media_cleaner.MediaCleaner.delete_movie_if_allowed")
def test_process_movie_not_dry_run(mock_delete_movie_if_allowed, standard_config):
    # Arrange
    library = {"name": "Test Library"}
    radarr_instance = MagicMock()
    radarr_movie = {"title": "Test Movie", "sizeOnDisk": 100}
    actions_performed = 0
    max_actions_per_run = 1

    media_cleaner_instance = MediaCleaner(standard_config)
    media_cleaner_instance.config.settings = {"dry_run": False}

    # Act
    result = media_cleaner_instance.process_movie(
        library,
        radarr_instance,
        radarr_movie,
        actions_performed,
        max_actions_per_run,
    )

    # Assert
    mock_delete_movie_if_allowed.assert_called_once_with(
        library,
        radarr_instance,
        radarr_movie,
    )
    assert result == radarr_movie["sizeOnDisk"]


@patch("app.media_cleaner.MediaCleaner.delete_movie_if_allowed")
def test_process_movie_dry_run(mock_delete_movie_if_allowed, standard_config):
    # Arrange
    library = {"name": "Test Library"}
    radarr_instance = MagicMock()
    radarr_movie = {"title": "Test Movie", "sizeOnDisk": 100}
    actions_performed = 0
    max_actions_per_run = 1

    media_cleaner_instance = MediaCleaner(standard_config)
    media_cleaner_instance.config.settings = {"dry_run": True}

    # Act
    result = media_cleaner_instance.process_movie(
        library,
        radarr_instance,
        radarr_movie,
        actions_performed,
        max_actions_per_run,
    )

    # Assert
    mock_delete_movie_if_allowed.assert_not_called()
    assert result == radarr_movie["sizeOnDisk"]


@patch("app.media_cleaner.MediaCleaner.delete_movie_if_allowed")
def test_process_movie_missing_dry_run_defaults_to_dry_run(
    mock_delete_movie_if_allowed, standard_config
):
    # Arrange
    library = {"name": "Test Library"}
    radarr_instance = MagicMock()
    radarr_movie = {"title": "Test Movie", "sizeOnDisk": 100}
    actions_performed = 0
    max_actions_per_run = 1

    media_cleaner_instance = MediaCleaner(standard_config)
    media_cleaner_instance.config.settings = {}

    # Act
    result = media_cleaner_instance.process_movie(
        library,
        radarr_instance,
        radarr_movie,
        actions_performed,
        max_actions_per_run,
    )

    # Assert
    mock_delete_movie_if_allowed.assert_not_called()
    assert result == radarr_movie["sizeOnDisk"]


def test_delete_series_server_error(standard_config):
    # Arrange
    mock_sonarr = MagicMock()
    sonarr_show = {"id": 1, "title": "Test Show"}
    episodes = [
        {"id": 1, "episodeFileId": 1},
        {"id": 2, "episodeFileId": 2},
    ]

    mock_sonarr.get_episode.return_value = episodes
    mock_sonarr.del_episode_file.side_effect = [
        None,
        PyarrServerError("Server Error", {}),
    ]

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.delete_series(mock_sonarr, sonarr_show)

    # Assert
    mock_sonarr.get_episode.assert_called_once_with(sonarr_show["id"], series=True)
    mock_sonarr.upd_episode_monitor.assert_called_once_with(
        [episode["id"] for episode in episodes], False
    )
    assert mock_sonarr.del_episode_file.call_count == 2
    mock_sonarr.del_series.assert_not_called()
    assert result is False


def test_delete_series_resource_not_found(standard_config):
    # Arrange
    mock_sonarr = MagicMock()
    sonarr_show = {"id": 1, "title": "Test Show"}
    episodes = [
        {"id": 1, "episodeFileId": 1},
        {"id": 2, "episodeFileId": 2},
    ]

    mock_sonarr.get_episode.return_value = episodes
    mock_sonarr.del_episode_file.side_effect = [
        None,
        PyarrResourceNotFound("Server Error"),
    ]

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.delete_series(mock_sonarr, sonarr_show)

    # Assert
    mock_sonarr.get_episode.assert_called_once_with(sonarr_show["id"], series=True)
    mock_sonarr.upd_episode_monitor.assert_called_once_with(
        [episode["id"] for episode in episodes], False
    )
    assert mock_sonarr.del_episode_file.call_count == 2
    mock_sonarr.del_series.assert_called_once_with(sonarr_show["id"], delete_files=True, add_exclusion=False)
    assert result is True


def test_delete_series_no_errors(standard_config):
    # Arrange
    mock_sonarr = MagicMock()
    sonarr_show = {"id": 1, "title": "Test Show"}
    episodes = [
        {"id": 1, "episodeFileId": 1},
        {"id": 2, "episodeFileId": 2},
    ]

    mock_sonarr.get_episode.return_value = episodes

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.delete_series(mock_sonarr, sonarr_show)

    # Assert
    mock_sonarr.get_episode.assert_called_once_with(sonarr_show["id"], series=True)
    mock_sonarr.upd_episode_monitor.assert_called_once_with(
        [episode["id"] for episode in episodes], False
    )
    assert mock_sonarr.del_episode_file.call_count == 2
    mock_sonarr.del_series.assert_called_once_with(sonarr_show["id"], delete_files=True, add_exclusion=False)
    assert result is True


def test_delete_show_if_allowed_skips_seerr_update_when_deletion_skipped(standard_config):
    # Arrange
    library = {"name": "Test Library"}
    mock_sonarr = MagicMock()
    sonarr_show = {"id": 1, "title": "Test Show"}

    media_cleaner_instance = MediaCleaner(standard_config)

    with patch.object(
        MediaCleaner, "delete_series", return_value=False
    ) as mock_delete_series, patch.object(
        MediaCleaner, "_update_seerr_status"
    ) as mock_update_seerr:
        # Act
        result = media_cleaner_instance.delete_show_if_allowed(library, mock_sonarr, sonarr_show)

    # Assert
    mock_delete_series.assert_called_once_with(
        mock_sonarr, sonarr_show, keep_entry=False, add_exclusion=False
    )
    mock_update_seerr.assert_not_called()
    assert result is False


def test_delete_movie_if_allowed(standard_config):
    # Arrange
    library = {"name": "Test Library"}
    radarr_instance = MagicMock()
    radarr_movie = {"id": 1, "title": "Test Movie"}

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    media_cleaner_instance.delete_movie_if_allowed(
        library,
        radarr_instance,
        radarr_movie,
    )

    # Assert
    radarr_instance.del_movie.assert_called_once_with(
        radarr_movie["id"], delete_files=True, add_exclusion=False
    )


def test_get_library_config_found(standard_config):
    # Arrange
    config = MagicMock()
    config.config = {"libraries": [{"name": "Test Show", "config": "Test Config"}]}
    show = "Test Show"

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.get_library_config(config, show)

    # Assert
    assert result == {"name": "Test Show", "config": "Test Config"}


def test_get_library_config_not_found(standard_config):
    # Arrange
    config = MagicMock()
    config.config = {"libraries": [{"name": "Test Show", "config": "Test Config"}]}
    show = "Nonexistent Show"

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.get_library_config(config, show)

    # Assert
    assert result is None


@patch("app.media_cleaner.MediaCleaner.find_by_guid")
def test_get_plex_item_guid(mock_find_by_guid, standard_config):
    # Arrange
    plex_library = MagicMock()
    guid = "test-guid"

    mock_find_by_guid.return_value = "plex_media_item"

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.get_plex_item(plex_library, guid=guid)

    # Assert
    mock_find_by_guid.assert_called_once_with(plex_library, guid)
    assert result == "plex_media_item"


@patch("app.media_cleaner.MediaCleaner.find_by_title_and_year")
def test_get_plex_item_title_and_year(mock_find_by_title_and_year, standard_config):
    # Arrange
    plex_library = MagicMock()
    title = "Test Title"
    year = 2022

    mock_find_by_title_and_year.return_value = "plex_media_item"

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.get_plex_item(plex_library, title=title, year=year)

    # Assert
    mock_find_by_title_and_year.assert_called_once_with(plex_library, title, year, [])
    assert result == "plex_media_item"


@patch("app.media_cleaner.MediaCleaner.find_by_tvdb_id")
def test_get_plex_item_tvdb_id(mock_find_by_tvdb_id, standard_config):
    # Arrange
    plex_library = MagicMock()
    tvdb_id = "test-tvdb-id"

    mock_find_by_tvdb_id.return_value = "plex_media_item"

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.get_plex_item(plex_library, tvdb_id=tvdb_id)

    # Assert
    mock_find_by_tvdb_id.assert_called_once_with(plex_library, tvdb_id)
    assert result == "plex_media_item"


@patch("app.media_cleaner.MediaCleaner.find_by_imdb_id")
def test_get_plex_item_imdb_id(mock_find_by_imdb_id, standard_config):
    # Arrange
    plex_library = MagicMock()
    imdb_id = "test-imdb-id"

    mock_find_by_imdb_id.return_value = "plex_media_item"

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.get_plex_item(plex_library, imdb_id=imdb_id)

    # Assert
    mock_find_by_imdb_id.assert_called_once_with(plex_library, imdb_id)
    assert result == "plex_media_item"


def test_get_plex_item_not_found(standard_config):
    # Arrange
    plex_library = MagicMock()

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.get_plex_item(plex_library)

    # Assert
    assert result is None


def test_find_by_guid_found(standard_config):
    # Arrange
    plex_library = [
        (["test-guid-1", "test-guid-2"], "plex_media_item_1"),
        (["test-guid-3", "test-guid-4"], "plex_media_item_2"),
    ]
    guid = "test-guid-1"

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.find_by_guid(plex_library, guid)

    # Assert
    assert result == "plex_media_item_1"


def test_find_by_guid_not_found(standard_config):
    # Arrange
    plex_library = [
        (["test-guid-1", "test-guid-2"], "plex_media_item_1"),
        (["test-guid-3", "test-guid-4"], "plex_media_item_2"),
    ]
    guid = "nonexistent-guid"

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.find_by_guid(plex_library, guid)

    # Assert
    assert result is None


@pytest.mark.parametrize(
    "plex_year, year, expected",
    [
        (None, 2022, True),  # No Plex year
        (2022, None, True),  # No input year
        (2022, 2022, True),  # Exact match
        (2023, 2022, True),  # Plex year is one more than input year
        (2021, 2022, True),  # Plex year is one less than input year
        (2025, 2022, False),  # Plex year is more than two more than input year
        (2020, 2023, False),  # Plex year is more than two less than input year
    ],
)
def test_match_year(standard_config, plex_year, year, expected):
    # Arrange
    plex_media_item = MagicMock()
    plex_media_item.year = plex_year

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.match_year(plex_media_item, year)

    # Assert
    assert result == expected


@pytest.mark.parametrize(
    "plex_title, title, year, expected",
    [
        ("Test Title", "Test Title", 2022, True),  # Exact match
        ("test title (2022)", "Test Title", 2022, True),  # Match with year
        ("Different Title", "Test Title", 2022, False),  # No match
    ],
)
def test_match_title_and_year(standard_config, plex_title, title, year, expected):
    # Arrange
    plex_media_item = MagicMock()
    plex_media_item.title = plex_title

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.match_title_and_year(plex_media_item, title, year)

    # Assert
    assert result == expected


@pytest.mark.parametrize(
    "plex_titles, title, year, alternate_titles, expected",
    [
        (
            ["Different Title"],
            "Test Title",
            2022,
            ["Alternate Title 1", "Alternate Title 2"],
            None,
        ),  # No match
        (
            ["Test Title"],
            "Test Title",
            2022,
            ["Alternate Title 1", "Alternate Title 2"],
            "plex_media_item",
        ),  # Exact match
        (
            ["Alternate Title 1"],
            "Test Title",
            2022,
            ["Alternate Title 1", "Alternate Title 2"],
            "plex_media_item",
        ),  # Match with alternate title
    ],
)
@patch.object(
    MediaCleaner,
    "match_title_and_year",
    side_effect=lambda x, y, z: x.title == y,
)
@patch.object(MediaCleaner, "match_year", return_value=True)
def test_find_by_title_and_year(
    mock_match_title_and_year,
    mock_match_year,
    standard_config,
    plex_titles,
    title,
    year,
    alternate_titles,
    expected,
):
    # Arrange
    plex_library = [(None, MagicMock(title=plex_title)) for plex_title in plex_titles]

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.find_by_title_and_year(
        plex_library, title, year, alternate_titles
    )

    # Assert
    if expected is None:
        assert result is None
    else:
        assert result.title in [title] + alternate_titles


@pytest.mark.parametrize(
    "plex_guids, tvdb_id, expected",
    [
        ([], 1234, None),  # No guids
        (["tvdb://1234"], 1234, "plex_media_item"),  # Exact match
        (["tvdb://5678"], 1234, None),  # No match
    ],
)
def test_find_by_tvdb_id(standard_config, plex_guids, tvdb_id, expected):
    # Arrange
    plex_library = [
        (None, MagicMock(guids=[MagicMock(id=guid) for guid in plex_guids]))
    ]

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.find_by_tvdb_id(plex_library, tvdb_id)

    # Assert
    if expected is None:
        assert result is None
    else:
        assert result.guids[0].id == f"tvdb://{tvdb_id}"


@pytest.mark.parametrize(
    "plex_guids, imdb_id, expected",
    [
        ([], 1234, None),  # No guids
        (["imdb://1234"], 1234, "plex_media_item"),  # Exact match
        (["imdb://5678"], 1234, None),  # No match
    ],
)
def test_find_by_imdb_id(standard_config, plex_guids, imdb_id, expected):
    # Arrange
    plex_library = [
        (None, MagicMock(guids=[MagicMock(id=guid) for guid in plex_guids]))
    ]

    media_cleaner_instance = MediaCleaner(standard_config)

    # Act
    result = media_cleaner_instance.find_by_imdb_id(plex_library, imdb_id)

    # Assert
    if expected is None:
        assert result is None
    else:
        assert result.guids[0].id == f"imdb://{imdb_id}"


@pytest.mark.parametrize(
    "watched_status, collections, trakt_movies, added_date, exclusions, expected",
    [
        # All checks pass
        (True, True, True, True, True, True),
        # Each individual check fails
        (False, True, True, True, True, False),  # check_watched_status fails
        (True, False, True, True, True, False),  # check_collections fails
        (True, True, False, True, True, False),  # check_trakt_movies fails
        (True, True, True, False, True, False),  # check_added_date fails
        (True, True, True, True, False, False),  # check_exclusions fails
        # Multiple checks fail
        (
            False,
            False,
            True,
            True,
            True,
            False,
        ),  # check_watched_status and check_collections fail
        (
            False,
            True,
            False,
            True,
            True,
            False,
        ),  # check_watched_status and check_trakt_movies fail
        # All checks fail
        (False, False, False, False, False, False),
    ],
)
def test_is_movie_actionable(
    standard_config,
    watched_status,
    collections,
    trakt_movies,
    added_date,
    exclusions,
    expected,
):
    # Arrange
    media_cleaner_instance = MediaCleaner(standard_config)
    media_cleaner_instance.check_watched_status = MagicMock(return_value=watched_status)
    media_cleaner_instance.check_collections = MagicMock(return_value=collections)
    media_cleaner_instance.check_trakt_movies = MagicMock(return_value=trakt_movies)
    media_cleaner_instance.check_mdblist_items = MagicMock(return_value=True)
    media_cleaner_instance.check_imdb_items = MagicMock(return_value=True)
    media_cleaner_instance.check_added_date = MagicMock(return_value=added_date)
    media_cleaner_instance.check_exclusions = MagicMock(return_value=exclusions)

    # Act
    result = media_cleaner_instance.is_movie_actionable(
        "library",
        "activity_data",
        "media_data",
        "trakt_movies",
        "plex_media_item",
        "last_watched_threshold",
        "added_at_threshold",
        "apply_last_watch_threshold_to_collections",
    )

    # Assert
    assert result == expected


@pytest.mark.parametrize(
    "watched_data, last_watched_threshold, watch_status, expected",
    [
        # No watched_data and watch_status is "watched"
        (None, 10, "watched", False),
        # watched_data exists and last_watched is less than last_watched_threshold
        ({"last_watched": datetime.now() - timedelta(days=5)}, 10, "unwatched", False),
        # watched_data exists and last_watched is greater than last_watched_threshold
        ({"last_watched": datetime.now() - timedelta(days=15)}, 10, "unwatched", False),
        # No watched_data and watch_status is "unwatched"
        (None, 10, "unwatched", True),
        # watched_data exists, last_watched is less than last_watched_threshold, and watch_status is "watched"
        ({"last_watched": datetime.now() - timedelta(days=5)}, 10, "watched", False),
        # watched_data exists, last_watched is greater than last_watched_threshold, and watch_status is "watched"
        ({"last_watched": datetime.now() - timedelta(days=15)}, 10, "watched", True),
    ],
)
def test_check_watched_status(
    mocker,
    standard_config,
    watched_data,
    last_watched_threshold,
    watch_status,
    expected,
):
    # Arrange
    media_cleaner_instance = MediaCleaner(standard_config)
    mocker.patch("app.media_cleaner.find_watched_data", return_value=watched_data)
    library = {"watch_status": watch_status}
    activity_data = {}
    media_data = {"title": "Test Movie"}
    plex_media_item = MagicMock()

    # Act
    result = media_cleaner_instance.check_watched_status(
        library,
        activity_data,
        media_data,
        plex_media_item,
        last_watched_threshold,
    )

    # Assert
    assert result == expected


class TestCheckWatchedStatusTVShowIntegration:
    """Integration-style tests for check_watched_status with real find_watched_data.

    These tests do NOT mock find_watched_data, so they exercise the full pipeline:
    Tautulli activity data -> find_watched_data -> check_watched_status.

    The key scenario: Tautulli's get_history returns episode-level GUIDs
    (plex://episode/...) for TV shows, but Plex library items have show-level
    GUIDs (plex://show/...). Without the rating key fallback, find_watched_data
    can't match them, and recently-watched shows would be incorrectly treated
    as unwatched.
    """

    def test_recently_watched_tv_show_is_protected(self, standard_config):
        """A long-running TV show watched recently should be protected.

        This is the exact scenario from issue #247: The Simpsons (premiere 1989)
        has a recent episode (2026). Tautulli returns the episode GUID and the
        episode's year, not the show's premiere year. Without rating key lookup:
        - GUID won't match: plex://episode/... != plex://show/...
        - title+year won't match: abs(1989 - 2026) > 1
        So find_watched_data returns None and the show gets deleted.
        """
        media_cleaner_instance = MediaCleaner(standard_config)

        # Activity data as Tautulli actually returns it: episode GUID + rating key
        # The year comes from the episode, not the show premiere
        activity_data = {
            "plex://episode/5d776830880197001ec94f8b": {
                "title": "The Simpsons",
                "year": 2026,  # Episode air year, NOT show premiere year
                "last_watched": datetime.now() - timedelta(days=15),
            },
            "456": {  # grandparent_rating_key from Tautulli
                "title": "The Simpsons",
                "year": 2026,
                "last_watched": datetime.now() - timedelta(days=15),
            },
        }

        # Plex show item has show-level GUID and show premiere year
        plex_media_item = Mock()
        plex_media_item.guid = "plex://show/5d9c086c46115600200aa2fe"
        plex_media_item.ratingKey = 456
        plex_media_item.title = "The Simpsons"
        plex_media_item.year = 1989  # Show premiere year

        library = {}
        media_data = {"title": "The Simpsons"}

        result = media_cleaner_instance.check_watched_status(
            library, activity_data, media_data, plex_media_item,
            last_watched_threshold=180,
        )
        # Should be False (protected) - watched 15 days ago, threshold is 180
        assert result is False

    def test_old_watched_tv_show_is_actionable(self, standard_config):
        """A TV show watched long ago should be actionable past the threshold."""
        media_cleaner_instance = MediaCleaner(standard_config)

        activity_data = {
            "plex://episode/ep001": {
                "title": "Lost",
                "year": 2010,
                "last_watched": datetime.now() - timedelta(days=200),
            },
            "789": {
                "title": "Lost",
                "year": 2010,
                "last_watched": datetime.now() - timedelta(days=200),
            },
        }

        plex_media_item = Mock()
        plex_media_item.guid = "plex://show/xyz"
        plex_media_item.ratingKey = 789
        plex_media_item.title = "Lost"
        plex_media_item.year = 2004  # Show premiere year differs from episode year

        library = {}
        media_data = {"title": "Lost"}

        result = media_cleaner_instance.check_watched_status(
            library, activity_data, media_data, plex_media_item,
            last_watched_threshold=180,
        )
        # Should be True (actionable) - watched 200 days ago, threshold is 180
        assert result is True

    def test_unwatched_tv_show_not_in_activity_is_actionable(self, standard_config):
        """A TV show with no watch history should be actionable (deletable)."""
        media_cleaner_instance = MediaCleaner(standard_config)

        activity_data = {}

        plex_media_item = Mock()
        plex_media_item.guid = "plex://show/neverWatched"
        plex_media_item.ratingKey = 999
        plex_media_item.title = "Unwatched Show"
        plex_media_item.year = 2020

        library = {}
        media_data = {"title": "Unwatched Show"}

        result = media_cleaner_instance.check_watched_status(
            library, activity_data, media_data, plex_media_item,
            last_watched_threshold=180,
        )
        assert result is True

    def test_unwatched_only_library_skips_watched_tv_show(self, standard_config):
        """With watch_status=unwatched, a watched TV show should be skipped."""
        media_cleaner_instance = MediaCleaner(standard_config)

        activity_data = {
            "plex://episode/ep001": {
                "title": "The Office",
                "year": 2013,  # Final season year
                "last_watched": datetime.now() - timedelta(days=3),
            },
            "111": {
                "title": "The Office",
                "year": 2013,
                "last_watched": datetime.now() - timedelta(days=3),
            },
        }

        plex_media_item = Mock()
        plex_media_item.guid = "plex://show/office123"
        plex_media_item.ratingKey = 111
        plex_media_item.title = "The Office"
        plex_media_item.year = 2005  # Show premiere year

        library = {"watch_status": "unwatched"}
        media_data = {"title": "The Office"}

        result = media_cleaner_instance.check_watched_status(
            library, activity_data, media_data, plex_media_item,
            last_watched_threshold=None,
        )
        # Should be False - this is a "delete unwatched only" library, and the show was watched
        assert result is False


@pytest.mark.parametrize(
    "apply_last_watch_threshold, collection_tags, expected",
    [
        (True, ["collection1", "collection3"], False),
        (True, ["collection3", "collection4"], True),
        (False, ["collection1", "collection3"], True),
    ],
)
def test_check_collections(
    apply_last_watch_threshold, collection_tags, expected, standard_config
):
    media_data = {"title": "test_title"}
    plex_media_item = Mock()
    plex_media_item.collections = [Mock(tag=tag) for tag in collection_tags]

    media_cleaner = MediaCleaner(standard_config)
    media_cleaner.watched_collections = {"collection1", "collection2"}

    result = media_cleaner.check_collections(
        apply_last_watch_threshold, media_data, plex_media_item
    )

    assert result == expected


@pytest.mark.parametrize(
    "media_data, trakt_movies, expected",
    [
        # Movie found in trakt list by tmdbId → excluded
        ({"title": "movie1", "tmdbId": 123}, {123: {"list": "https://trakt.tv/users/user/lists/list"}}, False),
        # Show found in trakt list by tvdbId → excluded
        ({"title": "show1", "tvdbId": 456}, {456: {"list": "https://trakt.tv/users/user/lists/list"}}, False),
        # Show with both ids matches the trakt list keyed by tvdbId → excluded
        ({"title": "show2", "tmdbId": 789, "tvdbId": 456}, {456: {"list": "url"}}, False),
        # Item not found in trakt list → actionable
        ({"title": "movie2", "tmdbId": 789}, {123: {"list": "url"}}, True),
        # Empty trakt dict → actionable
        ({"title": "movie3", "tmdbId": 999}, {}, True),
    ],
)
def test_check_trakt_movies(media_data, trakt_movies, expected, media_cleaner):
    result = media_cleaner.check_trakt_movies(media_data, trakt_movies)
    assert result == expected


@pytest.mark.parametrize(
    "media_data, mdblist_items, expected",
    [
        # Movie found in mdblist by tmdbId → excluded
        ({"title": "movie1", "tmdbId": 123}, {123: {"mdblist": {}, "list": "https://mdblist.com/lists/user/list"}}, False),
        # Show found in mdblist by tvdbId → excluded
        ({"title": "show1", "tvdbId": 456}, {456: {"mdblist": {}, "list": "https://mdblist.com/lists/user/list"}}, False),
        # Item not found in mdblist → actionable
        ({"title": "movie2", "tmdbId": 789}, {123: {"mdblist": {}, "list": "url"}}, True),
        # Empty mdblist dict → actionable
        ({"title": "movie3", "tmdbId": 999}, {}, True),
        # None mdblist → actionable
        ({"title": "movie4", "tmdbId": 111}, None, True),
    ],
)
def test_check_mdblist_items(media_data, mdblist_items, expected, media_cleaner):
    result = media_cleaner.check_mdblist_items(media_data, mdblist_items)
    assert result == expected


@pytest.mark.parametrize(
    "media_data, imdb_items, expected",
    [
        (
            {"title": "movie1", "imdbId": "tt0137523"},
            {"tt0137523": {"imdb": {"id": "tt0137523"}, "list": "ls1"}},
            False,
        ),
        (
            {"title": "movie2", "imdbId": "0137523"},
            {"tt0137523": {"imdb": {"id": "tt0137523"}, "list": "ls1"}},
            False,
        ),
        (
            {"title": "movie3", "imdbId": "tt9999999"},
            {"tt0137523": {"imdb": {"id": "tt0137523"}, "list": "ls1"}},
            True,
        ),
        ({"title": "movie4", "imdbId": "tt0137523"}, {}, True),
        ({"title": "movie5"}, {"tt0137523": {"imdb": {}, "list": "ls1"}}, True),
        ({"title": "movie6", "imdbId": "tt0137523"}, None, True),
        (
            {"title": "movie7", "imdbId": "TT0137523"},
            {"tt0137523": {"imdb": {"id": "tt0137523"}, "list": "ls1"}},
            False,
        ),
    ],
)
def test_check_imdb_items(media_data, imdb_items, expected, media_cleaner):
    result = media_cleaner.check_imdb_items(media_data, imdb_items)
    assert result == expected


@pytest.mark.parametrize(
    "added_at_threshold, days_ago, expected",
    [
        # Test case where the media item was added less than the added_at_threshold days ago
        (10, 5, False),
        # Test case where the media item was added more than the added_at_threshold days ago
        (10, 15, True),
        # Test case where added_at_threshold is None, so the result should always be True
        (None, 5, True),
    ],
)
def test_check_added_date(added_at_threshold, days_ago, expected, media_cleaner):
    media_data = {"title": "test_title"}
    plex_media_item = Mock()
    plex_media_item.addedAt = datetime.now() - timedelta(days=days_ago)

    result = media_cleaner.check_added_date(
        media_data, plex_media_item, added_at_threshold
    )

    assert result == expected


def test_process_library_rules(standard_config):
    # Arrange
    media_cleaner_instance = MediaCleaner(standard_config)
    library_config = {
        "last_watched_threshold": 10,
        "added_at_threshold": 10,
        "apply_last_watch_threshold_to_collections": True,
        "sort": {},
    }
    plex_library = MagicMock()
    all_data = [
        {
            "title": "Test Movie",
            "year": 2020,
            "alternateTitles": [],
            "statistics": {"episodeFileCount": 0},
        }
    ]
    activity_data = {}
    trakt_movies = {}
    media_cleaner_instance.get_plex_item = MagicMock(return_value=MagicMock())
    media_cleaner_instance.is_movie_actionable = MagicMock(return_value=True)

    # Act
    result = list(
        media_cleaner_instance.process_library_rules(
            library_config,
            plex_library,
            all_data,
            activity_data,
            trakt_movies,
        )
    )

    # Assert
    assert result == all_data


# JustWatch exclusion tests
class TestCheckExcludedJustWatch:
    def test_no_justwatch_config_returns_true(self, mocker):
        """When no JustWatch config is provided, should not exclude."""
        from app.media_cleaner import check_excluded_justwatch

        media_data = {"title": "Test Movie", "tmdbId": 123}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Movie"
        plex_media_item.year = 2022
        exclude = {}  # No JustWatch config

        result = check_excluded_justwatch(media_data, plex_media_item, exclude, None)

        assert result is True

    def test_no_justwatch_instance_returns_true(self, mocker):
        """When no JustWatch instance is provided, should not exclude."""
        from app.media_cleaner import check_excluded_justwatch

        media_data = {"title": "Test Movie", "tmdbId": 123}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Movie"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"country": "US", "available_on": ["netflix"]}}

        result = check_excluded_justwatch(media_data, plex_media_item, exclude, None)

        assert result is True

    def test_available_on_excludes_when_available(self, mocker):
        """When available_on is set and media IS available, should exclude."""
        from app.media_cleaner import check_excluded_justwatch

        media_data = {"title": "Test Movie", "tmdbId": 123, "year": 2022}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Movie"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"available_on": ["netflix"]}}

        mock_justwatch = MagicMock()
        mock_justwatch.available_on.return_value = True

        result = check_excluded_justwatch(
            media_data, plex_media_item, exclude, mock_justwatch
        )

        mock_justwatch.available_on.assert_called_once_with(
            "Test Movie", 2022, "movie", ["netflix"]
        )
        assert result is False  # Excluded

    def test_available_on_does_not_exclude_when_not_available(self, mocker):
        """When available_on is set but media is NOT available, should not exclude."""
        from app.media_cleaner import check_excluded_justwatch

        media_data = {"title": "Test Movie", "tmdbId": 123, "year": 2022}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Movie"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"available_on": ["netflix"]}}

        mock_justwatch = MagicMock()
        mock_justwatch.available_on.return_value = False

        result = check_excluded_justwatch(
            media_data, plex_media_item, exclude, mock_justwatch
        )

        assert result is True  # Not excluded

    def test_not_available_on_excludes_when_not_available(self, mocker):
        """When not_available_on is set and media is NOT available, should exclude."""
        from app.media_cleaner import check_excluded_justwatch

        media_data = {"title": "Test Movie", "tmdbId": 123, "year": 2022}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Movie"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"not_available_on": ["netflix"]}}

        mock_justwatch = MagicMock()
        mock_justwatch.is_not_available_on.return_value = True

        result = check_excluded_justwatch(
            media_data, plex_media_item, exclude, mock_justwatch
        )

        mock_justwatch.is_not_available_on.assert_called_once_with(
            "Test Movie", 2022, "movie", ["netflix"]
        )
        assert result is False  # Excluded

    def test_not_available_on_does_not_exclude_when_available(self, mocker):
        """When not_available_on is set but media IS available, should not exclude."""
        from app.media_cleaner import check_excluded_justwatch

        media_data = {"title": "Test Movie", "tmdbId": 123, "year": 2022}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Movie"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"not_available_on": ["netflix"]}}

        mock_justwatch = MagicMock()
        mock_justwatch.is_not_available_on.return_value = False

        result = check_excluded_justwatch(
            media_data, plex_media_item, exclude, mock_justwatch
        )

        assert result is True  # Not excluded

    def test_available_on_api_error_fails_safe(self, mocker):
        """When the JustWatch API errors, the item must be excluded from deletion."""
        from app.media_cleaner import check_excluded_justwatch
        from app.modules.justwatch import JustWatchError

        mock_logger = mocker.patch("app.media_cleaner.logger")
        media_data = {"title": "Test Movie", "tmdbId": 123, "year": 2022}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Movie"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"available_on": ["netflix"]}}

        mock_justwatch = MagicMock()
        mock_justwatch.available_on.side_effect = JustWatchError("API timeout")

        result = check_excluded_justwatch(
            media_data, plex_media_item, exclude, mock_justwatch
        )

        # Fail safe: the check could not be performed, so skip the item
        assert result is False
        mock_logger.warning.assert_called_once()
        assert "Test Movie" in mock_logger.warning.call_args[0][0]

    def test_not_available_on_api_error_fails_safe(self, mocker):
        """When the JustWatch API errors, not_available_on must also fail safe."""
        from app.media_cleaner import check_excluded_justwatch
        from app.modules.justwatch import JustWatchError

        mock_logger = mocker.patch("app.media_cleaner.logger")
        media_data = {"title": "Test Movie", "tmdbId": 123, "year": 2022}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Movie"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"not_available_on": ["netflix"]}}

        mock_justwatch = MagicMock()
        mock_justwatch.is_not_available_on.side_effect = JustWatchError("API down")

        result = check_excluded_justwatch(
            media_data, plex_media_item, exclude, mock_justwatch
        )

        # Fail safe: the check could not be performed, so skip the item
        assert result is False
        mock_logger.warning.assert_called_once()

    def test_detects_movie_type_from_tmdb_id(self, mocker):
        """Should detect movie type from tmdbId in media_data."""
        from app.media_cleaner import check_excluded_justwatch

        media_data = {"title": "Test Movie", "tmdbId": 123, "year": 2022}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Movie"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"available_on": ["netflix"]}}

        mock_justwatch = MagicMock()
        mock_justwatch.available_on.return_value = False

        check_excluded_justwatch(media_data, plex_media_item, exclude, mock_justwatch)

        # Should pass "movie" as media_type
        mock_justwatch.available_on.assert_called_once_with(
            "Test Movie", 2022, "movie", ["netflix"]
        )

    def test_detects_show_type_from_tvdb_id(self, mocker):
        """Should detect show type when tmdbId is not present."""
        from app.media_cleaner import check_excluded_justwatch

        media_data = {"title": "Test Show", "tvdbId": 456, "year": 2022}
        plex_media_item = MagicMock()
        plex_media_item.title = "Test Show"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"available_on": ["netflix"]}}

        mock_justwatch = MagicMock()
        mock_justwatch.available_on.return_value = False

        check_excluded_justwatch(media_data, plex_media_item, exclude, mock_justwatch)

        # Should pass "show" as media_type (no tmdbId present)
        mock_justwatch.available_on.assert_called_once_with(
            "Test Show", 2022, "show", ["netflix"]
        )

    def test_uses_plex_title_as_fallback(self, mocker):
        """Should use Plex media item title if media_data title is missing."""
        from app.media_cleaner import check_excluded_justwatch

        media_data = {"tmdbId": 123, "year": 2022}  # No title
        plex_media_item = MagicMock()
        plex_media_item.title = "Plex Title"
        plex_media_item.year = 2022
        exclude = {"justwatch": {"available_on": ["netflix"]}}

        mock_justwatch = MagicMock()
        mock_justwatch.available_on.return_value = False

        check_excluded_justwatch(media_data, plex_media_item, exclude, mock_justwatch)

        # Should use Plex title
        mock_justwatch.available_on.assert_called_once_with(
            "Plex Title", 2022, "movie", ["netflix"]
        )


class TestMediaCleanerGetJustWatchInstance:
    def test_returns_none_when_no_justwatch_config(self, mocker, standard_config):
        """Should return None when no JustWatch exclusion config exists."""
        mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())

        media_cleaner = MediaCleaner(standard_config)
        library = {"name": "Test", "exclude": {}}

        result = media_cleaner.get_justwatch_instance(library)

        assert result is None

    def test_returns_none_when_no_country(self, mocker, standard_config):
        """Should return None when country is not configured."""
        mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())

        media_cleaner = MediaCleaner(standard_config)
        library = {"name": "Test", "exclude": {"justwatch": {"available_on": ["netflix"]}}}

        result = media_cleaner.get_justwatch_instance(library)

        assert result is None

    def test_creates_instance_with_library_country(self, mocker, standard_config):
        """Should create instance with library-level country setting."""
        mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())
        mock_justwatch = mocker.patch("app.media_cleaner.JustWatch")

        media_cleaner = MediaCleaner(standard_config)
        library = {
            "name": "Test",
            "exclude": {"justwatch": {"country": "US", "available_on": ["netflix"]}},
        }

        result = media_cleaner.get_justwatch_instance(library)

        mock_justwatch.assert_called_once_with("US", "en")
        assert result == mock_justwatch.return_value

    def test_creates_instance_with_global_country(self, mocker, standard_config):
        """Should create instance with global country setting."""
        mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())
        mock_justwatch = mocker.patch("app.media_cleaner.JustWatch")

        standard_config.settings["justwatch"] = {"country": "GB", "language": "en"}
        media_cleaner = MediaCleaner(standard_config)
        library = {"name": "Test", "exclude": {"justwatch": {"available_on": ["netflix"]}}}

        result = media_cleaner.get_justwatch_instance(library)

        mock_justwatch.assert_called_once_with("GB", "en")
        assert result == mock_justwatch.return_value

    def test_caches_instances_by_country_language(self, mocker, standard_config):
        """Should cache and reuse JustWatch instances by country+language."""
        mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())
        mock_justwatch = mocker.patch("app.media_cleaner.JustWatch")

        media_cleaner = MediaCleaner(standard_config)
        library1 = {
            "name": "Movies",
            "exclude": {"justwatch": {"country": "US", "available_on": ["netflix"]}},
        }
        library2 = {
            "name": "TV Shows",
            "exclude": {"justwatch": {"country": "US", "available_on": ["hulu"]}},
        }

        result1 = media_cleaner.get_justwatch_instance(library1)
        result2 = media_cleaner.get_justwatch_instance(library2)

        # Should only create one instance (cached)
        mock_justwatch.assert_called_once_with("US", "en")
        assert result1 == result2


@pytest.mark.unit
class TestCheckExclusionsWithJustWatch:
    """Test JustWatch integration with the full check_exclusions pipeline."""

    def test_check_exclusions_includes_justwatch(self, mocker, standard_config):
        """Test that check_exclusions includes JustWatch check."""
        mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())
        mock_justwatch = mocker.patch("app.media_cleaner.JustWatch")

        mock_justwatch_instance = MagicMock()
        mock_justwatch_instance.available_on.return_value = True
        mock_justwatch.return_value = mock_justwatch_instance

        standard_config.settings["justwatch"] = {"country": "US"}
        media_cleaner = MediaCleaner(standard_config)

        plex_item = MagicMock()
        plex_item.title = "Streaming Movie"
        plex_item.year = 2020
        plex_item.genres = [MagicMock(tag="Action")]
        plex_item.collections = []
        plex_item.labels = []
        plex_item.studio = None
        plex_item.directors = []
        plex_item.writers = []
        plex_item.roles = []
        plex_item.producers = []

        media_data = {"title": "Streaming Movie", "year": 2020, "tmdbId": 12345}
        library = {
            "name": "Movies",
            "exclude": {
                "titles": [],
                "genres": [],
                "justwatch": {"available_on": ["netflix"]},
            },
        }

        result = media_cleaner.check_exclusions(library, media_data, plex_item)

        # JustWatch check should have been called
        mock_justwatch_instance.available_on.assert_called_once()
        # Result should be False because movie is on streaming
        assert result is False

    def test_check_exclusions_justwatch_passes_when_not_on_streaming(
        self, mocker, standard_config
    ):
        """Test that movies not on streaming pass the JustWatch check."""
        mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())
        mock_justwatch = mocker.patch("app.media_cleaner.JustWatch")

        mock_justwatch_instance = MagicMock()
        mock_justwatch_instance.available_on.return_value = False
        mock_justwatch.return_value = mock_justwatch_instance

        standard_config.settings["justwatch"] = {"country": "US"}
        media_cleaner = MediaCleaner(standard_config)

        plex_item = MagicMock()
        plex_item.title = "Rare Movie"
        plex_item.year = 2020
        plex_item.genres = [MagicMock(tag="Action")]
        plex_item.collections = []
        plex_item.labels = []
        plex_item.studio = None
        plex_item.directors = []
        plex_item.writers = []
        plex_item.roles = []
        plex_item.producers = []

        media_data = {"title": "Rare Movie", "year": 2020, "tmdbId": 99999}
        library = {
            "name": "Movies",
            "exclude": {
                "titles": [],
                "genres": [],
                "justwatch": {"available_on": ["netflix"]},
            },
        }

        result = media_cleaner.check_exclusions(library, media_data, plex_item)

        # Result should be True because movie is NOT on streaming
        assert result is True

    def test_justwatch_combined_with_other_exclusions(self, mocker, standard_config):
        """Test that JustWatch works correctly with other exclusion rules."""
        mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())
        mock_justwatch = mocker.patch("app.media_cleaner.JustWatch")

        mock_justwatch_instance = MagicMock()
        mock_justwatch_instance.available_on.return_value = False  # Not on Netflix
        mock_justwatch.return_value = mock_justwatch_instance

        standard_config.settings["justwatch"] = {"country": "US"}
        media_cleaner = MediaCleaner(standard_config)

        # Movie that passes JustWatch but fails genre exclusion
        plex_item = MagicMock()
        plex_item.title = "Horror on Netflix"
        plex_item.year = 2020
        plex_item.genres = [MagicMock(tag="Horror")]  # Excluded genre
        plex_item.collections = []
        plex_item.labels = []
        plex_item.studio = None
        plex_item.directors = []
        plex_item.writers = []
        plex_item.roles = []
        plex_item.producers = []

        media_data = {"title": "Horror on Netflix", "year": 2020, "tmdbId": 11111}
        library = {
            "name": "Movies",
            "exclude": {
                "genres": ["Horror"],  # Excluded
                "justwatch": {"available_on": ["netflix"]},
            },
        }

        result = media_cleaner.check_exclusions(library, media_data, plex_item)

        # Should be False because genre is excluded (even though JustWatch passes)
        assert result is False


# Tests for check_excluded_radarr_fields function
class TestCheckExcludedRadarrFields:
    """Test cases for the check_excluded_radarr_fields function."""

    def test_no_radarr_exclusions(self):
        """Test when radarr exclusions config is empty."""
        media_data = {"title": "Test Movie", "tmdbId": 12345}
        plex_media_item = MagicMock()
        exclude = {}  # No radarr exclusions
        radarr_instance = MagicMock()

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is True

    def test_no_radarr_instance(self):
        """Test when radarr_instance is None."""
        media_data = {"title": "Test Movie", "tmdbId": 12345}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"tags": ["keep"]}}
        radarr_instance = None

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is True

    def test_media_data_used_directly(self):
        """Test that media_data is used directly without extra API calls.

        This test verifies the optimization where we use media_data directly
        (which already contains Radarr data from get_movies()) instead of
        making redundant get_movie() calls.
        """
        # media_data contains all the Radarr fields from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "tags": [1, 2]}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"tags": ["keep"]}}
        radarr_instance = MagicMock()
        radarr_instance.check_movie_has_tags.return_value = False

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is True
        # Verify get_movie() is NOT called (optimization)
        radarr_instance.get_movie.assert_not_called()

    def test_excluded_by_monitored_status_true(self, mocker):
        """Test exclusion when monitored status matches."""
        # media_data contains monitored status from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "monitored": True}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"monitored": True}}
        radarr_instance = MagicMock()

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is False

    def test_excluded_by_monitored_status_false(self, mocker):
        """Test exclusion when monitored=false matches unmonitored movie."""
        # media_data contains monitored status from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "monitored": False}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"monitored": False}}
        radarr_instance = MagicMock()

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is False

    def test_not_excluded_by_monitored_status_mismatch(self, mocker):
        """Test no exclusion when monitored status doesn't match."""
        # media_data contains monitored=False, but exclusion is for monitored=True
        media_data = {"title": "Test Movie", "tmdbId": 12345, "monitored": False}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"monitored": True}}
        radarr_instance = MagicMock()

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is True

    def test_excluded_by_quality_profile(self, mocker):
        """Test exclusion when quality profile matches."""
        # media_data contains qualityProfileId from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "qualityProfileId": 1}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"quality_profiles": ["Bluray-2160p"]}}
        radarr_instance = MagicMock()
        radarr_instance.check_movie_has_quality_profiles.return_value = True

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is False
        radarr_instance.check_movie_has_quality_profiles.assert_called_once()

    def test_not_excluded_by_quality_profile_no_match(self, mocker):
        """Test no exclusion when quality profile doesn't match."""
        # media_data contains qualityProfileId from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "qualityProfileId": 2}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"quality_profiles": ["Bluray-2160p"]}}
        radarr_instance = MagicMock()
        radarr_instance.check_movie_has_quality_profiles.return_value = False

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is True

    def test_excluded_by_tags(self, mocker):
        """Test exclusion when tags match."""
        # media_data contains tags from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "tags": [1, 2]}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"tags": ["4K", "keep"]}}
        radarr_instance = MagicMock()
        radarr_instance.check_movie_has_tags.return_value = True

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is False
        radarr_instance.check_movie_has_tags.assert_called_once()

    def test_not_excluded_by_tags_no_match(self, mocker):
        """Test no exclusion when tags don't match."""
        # media_data contains tags from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "tags": [3]}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"tags": ["4K", "keep"]}}
        radarr_instance = MagicMock()
        radarr_instance.check_movie_has_tags.return_value = False

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is True

    def test_excluded_by_path(self, mocker):
        """Test exclusion when path matches."""
        # media_data contains path from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "path": "/media/4k/movies/TestMovie"}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"paths": ["/media/4k"]}}
        radarr_instance = MagicMock()

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is False

    def test_not_excluded_by_path_no_match(self, mocker):
        """Test no exclusion when path doesn't match."""
        # media_data contains path from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "path": "/media/movies/TestMovie"}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"paths": ["/media/4k"]}}
        radarr_instance = MagicMock()

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is True

    def test_excluded_by_path_partial_match(self, mocker):
        """Test exclusion when path is a partial match (substring)."""
        # media_data contains path from get_movies()
        media_data = {"title": "Test Movie", "tmdbId": 12345, "path": "/media/4k/movies/TestMovie"}
        plex_media_item = MagicMock()
        exclude = {"radarr": {"paths": ["/4k/"]}}
        radarr_instance = MagicMock()

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        assert result is False

    def test_multiple_exclusion_criteria_first_matches(self, mocker):
        """Test that first matching criteria excludes immediately."""
        # media_data contains all Radarr fields from get_movies()
        media_data = {
            "title": "Test Movie",
            "tmdbId": 12345,
            "monitored": True,
            "tags": [],
            "path": "/media/movies"
        }
        plex_media_item = MagicMock()
        exclude = {
            "radarr": {
                "monitored": True,
                "tags": ["keep"],
                "paths": ["/media/4k"],
            }
        }
        radarr_instance = MagicMock()

        mocker.patch("app.media_cleaner.logger")

        result = check_excluded_radarr_fields(
            media_data, plex_media_item, exclude, radarr_instance
        )
        # Should be excluded by monitored status (first check)
        assert result is False


# Test check_exclusions includes radarr check
def test_check_exclusions_includes_radarr(mocker, standard_config):
    """Test that check_exclusions calls check_excluded_radarr_fields."""
    # Arrange
    library = {"name": "Test Library", "exclude": {"radarr": {"tags": ["keep"]}}}
    media_data = MagicMock()
    plex_media_item = MagicMock()
    radarr_instance = MagicMock()

    # Mock plex server constructor
    mocker.patch("app.media_cleaner.PlexServer", return_value=MagicMock())

    mock_check_excluded_radarr_fields = mocker.patch(
        "app.media_cleaner.check_excluded_radarr_fields", return_value=True
    )
    mocker.patch("app.media_cleaner.check_excluded_titles", return_value=True)
    mocker.patch("app.media_cleaner.check_excluded_genres", return_value=True)
    mocker.patch("app.media_cleaner.check_excluded_collections", return_value=True)
    mocker.patch("app.media_cleaner.check_excluded_labels", return_value=True)
    mocker.patch("app.media_cleaner.check_excluded_release_years", return_value=True)
    mocker.patch("app.media_cleaner.check_excluded_studios", return_value=True)
    mocker.patch("app.media_cleaner.check_excluded_producers", return_value=True)
    mocker.patch("app.media_cleaner.check_excluded_directors", return_value=True)
    mocker.patch("app.media_cleaner.check_excluded_writers", return_value=True)
    mocker.patch("app.media_cleaner.check_excluded_actors", return_value=True)

    # Act
    media_cleaner = MediaCleaner(standard_config)
    result = media_cleaner.check_exclusions(library, media_data, plex_media_item, radarr_instance)

    # Assert
    mock_check_excluded_radarr_fields.assert_called_once_with(
        media_data, plex_media_item, library.get("exclude"), radarr_instance
    )
    assert result is True


# Tests for preview_next deletion queue feature
class TestPreviewNextFeature:
    """Tests for preview_next deletion queue feature."""

    @patch.object(MediaCleaner, "process_library_rules")
    @patch.object(MediaCleaner, "process_show", return_value=100)
    def test_preview_next_defaults_to_max_actions(
        self, mock_process_show, mock_process_library_rules, standard_config
    ):
        """Preview count defaults to max_actions_per_run when not specified."""
        # Setup: 20 actionable items, max_actions=5, no preview_next set
        mock_items = [MagicMock(title=f"Show {i}") for i in range(20)]
        for i, item in enumerate(mock_items):
            item.__getitem__ = lambda self, key, idx=i: f"Show {idx}" if key == "title" else {}
            item.get = lambda key, default=None, idx=i: {"sizeOnDisk": 100} if key == "statistics" else default
        mock_process_library_rules.return_value = iter(mock_items)

        library = {"name": "Test", "max_actions_per_run": 5}  # No preview_next
        plex_library = MagicMock()
        all_show_data = MagicMock()
        show_activity = MagicMock()
        trakt_items = MagicMock()

        media_cleaner = MediaCleaner(standard_config)

        # Act
        saved_space, deleted_items, preview = media_cleaner.process_shows(
            library,
            MagicMock(),  # sonarr_instance
            plex_library,
            all_show_data,
            show_activity,
            trakt_items,
            max_actions_per_run=5,
            preview_next=5,  # Default inherited from max_actions
        )

        # Assert: 5 deleted, 5 in preview
        assert mock_process_show.call_count == 5
        assert len(deleted_items) == 5
        assert len(preview) == 5

    @patch.object(MediaCleaner, "process_library_rules")
    @patch.object(MediaCleaner, "process_show", return_value=100)
    def test_preview_next_explicit_value(
        self, mock_process_show, mock_process_library_rules, standard_config
    ):
        """Preview count uses explicit preview_next value."""
        # Setup: 20 items, max_actions=5, preview_next=10
        mock_items = [MagicMock() for _ in range(20)]
        for i, item in enumerate(mock_items):
            item.__getitem__ = lambda self, key, idx=i: f"Show {idx}" if key == "title" else {}
            item.get = lambda key, default=None: {"sizeOnDisk": 100} if key == "statistics" else default
        mock_process_library_rules.return_value = iter(mock_items)

        library = {"name": "Test", "max_actions_per_run": 5, "preview_next": 10}
        plex_library = MagicMock()

        media_cleaner = MediaCleaner(standard_config)

        # Act
        saved_space, deleted_items, preview = media_cleaner.process_shows(
            library,
            MagicMock(),
            plex_library,
            MagicMock(),
            MagicMock(),
            MagicMock(),
            max_actions_per_run=5,
            preview_next=10,
        )

        # Assert: 5 deleted, 10 in preview
        assert mock_process_show.call_count == 5
        assert len(deleted_items) == 5
        assert len(preview) == 10

    @patch.object(MediaCleaner, "process_library_rules")
    @patch.object(MediaCleaner, "process_show", return_value=100)
    def test_preview_next_zero_disables_preview(
        self, mock_process_show, mock_process_library_rules, standard_config
    ):
        """Setting preview_next=0 disables preview."""
        # Setup: 20 items, max_actions=5, preview_next=0
        mock_items = [MagicMock() for _ in range(20)]
        for item in mock_items:
            item.get = lambda key, default=None: {"sizeOnDisk": 100} if key == "statistics" else default
        mock_process_library_rules.return_value = iter(mock_items)

        media_cleaner = MediaCleaner(standard_config)

        # Act
        saved_space, deleted_items, preview = media_cleaner.process_shows(
            {"name": "Test"},
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            max_actions_per_run=5,
            preview_next=0,  # Disabled
        )

        # Assert: 5 deleted, empty preview
        assert mock_process_show.call_count == 5
        assert len(deleted_items) == 5
        assert len(preview) == 0

    @patch.object(MediaCleaner, "process_library_rules")
    @patch.object(MediaCleaner, "process_show", return_value=100)
    def test_preview_next_with_fewer_remaining_items(
        self, mock_process_show, mock_process_library_rules, standard_config
    ):
        """Preview returns only available items when fewer than preview_next."""
        # Setup: 8 items, max_actions=5, preview_next=10
        mock_items = [MagicMock() for _ in range(8)]
        for item in mock_items:
            item.get = lambda key, default=None: {"sizeOnDisk": 100} if key == "statistics" else default
        mock_process_library_rules.return_value = iter(mock_items)

        media_cleaner = MediaCleaner(standard_config)

        # Act
        saved_space, deleted_items, preview = media_cleaner.process_shows(
            {"name": "Test"},
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            max_actions_per_run=5,
            preview_next=10,
        )

        # Assert: 5 deleted, only 3 in preview (all remaining)
        assert mock_process_show.call_count == 5
        assert len(deleted_items) == 5
        assert len(preview) == 3

    @patch.object(MediaCleaner, "process_library_rules")
    @patch.object(MediaCleaner, "process_show", return_value=100)
    def test_preview_without_max_actions_deletes_all(
        self, mock_process_show, mock_process_library_rules, standard_config
    ):
        """Without max_actions limit, all items are deleted (no preview needed)."""
        # Setup: 5 items, no max_actions (None)
        mock_items = [MagicMock() for _ in range(5)]
        for item in mock_items:
            item.get = lambda key, default=None: {"sizeOnDisk": 100} if key == "statistics" else default
        mock_process_library_rules.return_value = iter(mock_items)

        media_cleaner = MediaCleaner(standard_config)

        # Act
        saved_space, deleted_items, preview = media_cleaner.process_shows(
            {"name": "Test"},
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
            max_actions_per_run=None,  # No limit
            preview_next=5,
        )

        # Assert: all 5 deleted, empty preview (no limit = no need for preview)
        assert mock_process_show.call_count == 5
        assert len(deleted_items) == 5
        assert len(preview) == 0

    @patch.object(MediaCleaner, "process_library_rules")
    @patch.object(MediaCleaner, "process_movie", return_value=1000)
    def test_preview_for_movies(
        self, mock_process_movie, mock_process_library_rules, standard_config
    ):
        """Preview works for movies via process_movies()."""
        # Setup: 10 movies, max_actions=3, preview_next=3
        mock_movies = [MagicMock() for _ in range(10)]
        for i, movie in enumerate(mock_movies):
            movie.__getitem__ = lambda self, key, idx=i: f"Movie {idx}" if key == "title" else 0
            movie.get = lambda key, default=None: 1000 if key == "sizeOnDisk" else default
        mock_process_library_rules.return_value = iter(mock_movies)

        media_cleaner = MediaCleaner(standard_config)
        mock_radarr = MagicMock()
        mock_radarr.get_movies.return_value = mock_movies

        # Act
        saved_space, deleted_items, preview = media_cleaner.process_movies(
            {"name": "Movies"},
            mock_radarr,
            MagicMock(),  # movies_library
            MagicMock(),  # movie_activity
            MagicMock(),  # trakt_movies
            max_actions_per_run=3,
            preview_next=3,
        )

        # Assert: 3 deleted, 3 in preview
        assert mock_process_movie.call_count == 3
        assert len(deleted_items) == 3
        assert len(preview) == 3


class TestNormalizeTitle:
    """Tests for the normalize_title function used for fuzzy title matching."""

    @pytest.mark.parametrize(
        "input_title, expected",
        [
            # Basic normalization
            ("Test Title", "test title"),
            ("TEST TITLE", "test title"),
            ("test title", "test title"),
            # Punctuation removal
            ("Star Wars: The Force Awakens", "star wars the force awakens"),
            ("Spider-Man: No Way Home", "spider man no way home"),
            ("The Batman's Legacy", "the batman s legacy"),  # Apostrophe becomes space
            ("Mission: Impossible – Fallout", "mission impossible fallout"),
            # Article handling (", The" at end -> "the " at start)
            ("Assassin, The", "the assassin"),
            ("Godfather, The", "the godfather"),
            ("Christmas Story, A", "a christmas story"),
            ("American Dream, An", "an american dream"),
            # Whitespace normalization
            ("The   Matrix", "the matrix"),
            ("  Inception  ", "inception"),
            ("Fight\tClub", "fight club"),
            # Empty and None
            ("", ""),
            # Unicode normalization (accents)
            ("Amélie", "amelie"),
            ("Señor de los Anillos", "senor de los anillos"),
            ("Crème brûlée", "creme brulee"),
            # Mixed cases
            ("James Bond: No Time to Die", "james bond no time to die"),
            ("Ant-Man and the Wasp", "ant man and the wasp"),
        ],
    )
    def test_normalize_title(self, input_title, expected):
        """Test that normalize_title handles various title formats correctly."""
        assert normalize_title(input_title) == expected

    def test_normalize_title_none_safe(self):
        """Test that normalize_title handles None gracefully."""
        # The function expects a string but should handle edge cases
        assert normalize_title("") == ""


class TestPlexLibraryIndexNormalizedMatching:
    """Tests for the PlexLibraryIndex normalized title matching."""

    def _create_mock_plex_item(self, title, year, guids=None):
        """Helper to create a mock Plex item."""
        mock_item = MagicMock()
        mock_item.title = title
        mock_item.year = year
        mock_item.guids = guids or []
        mock_item.guid = f"plex://movie/{title.lower().replace(' ', '-')}"
        return mock_item

    def test_index_builds_normalized_title_index(self):
        """Test that the index builds a normalized title index."""
        plex_item = self._create_mock_plex_item("Star Wars: The Force Awakens", 2015)
        plex_guid_item_pair = [(["plex://movie/starwars"], plex_item)]

        index = PlexLibraryIndex(plex_guid_item_pair)

        # Should have entry in by_title_year (exact lowercase)
        assert ("star wars: the force awakens", 2015) in index.by_title_year
        # Should also have entry in by_normalized_title_year (punctuation stripped)
        assert ("star wars the force awakens", 2015) in index.by_normalized_title_year

    def test_find_by_normalized_title_with_punctuation_difference(self):
        """Test finding a title when punctuation differs between source and Plex."""
        # Plex has "Star Wars: The Force Awakens"
        plex_item = self._create_mock_plex_item("Star Wars: The Force Awakens", 2015)
        plex_guid_item_pair = [(["plex://movie/starwars"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search for "Star Wars The Force Awakens" (no colon)
        result = index.find_by_title_and_year("Star Wars The Force Awakens", 2015)

        assert result is not None
        assert result.title == "Star Wars: The Force Awakens"

    def test_find_by_normalized_title_with_article_reorder(self):
        """Test finding a title when article position differs."""
        # Plex has "Assassin, The"
        plex_item = self._create_mock_plex_item("Assassin, The", 2023)
        plex_guid_item_pair = [(["plex://movie/assassin"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search for "The Assassin"
        result = index.find_by_title_and_year("The Assassin", 2023)

        assert result is not None
        assert result.title == "Assassin, The"

    def test_find_by_normalized_title_with_year_offset(self):
        """Test finding a title with year difference using normalized matching."""
        plex_item = self._create_mock_plex_item("Spider-Man: No Way Home", 2021)
        plex_guid_item_pair = [(["plex://movie/spiderman"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search with 1 year off and different punctuation
        result = index.find_by_title_and_year("Spider Man No Way Home", 2022)

        assert result is not None
        assert result.title == "Spider-Man: No Way Home"

    def test_find_by_original_title(self):
        """Test finding a title using the original_title parameter."""
        # Plex has the original French title
        plex_item = self._create_mock_plex_item("Amélie", 2001)
        plex_guid_item_pair = [(["plex://movie/amelie"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search with English title but provide original title
        result = index.find_by_title_and_year(
            "Amelie",  # English title
            2001,
            alternate_titles=[],
            original_title="Amélie"  # Original French title
        )

        assert result is not None
        assert result.title == "Amélie"

    def test_exact_match_preferred_over_normalized(self):
        """Test that exact matches are preferred over normalized matches."""
        # Two different movies with similar normalized titles
        plex_item_1 = self._create_mock_plex_item("The Matrix", 1999)
        plex_item_2 = self._create_mock_plex_item("Matrix, The", 2000)
        plex_guid_item_pair = [
            (["plex://movie/matrix1"], plex_item_1),
            (["plex://movie/matrix2"], plex_item_2),
        ]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Exact match should return the exact item
        result = index.find_by_title_and_year("The Matrix", 1999)
        assert result is not None
        assert result.title == "The Matrix"
        assert result.year == 1999

    def test_alternate_titles_checked_in_normalized_matching(self):
        """Test that alternate titles are also normalized and checked."""
        plex_item = self._create_mock_plex_item("El laberinto del fauno", 2006)
        plex_guid_item_pair = [(["plex://movie/pans-labyrinth"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search with English title and Spanish alternate
        result = index.find_by_title_and_year(
            "Pan's Labyrinth",
            2006,
            alternate_titles=["El Laberinto del Fauno"]
        )

        assert result is not None
        assert result.title == "El laberinto del fauno"


class TestPlexLibraryIndexIMDBNormalization:
    """Tests for IMDB ID normalization in PlexLibraryIndex."""

    def _create_mock_plex_item(self, title, year, guids=None):
        """Helper to create a mock Plex item."""
        mock_item = MagicMock()
        mock_item.title = title
        mock_item.year = year
        mock_item.guids = guids or []
        mock_item.guid = f"plex://movie/{title.lower().replace(' ', '-')}"
        mock_item.media = []  # No media for these tests
        return mock_item

    def test_imdb_id_with_tt_prefix(self):
        """Test that IMDB IDs with tt prefix work."""
        mock_guid = MagicMock()
        mock_guid.id = "imdb://tt0133093"
        plex_item = self._create_mock_plex_item("The Matrix", 1999, [mock_guid])
        plex_guid_item_pair = [(["plex://movie/matrix", "imdb://tt0133093"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search with tt prefix
        result = index.find_by_imdb_id("tt0133093")
        assert result is not None
        assert result.title == "The Matrix"

    def test_imdb_id_without_tt_prefix(self):
        """Test that IMDB IDs without tt prefix are normalized."""
        mock_guid = MagicMock()
        mock_guid.id = "imdb://tt0133093"
        plex_item = self._create_mock_plex_item("The Matrix", 1999, [mock_guid])
        plex_guid_item_pair = [(["plex://movie/matrix", "imdb://tt0133093"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search without tt prefix - should still find it
        result = index.find_by_imdb_id("0133093")
        assert result is not None
        assert result.title == "The Matrix"


class TestPlexLibraryIndexFilenameMatching:
    """Tests for filename matching in PlexLibraryIndex."""

    def _create_mock_plex_item_with_file(self, title, year, file_path):
        """Helper to create a mock Plex item with a file."""
        mock_item = MagicMock()
        mock_item.title = title
        mock_item.year = year
        mock_item.guids = []
        mock_item.guid = f"plex://movie/{title.lower().replace(' ', '-')}"

        # Create mock media/parts structure
        mock_part = MagicMock()
        mock_part.file = file_path
        mock_media = MagicMock()
        mock_media.parts = [mock_part]
        mock_item.media = [mock_media]

        return mock_item

    def test_find_by_filename_full_path(self):
        """Test finding item by filename from a full path."""
        plex_item = self._create_mock_plex_item_with_file(
            "The Matrix", 1999,
            "/movies/The Matrix (1999)/The.Matrix.1999.BluRay.1080p.mkv"
        )
        plex_guid_item_pair = [(["plex://movie/matrix"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search by a similar path from Radarr
        result = index.find_by_filename("/media/movies/The.Matrix.1999.BluRay.1080p.mkv")
        assert result is not None
        assert result.title == "The Matrix"

    def test_find_by_filename_just_filename(self):
        """Test finding item by just the filename."""
        plex_item = self._create_mock_plex_item_with_file(
            "Inception", 2010,
            "/movies/Inception (2010)/Inception.2010.1080p.BluRay.x264.mkv"
        )
        plex_guid_item_pair = [(["plex://movie/inception"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search by just the filename
        result = index.find_by_filename("Inception.2010.1080p.BluRay.x264.mkv")
        assert result is not None
        assert result.title == "Inception"

    def test_no_filename_match_returns_none(self):
        """Test that non-matching filename returns None."""
        plex_item = self._create_mock_plex_item_with_file(
            "The Matrix", 1999,
            "/movies/The Matrix (1999)/The.Matrix.1999.BluRay.1080p.mkv"
        )
        plex_guid_item_pair = [(["plex://movie/matrix"], plex_item)]
        index = PlexLibraryIndex(plex_guid_item_pair)

        # Search for non-existent file
        result = index.find_by_filename("Nonexistent.Movie.2020.mkv")
        assert result is None


class TestGuardEmptyWatchActivity:
    """Empty watch activity must not turn a library into deletion candidates (#287)."""

    def test_raises_for_unwatched_rule_with_empty_activity(self, media_cleaner):
        from app.media_cleaner import WatchDataError

        library = {"name": "Movies", "watch_status": "unwatched"}
        with pytest.raises(WatchDataError):
            media_cleaner.guard_empty_watch_activity(library, {}, 500)

    def test_raises_for_last_watched_threshold_with_empty_activity(self, media_cleaner):
        from app.media_cleaner import WatchDataError

        library = {"name": "Movies", "last_watched_threshold": 90}
        with pytest.raises(WatchDataError):
            media_cleaner.guard_empty_watch_activity(library, {}, 500)

    def test_passes_with_activity(self, media_cleaner):
        library = {"name": "Movies", "watch_status": "unwatched"}
        media_cleaner.guard_empty_watch_activity(library, {"guid": {}}, 500)

    def test_passes_for_empty_library(self, media_cleaner):
        library = {"name": "Movies", "watch_status": "unwatched"}
        media_cleaner.guard_empty_watch_activity(library, {}, 0)

    def test_passes_without_watch_rules(self, media_cleaner):
        # No watch-based rules: empty activity is irrelevant to decisions
        library = {"name": "Movies", "added_at_threshold": 180}
        media_cleaner.guard_empty_watch_activity(library, {}, 500)

    def test_passes_for_watched_rule(self, media_cleaner):
        # watch_status: watched fails safe on empty data (nothing matches)
        library = {"name": "Movies", "watch_status": "watched"}
        media_cleaner.guard_empty_watch_activity(library, {}, 500)

    def test_opt_out_allows_empty_history(self, media_cleaner, mocker):
        mock_logger = mocker.patch("app.media_cleaner.logger")
        library = {
            "name": "Movies",
            "watch_status": "unwatched",
            "allow_empty_watch_history": True,
        }
        media_cleaner.guard_empty_watch_activity(library, {}, 500)
        mock_logger.warning.assert_called_once()

    @pytest.mark.parametrize("media_type", ["movie", "show"])
    def test_on_demand_candidates_raise_on_empty_activity(self, media_cleaner, media_type):
        """On-demand cleanup (--free-up) must apply the same guard."""
        from app.media_cleaner import WatchDataError

        library = {"name": "Library", "watch_status": "unwatched"}
        plex_library = MagicMock(totalSize=500)
        media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
        media_cleaner.get_trakt_items = MagicMock(return_value={})
        media_cleaner.get_mdblist_items = MagicMock(return_value={})
        media_cleaner.get_imdb_items = MagicMock(return_value={})
        media_cleaner.get_movie_activity = MagicMock(return_value={})
        media_cleaner.get_show_activity = MagicMock(return_value={})
        media_cleaner.process_library_rules = MagicMock(return_value=iter([{"title": "x"}]))

        with pytest.raises(WatchDataError):
            media_cleaner.get_ordered_candidates(library, MagicMock(), media_type, all_data=[])
        media_cleaner.process_library_rules.assert_not_called()


@pytest.mark.parametrize("match_kind", ["exact", "fragment", "rating", "provider", "title", "none"])
def test_watch_index_matches_legacy_newest_alias_resolution(match_kind):
    from types import SimpleNamespace
    item = SimpleNamespace(guid="plex://movie/abcdef40", ratingKey=123,
                           type="movie", guids=["tmdb://42"], title="Film", year=2000)
    old = {"title": "Other", "year": 1990, "last_watched": datetime(2020, 1, 1)}
    recent = dict(old, last_watched=datetime(2026, 1, 1))
    key = {"exact": item.guid, "fragment": "abcdef", "rating": "123",
           "provider": "movie:tmdb:42", "title": "unrelated", "none": "40"}[match_kind]
    if match_kind == "title":
        recent = dict(recent, title="Film", year=2001)
    activity = {"unrelated-old": old, key: recent}
    if match_kind != "none":
        activity[item.guid] = old if match_kind != "exact" else recent
    index = WatchActivityIndex(activity)
    assert find_watched_data(item, index) == find_watched_data(item, activity)
    assert find_watched_data(item, index) == (None if match_kind == "none" else recent)


def test_watch_index_uses_all_title_year_aliases_and_provider_refs():
    from types import SimpleNamespace
    item = SimpleNamespace(guid="plex://movie/abc", ratingKey=123, type="movie",
                           guids=["imdb://tt42", "tmdb://42"], title="Film", year=2000)
    activity = {}
    for year in [1999, 2000, 2001, 2002]:
        activity[f"history-{year}"] = {"title": "Film", "year": year, "last_watched": datetime(year, 1, 1)}
    # The newer 2002 entry must not beat the in-tolerance 2001 title alias.
    assert find_watched_data(item, WatchActivityIndex(activity)) is activity["history-2001"]
    assert find_watched_data(item, WatchActivityIndex(activity)) == find_watched_data(item, activity)
    # A later insertion for the same title/year must not overwrite a newer watch.
    activity["same-year-newest"] = {"title": "Film", "year": 2000, "last_watched": datetime(2025, 1, 1)}
    activity["same-year-older"] = {"title": "Film", "year": 2000, "last_watched": datetime(2024, 1, 1)}
    assert find_watched_data(item, WatchActivityIndex(activity)) is activity["same-year-newest"]
    assert find_watched_data(item, WatchActivityIndex(activity)) == find_watched_data(item, activity)
    activity["movie:imdb:tt42"] = {"title": "Different", "year": 0, "last_watched": datetime(2026, 1, 1)}
    index = WatchActivityIndex(activity)
    assert find_watched_data(item, index) == find_watched_data(item, activity)
    assert find_watched_data(item, index) is activity["movie:imdb:tt42"]


def test_watch_index_does_not_rescan_activity_during_repeated_lookups():
    from types import SimpleNamespace
    activity = {f"unrelated-{n}": {"title": f"Other {n}", "year": 2000} for n in range(10000)}
    activity["movie:tmdb:42"] = {"title": "Film", "year": 2000}
    index = WatchActivityIndex(activity)
    # Poison iteration after construction. Rules and sorting must use indexes.
    class NoScan(dict):
        def items(self):
            raise AssertionError("Activity was rescanned")
        def __iter__(self):
            raise AssertionError("Activity was rescanned")
    index.by_key = NoScan(index.by_key)
    item = SimpleNamespace(guid="plex://movie/abc", ratingKey=123, type="movie",
                           guids=["tmdb://42"], title="Film", year=2000)
    for _ in range(100):
        assert find_watched_data(item, index) == activity["movie:tmdb:42"]


def test_check_mdblist_items_show_with_tmdb_and_tvdb_id(media_cleaner):
    items = {81189: {"mdblist": {}, "list": "ls1"}}
    show = {"title": "show", "tvdbId": 81189, "tmdbId": 1396}

    assert media_cleaner.check_mdblist_items(show, items) is False
