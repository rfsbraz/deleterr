import pytest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from app.modules.plex_watch_provider import PlexWatchProvider
from app.modules.watch_provider import WatchDataProvider


@pytest.fixture
def mock_plex_server():
    with patch("app.modules.plex_watch_provider.PlexServer") as mock_cls:
        mock_server = MagicMock()
        mock_cls.return_value = mock_server
        yield mock_server


@pytest.fixture
def provider(mock_plex_server):
    return PlexWatchProvider("http://localhost:32400", "test_token")


class TestPlexWatchProviderProtocol:
    def test_plex_satisfies_protocol(self, provider):
        """PlexWatchProvider instance is recognized as a WatchDataProvider."""
        assert isinstance(provider, WatchDataProvider)


class TestTestConnection:
    def test_test_connection(self, provider, mock_plex_server):
        """test_connection calls plex.library.sections()."""
        provider.test_connection()
        mock_plex_server.library.sections.assert_called_once()


class TestRefreshLibrary:
    def test_refresh_library(self, provider, mock_plex_server):
        """refresh_library calls sectionByID().refresh()."""
        provider.refresh_library("1")
        mock_plex_server.library.sectionByID.assert_called_once_with(1)
        mock_plex_server.library.sectionByID.return_value.refresh.assert_called_once()


class TestGetActivity:
    def _make_movie_item(self, guid, rating_key, title, year, viewed_at):
        item = MagicMock()
        item.type = "movie"
        item.guid = guid
        item.ratingKey = rating_key
        item.title = title
        item.year = year
        item.viewedAt = viewed_at
        return item

    def _make_episode_item(
        self, guid, grandparent_rating_key, grandparent_title, year, viewed_at
    ):
        item = MagicMock()
        item.type = "episode"
        item.guid = guid
        item.grandparentRatingKey = grandparent_rating_key
        item.grandparentTitle = grandparent_title
        item.grandparentYear = year
        item.year = year
        item.viewedAt = viewed_at
        return item

    def test_get_activity_movies(self, provider, mock_plex_server):
        """Movie history is keyed by GUID and ratingKey."""
        viewed = datetime(2024, 6, 15, 12, 0, 0)
        movie = self._make_movie_item(
            "plex://movie/abc", 100, "Test Movie", 2020, viewed
        )
        mock_plex_server.history.return_value = [movie]

        result = provider.get_activity("1")

        assert "plex://movie/abc" in result
        assert "100" in result
        assert result["plex://movie/abc"]["title"] == "Test Movie"
        assert result["plex://movie/abc"]["year"] == 2020

    def test_get_activity_tv_shows(self, provider, mock_plex_server):
        """Episode history is keyed by GUID and grandparentRatingKey."""
        viewed = datetime(2024, 6, 15, 12, 0, 0)
        episode = self._make_episode_item(
            "plex://episode/xyz", 200, "Test Show", 2019, viewed
        )
        mock_plex_server.history.return_value = [episode]

        result = provider.get_activity("1")

        assert "plex://episode/xyz" in result
        assert "200" in result
        assert result["200"]["title"] == "Test Show"
        assert result["200"]["year"] == 2019

    def test_get_activity_keeps_most_recent(self, provider, mock_plex_server):
        """When the same key appears multiple times, keep the most recent."""
        older = datetime(2024, 1, 1, 0, 0, 0)
        newer = datetime(2024, 6, 15, 12, 0, 0)

        movie_old = self._make_movie_item(
            "plex://movie/abc", 100, "Test Movie", 2020, older
        )
        movie_new = self._make_movie_item(
            "plex://movie/abc", 100, "Test Movie", 2020, newer
        )
        mock_plex_server.history.return_value = [movie_old, movie_new]

        result = provider.get_activity("1")

        assert result["plex://movie/abc"]["last_watched"] == newer

    def test_get_activity_empty(self, provider, mock_plex_server):
        """Empty history returns empty dict."""
        mock_plex_server.history.return_value = []

        result = provider.get_activity("1")

        assert result == {}


class TestHasUserWatched:
    def _setup_accounts(self, mock_plex_server, accounts):
        """Set up mock system accounts."""
        mock_accounts = []
        for name, account_id in accounts:
            account = MagicMock()
            account.name = name
            account.id = account_id
            mock_accounts.append(account)
        mock_plex_server.systemAccounts.return_value = mock_accounts

    def test_has_user_watched_found(self, provider, mock_plex_server):
        """Returns True when user has watched the item."""
        self._setup_accounts(mock_plex_server, [("testuser", 42)])
        mock_plex_server.history.return_value = [MagicMock()]

        result = provider.has_user_watched("1", "100", None, "testuser")

        assert result is True
        mock_plex_server.history.assert_called_once_with(
            librarySectionID=1,
            ratingKey=100,
            accountID=42,
            maxresults=1,
        )

    def test_has_user_watched_not_found(self, provider, mock_plex_server):
        """Returns False when user has not watched the item."""
        self._setup_accounts(mock_plex_server, [("testuser", 42)])
        mock_plex_server.history.return_value = []

        result = provider.has_user_watched("1", "100", None, "testuser")

        assert result is False

    def test_has_user_watched_unknown_user(self, provider, mock_plex_server):
        """Returns False for unknown username."""
        self._setup_accounts(mock_plex_server, [("otheruser", 99)])

        result = provider.has_user_watched("1", "100", None, "unknown_user")

        assert result is False

    def test_has_user_watched_uses_grandparent_key(self, provider, mock_plex_server):
        """Uses grandparent_rating_key for TV shows."""
        self._setup_accounts(mock_plex_server, [("testuser", 42)])
        mock_plex_server.history.return_value = [MagicMock()]

        provider.has_user_watched("1", "100", "200", "testuser")

        mock_plex_server.history.assert_called_once_with(
            librarySectionID=1,
            ratingKey=200,
            accountID=42,
            maxresults=1,
        )

    def test_has_user_watched_empty_user(self, provider, mock_plex_server):
        """Returns False for empty user string."""
        result = provider.has_user_watched("1", "100", None, "")
        assert result is False

    def test_has_user_watched_no_key(self, provider, mock_plex_server):
        """Returns False when both rating_key and grandparent_rating_key are None."""
        result = provider.has_user_watched("1", None, None, "testuser")
        assert result is False


def _episode_history(**attrs):
    """Build a real plexapi EpisodeHistory as returned by PlexServer.history().

    Plex's history endpoint omits grandparentRatingKey and guid for episodes;
    only grandparentKey (/library/metadata/<id>) identifies the show (#317).
    """
    from xml.etree import ElementTree as ET
    from plexapi.video import EpisodeHistory

    base = {
        "historyKey": "/status/sessions/history/1",
        "key": "/library/metadata/200",
        "parentKey": "/library/metadata/150",
        "grandparentKey": "/library/metadata/100",
        "title": "Pilot",
        "grandparentTitle": "Modern Family",
        "type": "episode",
        "viewedAt": "1759500000",
        "accountID": "1",
        "librarySectionID": "2",
    }
    base.update(attrs)
    element = ET.Element("Video", {k: v for k, v in base.items() if v is not None})
    return EpisodeHistory(MagicMock(), element, initpath="/status/sessions/history/all")


def _deleted_episode_history(**attrs):
    """Episode play whose Plex metadata was deleted (#497).

    After a show is removed, Plex keeps the history row but drops the
    metadata identifiers: grandparentKey, grandparentRatingKey,
    grandparentGuid, ratingKey, and key are all empty.
    """
    deleted = {
        "key": None,
        "parentKey": None,
        "grandparentKey": None,
        "ratingKey": None,
        "grandparentRatingKey": None,
        "grandparentGuid": None,
        "guid": None,
    }
    deleted.update(attrs)
    return _episode_history(**deleted)


def _movie_history(**attrs):
    """Build a real plexapi MovieHistory as returned by PlexServer.history()."""
    from xml.etree import ElementTree as ET
    from plexapi.video import MovieHistory

    base = {
        "historyKey": "/status/sessions/history/9",
        "key": "/library/metadata/50",
        "ratingKey": "50",
        "guid": "plex://movie/abc",
        "title": "Test Movie",
        "type": "movie",
        "year": "2020",
        "viewedAt": "1759500000",
        "accountID": "1",
        "librarySectionID": "1",
    }
    base.update(attrs)
    element = ET.Element("Video", {k: v for k, v in base.items() if v is not None})
    return MovieHistory(MagicMock(), element, initpath="/status/sessions/history/all")


def _deleted_movie_history(**attrs):
    """Movie play whose Plex metadata was deleted (#497)."""
    deleted = {
        "key": None,
        "ratingKey": None,
        "guid": None,
    }
    deleted.update(attrs)
    return _movie_history(**deleted)


def _library_show(title="Modern Family", rating_key=100, guid="plex://show/abc", year=2009):
    return MagicMock(
        type="show",
        title=title,
        ratingKey=rating_key,
        guid=guid,
        year=year,
        guids=[],
    )


def _library_movie(title="Test Movie", rating_key=50, guid="plex://movie/abc", year=2020):
    return MagicMock(
        type="movie",
        title=title,
        ratingKey=rating_key,
        guid=guid,
        year=year,
        guids=[],
    )


class TestEpisodeHistoryShowIdentity:
    """Episode plays must map back to their show (#317)."""

    def test_fixture_matches_plex_history_shape(self):
        entry = _episode_history()
        assert entry.grandparentRatingKey is None
        assert entry.guid is None

    def test_show_key_derived_from_grandparent_key(self, provider, mock_plex_server):
        mock_plex_server.history.return_value = [_episode_history()]

        result = provider.get_activity("2")

        assert "100" in result
        assert result["100"]["title"] == "Modern Family"
        assert result["100"]["last_watched"] == datetime.fromtimestamp(1759500000)

    def test_grandparent_guid_used_when_present(self, provider, mock_plex_server):
        mock_plex_server.history.return_value = [
            _episode_history(grandparentGuid="plex://show/abc")
        ]

        result = provider.get_activity("2")

        assert "plex://show/abc" in result
        assert "100" in result

    def test_most_recent_play_per_show(self, provider, mock_plex_server):
        mock_plex_server.history.return_value = [
            _episode_history(viewedAt="1700000000"),
            _episode_history(key="/library/metadata/201", viewedAt="1759500000"),
        ]

        result = provider.get_activity("2")

        assert result["100"]["last_watched"] == datetime.fromtimestamp(1759500000)

    def test_unresolvable_show_fails_safe(self, provider, mock_plex_server):
        """Plays that can't be tied to a show must not make shows look unwatched."""
        from app.modules.plex_watch_provider import PlexWatchHistoryError
        from app.modules.tautulli import TautulliApiError

        mock_plex_server.history.return_value = [
            _episode_history(),
            _episode_history(grandparentKey=None, viewedAt="1759600000"),
        ]

        with pytest.raises(PlexWatchHistoryError, match="Modern Family"):
            provider.get_activity("2")
        # Existing per-library handlers (scheduled run and --free-up) catch it
        assert issubclass(PlexWatchHistoryError, TautulliApiError)

    def test_recently_watched_show_matches_plex_show(self, provider, mock_plex_server):
        from app.media_cleaner import find_watched_data

        mock_plex_server.history.return_value = [_episode_history()]
        show = MagicMock(guid="plex://show/abc", ratingKey=100, title="Modern Family", year=2009)

        watched = find_watched_data(show, provider.get_activity("2"))

        assert watched is not None
        assert watched["last_watched"] == datetime.fromtimestamp(1759500000)


class TestPlexProviderShowHistoryOnDemand:
    """--free-up (get_ordered_candidates) must see Plex episode plays (#317)."""

    def _cleaner(self, history):
        from app.modules.plex_watch_provider import PlexWatchProvider

        from app.media_cleaner import MediaCleaner

        with patch("app.modules.plex_watch_provider.PlexServer") as server_cls, \
                patch("app.media_cleaner.PlexServer"):
            server_cls.return_value.history.return_value = history
            cleaner = MediaCleaner(MagicMock(settings={"plex": {"url": "http://plex", "token": "t"}}))
            cleaner.watch_provider = PlexWatchProvider("http://plex", "token")
        return cleaner

    def test_recently_watched_show_is_not_a_candidate(self):
        recent = str(int((datetime.now() - timedelta(days=8)).timestamp()))
        cleaner = self._cleaner([_episode_history(viewedAt=recent)])

        show = MagicMock(
            guid="plex://show/abc", guids=[], ratingKey=100,
            title="Modern Family", year=2009, collections=[],
            addedAt=datetime(2015, 1, 1),
        )
        plex_library = MagicMock(key=2, totalSize=1)
        plex_library.all.return_value = [show]
        cleaner.get_plex_library = MagicMock(return_value=plex_library)
        sonarr_show = {
            "title": "Modern Family", "year": 2009, "alternateTitles": [],
            "tvdbId": 95011, "seriesType": "standard", "path": "/tv/Modern Family",
            "statistics": {"episodeFileCount": 250, "sizeOnDisk": 1},
        }
        library = {"name": "TV", "sonarr": "Sonarr", "last_watched_threshold": 365}

        candidates = cleaner.get_ordered_candidates(
            library, MagicMock(), "show", all_data=[sonarr_show]
        )

        assert candidates == []

    def test_deleted_show_history_does_not_block_candidates(self):
        """Deleted-show plays must not skip --free-up for the rest of the library (#497)."""
        recent = str(int((datetime.now() - timedelta(days=8)).timestamp()))
        cleaner = self._cleaner([
            _episode_history(viewedAt=recent),
            _deleted_episode_history(
                grandparentTitle="Gone Show",
                viewedAt=recent,
            ),
        ])

        show = MagicMock(
            guid="plex://show/abc", guids=[], ratingKey=100,
            title="Modern Family", year=2009, collections=[],
            addedAt=datetime(2015, 1, 1), type="show",
        )
        plex_library = MagicMock(key=2, totalSize=1)
        plex_library.all.return_value = [show]
        cleaner.get_plex_library = MagicMock(return_value=plex_library)
        sonarr_show = {
            "title": "Modern Family", "year": 2009, "alternateTitles": [],
            "tvdbId": 95011, "seriesType": "standard", "path": "/tv/Modern Family",
            "statistics": {"episodeFileCount": 250, "sizeOnDisk": 1},
        }
        library = {"name": "TV", "sonarr": "Sonarr", "last_watched_threshold": 365}

        candidates = cleaner.get_ordered_candidates(
            library, MagicMock(), "show", all_data=[sonarr_show]
        )

        assert candidates == []

    def test_readded_show_with_only_deleted_plays_is_not_a_candidate(self):
        recent = str(int((datetime.now() - timedelta(days=8)).timestamp()))
        cleaner = self._cleaner([
            _deleted_episode_history(viewedAt=recent),
        ])

        show = MagicMock(
            guid="plex://show/readded", guids=[], ratingKey=300,
            title="Modern Family", year=2009, collections=[],
            addedAt=datetime(2015, 1, 1), type="show",
        )
        plex_library = MagicMock(key=2, totalSize=1)
        plex_library.all.return_value = [show]
        cleaner.get_plex_library = MagicMock(return_value=plex_library)
        sonarr_show = {
            "title": "Modern Family", "year": 2009, "alternateTitles": [],
            "tvdbId": 95011, "seriesType": "standard", "path": "/tv/Modern Family",
            "statistics": {"episodeFileCount": 250, "sizeOnDisk": 1},
        }
        library = {"name": "TV", "sonarr": "Sonarr", "last_watched_threshold": 365}

        candidates = cleaner.get_ordered_candidates(
            library, MagicMock(), "show", all_data=[sonarr_show]
        )

        assert candidates == []

    def test_only_deleted_history_does_not_trip_empty_watch_guard(self):
        """A library whose only Plex history is deleted titles must still be processed."""
        recent = str(int((datetime.now() - timedelta(days=8)).timestamp()))
        cleaner = self._cleaner([
            _deleted_episode_history(
                grandparentTitle="Gone Show",
                viewedAt=recent,
            ),
        ])

        show = MagicMock(
            guid="plex://show/abc", guids=[], ratingKey=100,
            title="Modern Family", year=2009, collections=[],
            addedAt=datetime(2015, 1, 1), type="show",
        )
        plex_library = MagicMock(key=2, totalSize=1)
        plex_library.all.return_value = [show]
        cleaner.get_plex_library = MagicMock(return_value=plex_library)
        sonarr_show = {
            "title": "Modern Family", "year": 2009, "alternateTitles": [],
            "tvdbId": 95011, "seriesType": "standard", "path": "/tv/Modern Family",
            "statistics": {"episodeFileCount": 250, "sizeOnDisk": 1},
        }
        library = {"name": "TV", "sonarr": "Sonarr", "last_watched_threshold": 365}

        candidates = cleaner.get_ordered_candidates(
            library, MagicMock(), "show", all_data=[sonarr_show]
        )

        assert [item["title"] for item in candidates] == ["Modern Family"]


class TestDeletedItemHistory:
    """Deleted Plex metadata must not abort the library (#497)."""

    def test_deleted_episode_fixture_has_no_metadata_ids(self):
        entry = _deleted_episode_history()
        assert entry.grandparentKey is None
        assert entry.grandparentRatingKey is None
        assert entry.grandparentGuid is None
        assert entry.ratingKey is None
        assert not entry.key

    def test_deleted_show_history_does_not_skip_library(self, provider, mock_plex_server):
        """Plays for shows already removed from Plex must not abort get_activity."""
        mock_plex_server.history.return_value = [
            _episode_history(),
            _deleted_episode_history(
                grandparentTitle="Deleted Show",
                title="Old Pilot",
                viewedAt="1700000000",
            ),
        ]

        result = provider.get_activity("2")

        assert "100" in result
        assert result["100"]["title"] == "Modern Family"

    def test_deleted_show_history_with_library_items(self, provider, mock_plex_server):
        mock_plex_server.history.return_value = [
            _episode_history(),
            _deleted_episode_history(grandparentTitle="Gone Show", viewedAt="1700000000"),
        ]
        remaining = _library_show()

        result = provider.get_activity("2", library_items=[remaining])

        assert "100" in result
        assert result["100"]["title"] == "Modern Family"

    def test_deleted_show_history_without_library_items(self, provider, mock_plex_server):
        mock_plex_server.history.return_value = [
            _deleted_episode_history(grandparentTitle="Gone Show"),
            _episode_history(),
        ]

        result = provider.get_activity("2", library_items=None)

        assert "100" in result

    def test_readded_show_keeps_newer_resolved_plays(self, provider, mock_plex_server):
        """A re-added show with current plays stays protected; old deleted plays must not abort."""
        from app.media_cleaner import find_watched_data

        mock_plex_server.history.return_value = [
            _deleted_episode_history(viewedAt="1700000000"),
            _episode_history(
                grandparentKey="/library/metadata/300",
                key="/library/metadata/301",
                viewedAt="1759500000",
            ),
        ]
        readded = _library_show(rating_key=300, guid="plex://show/readded")

        activity = provider.get_activity("2", library_items=[readded])
        watched = find_watched_data(readded, activity)

        assert watched is not None
        assert watched["last_watched"] == datetime.fromtimestamp(1759500000)

    def test_readded_show_only_old_deleted_plays_protected_with_library_items(
        self, provider, mock_plex_server
    ):
        """Old deleted plays must still protect a show that was later re-added."""
        from app.media_cleaner import find_watched_data

        mock_plex_server.history.return_value = [
            _deleted_episode_history(viewedAt="1759500000"),
        ]
        readded = _library_show(rating_key=300, guid="plex://show/readded")

        activity = provider.get_activity("2", library_items=[readded])
        watched = find_watched_data(readded, activity)

        assert watched is not None
        assert watched["last_watched"] == datetime.fromtimestamp(1759500000)
        assert watched["title"] == "Modern Family"

    def test_readded_show_only_old_deleted_plays_without_library_items(
        self, provider, mock_plex_server
    ):
        """Without library_items, deleted plays still must not abort the library."""
        mock_plex_server.history.return_value = [
            _deleted_episode_history(viewedAt="1759500000"),
        ]

        result = provider.get_activity("2")

        assert result
        titles = {entry["title"] for entry in result.values()}
        assert "Modern Family" in titles

    def test_live_episode_missing_show_ids_still_fails_safe(self, provider, mock_plex_server):
        """A live episode that still has a metadata key but no show id stays fail-closed."""
        from app.modules.plex_watch_provider import PlexWatchHistoryError

        mock_plex_server.history.return_value = [
            _episode_history(grandparentKey=None, viewedAt="1759600000"),
        ]

        with pytest.raises(PlexWatchHistoryError, match="Modern Family"):
            provider.get_activity("2")

    def test_live_unresolvable_episode_fails_even_when_title_matches_library(
        self, provider, mock_plex_server
    ):
        from app.modules.plex_watch_provider import PlexWatchHistoryError

        mock_plex_server.history.return_value = [
            _episode_history(grandparentKey=None),
        ]

        with pytest.raises(PlexWatchHistoryError, match="Modern Family"):
            provider.get_activity("2", library_items=[_library_show()])

    def test_live_episode_with_rating_key_but_no_show_ids_fails_safe(
        self, provider, mock_plex_server
    ):
        from app.modules.plex_watch_provider import PlexWatchHistoryError

        mock_plex_server.history.return_value = [
            _episode_history(grandparentKey=None, ratingKey="200"),
        ]

        with pytest.raises(PlexWatchHistoryError, match="Modern Family"):
            provider.get_activity("2", library_items=[_library_show()])

    def test_deleted_movie_history_does_not_skip_library(self, provider, mock_plex_server):
        mock_plex_server.history.return_value = [
            _movie_history(),
            _deleted_movie_history(title="Gone Movie", year="1999", viewedAt="1700000000"),
        ]

        result = provider.get_activity("1", library_items=[_library_movie()])

        assert "plex://movie/abc" in result
        assert "50" in result

    def test_readded_movie_only_old_deleted_plays_protected_with_library_items(
        self, provider, mock_plex_server
    ):
        from app.media_cleaner import find_watched_data

        mock_plex_server.history.return_value = [
            _deleted_movie_history(viewedAt="1759500000"),
        ]
        readded = _library_movie(rating_key=77, guid="plex://movie/readded")

        activity = provider.get_activity("1", library_items=[readded])
        watched = find_watched_data(readded, activity)

        assert watched is not None
        assert watched["last_watched"] == datetime.fromtimestamp(1759500000)

    def test_deleted_movie_history_without_library_items(self, provider, mock_plex_server):
        mock_plex_server.history.return_value = [
            _movie_history(),
            _deleted_movie_history(title="Gone Movie", year="1999"),
        ]

        result = provider.get_activity("1")

        assert "50" in result

    def test_library_with_only_deleted_show_history_is_not_an_error(
        self, provider, mock_plex_server
    ):
        mock_plex_server.history.return_value = [
            _deleted_episode_history(grandparentTitle="Gone Show"),
        ]

        remaining = _library_show()
        result = provider.get_activity("2", library_items=[remaining])

        assert result
        assert "100" not in result
        from app.media_cleaner import find_watched_data
        assert find_watched_data(remaining, result) is None

    def test_only_deleted_history_does_not_look_empty_to_watch_guard(
        self, provider, mock_plex_server
    ):
        """Unmatched deleted plays must keep activity non-empty for the empty-history guard."""
        mock_plex_server.history.return_value = [
            _deleted_episode_history(grandparentTitle="Gone Show"),
        ]

        result = provider.get_activity("2", library_items=[_library_show()])

        assert result

    def test_untitled_deleted_episode_still_fails_safe(self, provider, mock_plex_server):
        """A deleted play with no title cannot be proven unrelated to the library."""
        from app.modules.plex_watch_provider import PlexWatchHistoryError

        mock_plex_server.history.return_value = [
            _deleted_episode_history(grandparentTitle=None, title=None),
        ]

        with pytest.raises(PlexWatchHistoryError, match="unknown show"):
            provider.get_activity("2", library_items=[_library_show()])

    def test_untitled_deleted_movie_still_fails_safe(self, provider, mock_plex_server):
        """A deleted movie play with no title cannot be proven unrelated to the library."""
        from app.modules.plex_watch_provider import PlexWatchHistoryError

        mock_plex_server.history.return_value = [
            _movie_history(title="Other Movie", ratingKey="50", guid="plex://movie/other"),
            _deleted_movie_history(title=None),
        ]

        with pytest.raises(PlexWatchHistoryError, match="unknown movie"):
            provider.get_activity("1", library_items=[_library_movie()])

    def test_ambiguous_same_title_shows_fail_safe(self, provider, mock_plex_server):
        """A deleted play must not mark every same-titled remake as watched."""
        from app.modules.plex_watch_provider import PlexWatchHistoryError

        mock_plex_server.history.return_value = [
            _deleted_episode_history(viewedAt="1759500000"),
        ]
        first = _library_show(rating_key=300, guid="plex://show/one")
        second = _library_show(rating_key=301, guid="plex://show/two", year=2010)

        with pytest.raises(PlexWatchHistoryError, match="Modern Family"):
            provider.get_activity("2", library_items=[first, second])

    def test_readded_movie_year_mismatch_does_not_attach_wrong_title(
        self, provider, mock_plex_server
    ):
        from app.media_cleaner import find_watched_data

        mock_plex_server.history.return_value = [
            _deleted_movie_history(title="Test Movie", year="1999"),
        ]
        current = _library_movie(title="Test Movie", year=2020, rating_key=77)

        activity = provider.get_activity("1", library_items=[current])

        assert find_watched_data(current, activity) is None

    def test_whitespace_only_grandparent_title_fails_safe(self, provider, mock_plex_server):
        """Whitespace-only show titles cannot be matched and must fail closed."""
        from app.modules.plex_watch_provider import PlexWatchHistoryError

        mock_plex_server.history.return_value = [
            _deleted_episode_history(grandparentTitle="   "),
        ]

        with pytest.raises(PlexWatchHistoryError, match="unknown show"):
            provider.get_activity("2", library_items=[_library_show()])

    def test_readded_show_reattaches_when_title_differs_by_case_or_space(
        self, provider, mock_plex_server
    ):
        from app.media_cleaner import find_watched_data

        mock_plex_server.history.return_value = [
            _deleted_episode_history(
                grandparentTitle="  MODERN FAMILY  ",
                viewedAt="1759500000",
            ),
        ]
        readded = _library_show(rating_key=300, guid="plex://show/readded")

        activity = provider.get_activity("2", library_items=[readded])
        watched = find_watched_data(readded, activity)

        assert watched is not None
        assert watched["last_watched"] == datetime.fromtimestamp(1759500000)

    def test_readded_show_reattaches_nfd_title_to_nfc_library_item(
        self, provider, mock_plex_server
    ):
        import unicodedata
        from app.media_cleaner import find_watched_data

        nfc_title = unicodedata.normalize("NFC", "Café")
        nfd_title = unicodedata.normalize("NFD", "Café")
        assert nfc_title != nfd_title

        mock_plex_server.history.return_value = [
            _deleted_episode_history(
                grandparentTitle=nfd_title,
                viewedAt="1759500000",
            ),
        ]
        readded = _library_show(
            title=nfc_title, rating_key=300, guid="plex://show/readded"
        )

        activity = provider.get_activity("2", library_items=[readded])
        watched = find_watched_data(readded, activity)

        assert watched is not None
        assert watched["last_watched"] == datetime.fromtimestamp(1759500000)

    def test_readded_movie_reattaches_when_title_differs_by_case_or_space(
        self, provider, mock_plex_server
    ):
        from app.media_cleaner import find_watched_data

        mock_plex_server.history.return_value = [
            _deleted_movie_history(title="  TEST MOVIE  ", viewedAt="1759500000"),
        ]
        readded = _library_movie(rating_key=77, guid="plex://movie/readded")

        activity = provider.get_activity("1", library_items=[readded])
        watched = find_watched_data(readded, activity)

        assert watched is not None
        assert watched["last_watched"] == datetime.fromtimestamp(1759500000)

    def test_readded_movie_reattaches_nfd_title_to_nfc_library_item(
        self, provider, mock_plex_server
    ):
        import unicodedata
        from app.media_cleaner import find_watched_data

        nfc_title = unicodedata.normalize("NFC", "Amélie")
        nfd_title = unicodedata.normalize("NFD", "Amélie")
        assert nfc_title != nfd_title

        mock_plex_server.history.return_value = [
            _deleted_movie_history(title=nfd_title, viewedAt="1759500000"),
        ]
        readded = _library_movie(
            title=nfc_title, rating_key=77, guid="plex://movie/readded"
        )

        activity = provider.get_activity("1", library_items=[readded])
        watched = find_watched_data(readded, activity)

        assert watched is not None
        assert watched["last_watched"] == datetime.fromtimestamp(1759500000)

    def test_surviving_parent_key_still_fails_safe(self, provider, mock_plex_server):
        """A season key means the episode metadata is still live."""
        from app.modules.plex_watch_provider import PlexWatchHistoryError

        mock_plex_server.history.return_value = [
            _deleted_episode_history(parentKey="/library/metadata/150"),
        ]

        with pytest.raises(PlexWatchHistoryError, match="Modern Family"):
            provider.get_activity("2", library_items=[_library_show()])

    def test_deleted_play_before_same_title_show_premiere_does_not_reattach(
        self, provider, mock_plex_server
    ):
        """An older play must not mark a later same-titled remake as watched."""
        from app.media_cleaner import find_watched_data

        played = datetime(2010, 6, 1)
        mock_plex_server.history.return_value = [
            _deleted_episode_history(viewedAt=str(int(played.timestamp()))),
        ]
        remake = _library_show(rating_key=300, guid="plex://show/remake", year=2020)

        activity = provider.get_activity("2", library_items=[remake])

        assert activity
        assert find_watched_data(remake, activity) is None

    def test_deleted_play_with_different_show_year_does_not_reattach(
        self, provider, mock_plex_server
    ):
        from app.media_cleaner import find_watched_data

        mock_plex_server.history.return_value = [
            _deleted_episode_history(grandparentYear="2009", viewedAt="1759500000"),
        ]
        remake = _library_show(rating_key=300, guid="plex://show/remake", year=2020)

        activity = provider.get_activity("2", library_items=[remake])

        assert find_watched_data(remake, activity) is None

    def test_readded_show_play_in_premiere_year_still_reattaches(
        self, provider, mock_plex_server
    ):
        from app.media_cleaner import find_watched_data

        played = datetime(2009, 10, 1)
        mock_plex_server.history.return_value = [
            _deleted_episode_history(viewedAt=str(int(played.timestamp()))),
        ]
        readded = _library_show(rating_key=300, guid="plex://show/readded", year=2009)

        activity = provider.get_activity("2", library_items=[readded])
        watched = find_watched_data(readded, activity)

        assert watched is not None
        assert watched["last_watched"] == played

    def test_deleted_movie_play_before_same_title_premiere_does_not_reattach(
        self, provider, mock_plex_server
    ):
        from app.media_cleaner import find_watched_data

        played = datetime(2010, 6, 1)
        mock_plex_server.history.return_value = [
            _deleted_movie_history(
                year=None, viewedAt=str(int(played.timestamp()))
            ),
        ]
        remake = _library_movie(rating_key=77, guid="plex://movie/remake", year=2020)

        activity = provider.get_activity("1", library_items=[remake])

        assert activity
        assert find_watched_data(remake, activity) is None

    def test_unmatched_deleted_play_year_does_not_rematch_nearby_remake(
        self, provider, mock_plex_server
    ):
        """A rejected deleted play must not rematch through the ±1-year fallback."""
        from app.media_cleaner import WatchActivityIndex, find_watched_data

        played = datetime(2019, 6, 1)
        viewed_at = str(int(played.timestamp()))
        mock_plex_server.history.return_value = [
            _deleted_episode_history(grandparentYear="2019", viewedAt=viewed_at),
        ]
        remake_show = _library_show(
            rating_key=300, guid="plex://show/remake", year=2020
        )

        show_activity = provider.get_activity("2", library_items=[remake_show])

        assert show_activity
        assert find_watched_data(remake_show, show_activity) is None
        assert find_watched_data(remake_show, WatchActivityIndex(show_activity)) is None

        mock_plex_server.history.return_value = [
            _deleted_movie_history(year="2019", viewedAt=viewed_at),
        ]
        remake_movie = _library_movie(
            rating_key=77, guid="plex://movie/remake", year=2020
        )

        movie_activity = provider.get_activity("1", library_items=[remake_movie])

        assert movie_activity
        assert find_watched_data(remake_movie, movie_activity) is None
        assert find_watched_data(remake_movie, WatchActivityIndex(movie_activity)) is None

    def test_reattached_deleted_play_does_not_mark_nearby_remake_watched(
        self, provider, mock_plex_server
    ):
        """A play reattached to the older title must not also mark the remake watched."""
        from app.media_cleaner import WatchActivityIndex, find_watched_data

        played = datetime(2019, 6, 1)
        viewed_at = str(int(played.timestamp()))
        mock_plex_server.history.return_value = [
            _deleted_episode_history(
                grandparentTitle="The Office",
                grandparentYear="2019",
                viewedAt=viewed_at,
            ),
        ]
        older_show = _library_show(
            title="The Office", rating_key=300, guid="plex://show/old", year=2019
        )
        remake_show = _library_show(
            title="The Office", rating_key=301, guid="plex://show/new", year=2020
        )

        show_activity = provider.get_activity(
            "2", library_items=[older_show, remake_show]
        )

        assert find_watched_data(older_show, show_activity) is not None
        assert find_watched_data(older_show, WatchActivityIndex(show_activity)) is not None
        assert find_watched_data(remake_show, show_activity) is None
        assert find_watched_data(remake_show, WatchActivityIndex(show_activity)) is None

        mock_plex_server.history.return_value = [
            _deleted_movie_history(title="Dune", year="2019", viewedAt=viewed_at),
        ]
        older_movie = _library_movie(
            title="Dune", rating_key=50, guid="plex://movie/old", year=2019
        )
        remake_movie = _library_movie(
            title="Dune", rating_key=51, guid="plex://movie/new", year=2020
        )

        movie_activity = provider.get_activity(
            "1", library_items=[older_movie, remake_movie]
        )

        assert find_watched_data(older_movie, movie_activity) is not None
        assert find_watched_data(older_movie, WatchActivityIndex(movie_activity)) is not None
        assert find_watched_data(remake_movie, movie_activity) is None
        assert find_watched_data(remake_movie, WatchActivityIndex(movie_activity)) is None

    def test_adjacent_year_deleted_play_after_premiere_does_not_reattach(
        self, provider, mock_plex_server
    ):
        """A later play of a deleted title must not attach to a one-year-newer remake."""
        from app.media_cleaner import WatchActivityIndex, find_watched_data

        played = datetime(2025, 6, 1)
        viewed_at = str(int(played.timestamp()))
        mock_plex_server.history.return_value = [
            _deleted_episode_history(
                grandparentTitle="The Office",
                grandparentYear="2019",
                viewedAt=viewed_at,
            ),
        ]
        remake_show = _library_show(
            title="The Office", rating_key=301, guid="plex://show/new", year=2020
        )

        show_activity = provider.get_activity("2", library_items=[remake_show])

        assert show_activity
        assert find_watched_data(remake_show, show_activity) is None
        assert find_watched_data(remake_show, WatchActivityIndex(show_activity)) is None

        mock_plex_server.history.return_value = [
            _deleted_movie_history(title="Dune", year="2019", viewedAt=viewed_at),
        ]
        remake_movie = _library_movie(
            title="Dune", rating_key=51, guid="plex://movie/new", year=2020
        )

        movie_activity = provider.get_activity("1", library_items=[remake_movie])

        assert movie_activity
        assert find_watched_data(remake_movie, movie_activity) is None
        assert find_watched_data(remake_movie, WatchActivityIndex(movie_activity)) is None

    def test_metadata_less_history_guid_does_not_mark_nearby_remake_watched(
        self, provider, mock_plex_server
    ):
        """A leftover guid on deleted history must not keep the original title and year."""
        from app.media_cleaner import WatchActivityIndex, find_watched_data

        played = datetime(2025, 6, 1)
        viewed_at = str(int(played.timestamp()))
        mock_plex_server.history.return_value = [
            _deleted_episode_history(
                grandparentTitle="The Office",
                grandparentYear="2019",
                guid="plex://episode/old",
                grandparentGuid="plex://show/deleted",
                viewedAt=viewed_at,
            ),
        ]
        older_show = _library_show(
            title="The Office", rating_key=300, guid="plex://show/old", year=2019
        )
        remake_show = _library_show(
            title="The Office", rating_key=301, guid="plex://show/new", year=2020
        )

        show_activity = provider.get_activity(
            "2", library_items=[older_show, remake_show]
        )

        assert find_watched_data(older_show, show_activity) is not None
        assert find_watched_data(older_show, WatchActivityIndex(show_activity)) is not None
        assert find_watched_data(remake_show, show_activity) is None
        assert find_watched_data(remake_show, WatchActivityIndex(show_activity)) is None

        mock_plex_server.history.return_value = [
            _deleted_movie_history(
                title="Dune",
                year="2019",
                guid="plex://movie/oldplay",
                viewedAt=viewed_at,
            ),
        ]
        older_movie = _library_movie(
            title="Dune", rating_key=50, guid="plex://movie/old", year=2019
        )
        remake_movie = _library_movie(
            title="Dune", rating_key=51, guid="plex://movie/new", year=2020
        )

        movie_activity = provider.get_activity(
            "1", library_items=[older_movie, remake_movie]
        )

        assert find_watched_data(older_movie, movie_activity) is not None
        assert find_watched_data(older_movie, WatchActivityIndex(movie_activity)) is not None
        assert find_watched_data(remake_movie, movie_activity) is None
        assert find_watched_data(remake_movie, WatchActivityIndex(movie_activity)) is None

    def test_retained_guid_reattaches_renamed_library_item(
        self, provider, mock_plex_server
    ):
        """A leftover GUID still identifies a current item after its title changed."""
        from app.media_cleaner import WatchActivityIndex, find_watched_data

        played = datetime(2025, 6, 1)
        viewed_at = str(int(played.timestamp()))
        mock_plex_server.history.return_value = [
            _deleted_episode_history(
                grandparentTitle="Old Show Title",
                grandparentYear="2009",
                guid="plex://episode/old",
                grandparentGuid="plex://show/abc",
                viewedAt=viewed_at,
            ),
        ]
        renamed_show = _library_show(
            title="New Show Title", rating_key=300, guid="plex://show/abc", year=2009
        )
        remake_show = _library_show(
            title="Old Show Title", rating_key=301, guid="plex://show/remake", year=2009
        )

        show_activity = provider.get_activity(
            "2", library_items=[renamed_show, remake_show]
        )

        assert find_watched_data(renamed_show, show_activity) is not None
        assert find_watched_data(renamed_show, WatchActivityIndex(show_activity)) is not None
        assert find_watched_data(remake_show, show_activity) is None
        assert find_watched_data(remake_show, WatchActivityIndex(show_activity)) is None

        mock_plex_server.history.return_value = [
            _deleted_movie_history(
                title="Old Movie Title",
                year="2020",
                guid="plex://movie/abc",
                viewedAt=viewed_at,
            ),
        ]
        renamed_movie = _library_movie(
            title="New Movie Title", rating_key=77, guid="plex://movie/abc", year=2020
        )
        remake_movie = _library_movie(
            title="Old Movie Title", rating_key=78, guid="plex://movie/remake", year=2020
        )

        movie_activity = provider.get_activity(
            "1", library_items=[renamed_movie, remake_movie]
        )

        assert find_watched_data(renamed_movie, movie_activity) is not None
        assert find_watched_data(renamed_movie, WatchActivityIndex(movie_activity)) is not None
        assert find_watched_data(remake_movie, movie_activity) is None
        assert find_watched_data(remake_movie, WatchActivityIndex(movie_activity)) is None
