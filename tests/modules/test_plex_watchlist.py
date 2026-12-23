"""Plex watchlist fetching for the owner and readable friends."""

import json
from unittest.mock import MagicMock, patch

import pytest

from app.modules.plex_watchlist import PlexWatchlist, PlexWatchlistError


SERVER_ID = "server-1"


def _client():
    return PlexWatchlist("token", SERVER_ID)


def _users_xml(*users):
    return "<MediaContainer>" + "".join(users) + "</MediaContainer>"


def _user_xml(username, uuid="", user_id="2", title=None, home="0", server=SERVER_ID):
    """One /api/users entry with the fields Plex returns. It has no uuid."""
    thumb = f"https://plex.tv/users/{uuid}/avatar?c=1" if uuid else ""
    share = f'<Server machineIdentifier="{server}" pending="0"/>' if server else ""
    return (
        f'<User id="{user_id}" title="{title or username}" username="{username}" '
        f'home="{home}" restricted="{home}" thumb="{thumb}">{share}</User>'
    )


def _xml_response(text):
    response = _response(None, content_type="application/xml; charset=utf-8")
    response.text = text
    response.json.side_effect = lambda: json.loads(text)
    return response


def _response(payload, status=200, content_type="application/json"):
    response = MagicMock()
    response.status_code = status
    response.headers = {"Content-Type": content_type}
    response.json.return_value = payload
    response.text = ""
    response.raise_for_status = MagicMock()
    if status >= 400:
        response.raise_for_status.side_effect = Exception(f"HTTP {status}")
    return response


def _owner_item(title, media_type, guid, tmdb=None, tvdb=None, imdb=None, rating_key="abc"):
    guids = []
    if tmdb:
        guids.append({"id": f"tmdb://{tmdb}"})
    if tvdb:
        guids.append({"id": f"tvdb://{tvdb}"})
    if imdb:
        guids.append({"id": f"imdb://{imdb}"})
    return {
        "ratingKey": rating_key,
        "guid": guid,
        "type": media_type,
        "title": title,
        "Guid": guids,
    }


class FakePlexCloud:
    def __init__(self):
        self.owner = {"uuid": "owner-uuid", "username": "owner", "id": 1}
        self.owner_movies = [
            _owner_item("Owner Movie", "movie", "plex://movie/owner", tmdb=11, imdb="tt0011", rating_key="m1"),
        ]
        self.owner_shows = [
            _owner_item("Owner Show", "show", "plex://show/owner", tvdb=21, imdb="tt0021", rating_key="s1"),
        ]
        self.friends = [{"user": {"id": "friend-uuid", "username": "friend"}}]
        self.friend_nodes = [
            {"id": "fm1", "title": "Friend Movie", "type": "MOVIE", "guid": "plex://movie/friend"},
        ]
        self.friend_metadata = [
            _owner_item("Friend Movie", "movie", "plex://movie/friend", tmdb=12, imdb="tt0012", rating_key="fm1"),
        ]
        self.home_users = {"users": [{"uuid": "managed-uuid", "title": "Kid", "restricted": True}]}
        self.shared_users = _users_xml(
            _user_xml("friend", "friend-uuid"),
            _user_xml("guest", "guest-uuid", user_id="3", title="Guest"),
            _user_xml("", "managed-uuid", user_id="4", title="Kid", home="1"),
        )
        self.watchlist_requests = []
        self.fail_friend = False
        self.friend_watchlist_null = False
        self.owner_metadata = None
        self.friend_page_info = {"hasNextPage": False, "endCursor": None}
        self.enrichment_metadata = None

    def request(self, method, url, **kwargs):
        if url.endswith("/api/v2/user"):
            return _response(self.owner)
        if "/library/sections/watchlist/all" in url:
            items = self.owner_movies + self.owner_shows
            container = {
                "size": len(items),
                "totalSize": len(items),
                "Metadata": items,
            }
            if self.owner_metadata is not None:
                container = {"size": 0, "Metadata": self.owner_metadata}
            return _response({"MediaContainer": container})
        if url.endswith("/library/metadata/fm1") or "/library/metadata/" in url:
            metadata = self.friend_metadata if self.enrichment_metadata is None else self.enrichment_metadata
            return _response({
                "MediaContainer": {"Metadata": metadata}
            })
        if url.endswith("/api/v2/home/users"):
            return _response(self.home_users)
        if url.endswith("/api/users"):
            return _xml_response(self.shared_users)
        if url.endswith("/api"):
            query = (kwargs.get("json") or {}).get("query", "")
            if "allFriendsV2" in query:
                return _response({"data": {"allFriendsV2": self.friends}})
            self.watchlist_requests.append(kwargs["json"]["variables"]["user"]["id"])
            if self.fail_friend:
                return _response({"errors": [{"message": "unavailable"}]})
            if self.friend_watchlist_null:
                return _response({"data": {"userV2": {"watchlist": None}}})
            return _response({
                "data": {
                    "userV2": {
                        "watchlist": {
                            "nodes": self.friend_nodes,
                            "pageInfo": self.friend_page_info,
                        }
                    }
                }
            })
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def cloud():
    fake = FakePlexCloud()
    with patch("app.modules.plex_watchlist.requests.request", side_effect=fake.request):
        yield fake


def test_owner_and_friend_watchlists_are_combined(cloud):
    client = _client()

    movies = client.get_items("movie")
    shows = client.get_items("show")

    assert movies["tmdb"][11]["user"] == "owner"
    assert movies["tmdb"][12]["user"] == "friend"
    assert movies["guids"]["plex://movie/friend"]["title"] == "Friend Movie"
    assert shows["tvdb"][21]["user"] == "owner"


def test_results_are_cached_for_the_run(cloud):
    client = _client()
    with patch("app.modules.plex_watchlist.requests.request", side_effect=cloud.request) as request:
        client.get_items("movie")
        client.get_items("show")
        first_count = request.call_count
        client.get_items("movie")
        assert request.call_count == first_count


def test_missing_token_fails_closed():
    with pytest.raises(PlexWatchlistError, match="token"):
        PlexWatchlist(None, SERVER_ID).get_items("movie")


def test_friend_watchlist_error_fails_closed(cloud):
    cloud.fail_friend = True
    with pytest.raises(PlexWatchlistError, match="community API"):
        _client().get_items("movie")


def test_unavailable_friend_watchlist_fails_closed(cloud):
    cloud.friend_watchlist_null = True
    with pytest.raises(PlexWatchlistError, match="unavailable"):
        _client().get_items("movie")


def test_http_failure_fails_closed():
    def boom(*args, **kwargs):
        raise Exception("network down")

    with patch("app.modules.plex_watchlist.requests.request", side_effect=boom):
        with pytest.raises(PlexWatchlistError, match="Failed to fetch"):
            _client().get_items("movie")


def test_owner_pagination_collects_every_page():
    pages = {
        0: {
            "MediaContainer": {
                "size": 1,
                "totalSize": 2,
                "Metadata": [_owner_item("One", "movie", "plex://movie/1", tmdb=1, rating_key="1")],
            }
        },
        1: {
            "MediaContainer": {
                "size": 1,
                "totalSize": 2,
                "Metadata": [_owner_item("Two", "movie", "plex://movie/2", tmdb=2, rating_key="2")],
            }
        },
    }

    def request(method, url, **kwargs):
        if url.endswith("/api/v2/user"):
            return _response({"uuid": "owner-uuid", "username": "owner", "id": 1})
        if "/watchlist/all" in url:
            start = (kwargs.get("params") or {}).get("X-Plex-Container-Start", 0)
            return _response(pages[start])
        if url.endswith("/api"):
            return _response({"data": {"allFriendsV2": []}})
        if "/home/users" in url:
            return _response({"users": []})
        if url.endswith("/api/users"):
            return _xml_response(_users_xml())
        raise AssertionError(url)

    with patch("app.modules.plex_watchlist.requests.request", side_effect=request):
        movies = _client().get_items("movie")

    assert set(movies["tmdb"]) == {1, 2}


def test_uppercase_friend_watchlist_types_are_kept(cloud):
    cloud.friend_nodes = [
        {"id": "fm1", "title": "Friend Movie", "type": "MOVIE", "guid": "plex://movie/friend"},
        {"id": "fs1", "title": "Friend Show", "type": "SHOW", "guid": "plex://show/friend"},
    ]
    cloud.friend_metadata = [
        _owner_item("Friend Movie", "movie", "plex://movie/friend", tmdb=12, imdb="tt0012", rating_key="fm1"),
        _owner_item("Friend Show", "show", "plex://show/friend", tvdb=22, imdb="tt0022", rating_key="fs1"),
    ]

    client = _client()
    movies = client.get_items("movie")
    shows = client.get_items("show")

    assert movies["tmdb"][12]["user"] == "friend"
    assert shows["tvdb"][22]["user"] == "friend"


@pytest.mark.parametrize("metadata", [{}, False, "bad"])
def test_malformed_owner_metadata_fails_closed(cloud, metadata):
    cloud.owner_metadata = metadata
    with pytest.raises(PlexWatchlistError, match="malformed metadata"):
        _client().get_items("movie")


@pytest.mark.parametrize("metadata", [{}, False])
def test_malformed_enrichment_metadata_fails_closed(cloud, metadata):
    cloud.enrichment_metadata = metadata
    with pytest.raises(PlexWatchlistError, match="metadata"):
        _client().get_items("movie")


@pytest.mark.parametrize("page_info", [None, {}, {"endCursor": None}, {"hasNextPage": "no"}])
def test_missing_friend_pagination_fails_closed(cloud, page_info):
    cloud.friend_page_info = page_info
    with pytest.raises(PlexWatchlistError, match="pagination"):
        _client().get_items("movie")


def test_missing_server_id_fails_closed(cloud):
    with pytest.raises(PlexWatchlistError, match="server ID"):
        PlexWatchlist("token", None).get_items("movie")


@pytest.mark.parametrize(
    "users",
    [
        _users_xml(),
        _users_xml(_user_xml("friend", "friend-uuid", server=None)),
        _users_xml(_user_xml("friend", "friend-uuid", server="other-server")),
    ],
    ids=["not listed", "nothing shared", "other server shared"],
)
def test_friend_without_server_access_is_not_read(cloud, users):
    cloud.shared_users = users
    cloud.fail_friend = True

    movies = _client().get_items("movie")

    assert set(movies["tmdb"]) == {11}
    assert cloud.watchlist_requests == []


@pytest.mark.parametrize(
    "user",
    [
        _user_xml("Friend"),
        _user_xml("renamed", "friend-uuid"),
    ],
    ids=["username", "avatar uuid"],
)
def test_friend_with_server_access_matches_on_either_key(cloud, user):
    cloud.shared_users = _users_xml(user)

    assert 12 in _client().get_items("movie")["tmdb"]


@pytest.mark.parametrize("text", [
    "", "not xml", "<html/>", "{}", '{"User": [{"id": 2, "Server": "bad"}]}',
])
def test_unreadable_server_users_fail_closed(cloud, text):
    cloud.shared_users = text
    with pytest.raises(PlexWatchlistError, match="user list"):
        _client().get_items("movie")


def test_warning_lists_only_users_that_were_not_read(cloud):
    with patch("app.modules.plex_watchlist.logger.warning") as warning:
        _client().get_items("movie")

    warning.assert_called_once()
    unreadable = warning.call_args.args[0].split("Unreadable users: ")[1]
    assert unreadable == (
        "Kid (managed home user, no watchlist); "
        "Guest (shared user is not a Plex friend)"
    )
