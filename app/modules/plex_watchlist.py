# encoding: utf-8
"""Plex watchlist exclusions for the token owner and readable friend watchlists.

The owner's watchlist is read from Plex Discover. Friends' watchlists are read
through the Plex community GraphQL API, the same approach Watchlistarr and
Pulsarr use. Only friends the configured server is shared with count. Plex does
not give the owner token a reliable way to read every account that can see the
server:

- Managed / restricted Plex Home users have no Discover watchlist.
- Shared users who are not Plex friends cannot be queried.
- A friend whose watchlist is private can look the same as an empty watchlist.

A fetch error is raised as ``PlexWatchlistError`` so callers skip the library
instead of treating the watchlist as empty.
"""

import re
from xml.etree import ElementTree

import requests

from app import logger

DISCOVER_BASE = "https://discover.provider.plex.tv"
COMMUNITY_URL = "https://community.plex.tv/api"
PLEX_TV_BASE = "https://plex.tv"
PAGE_SIZE = 100
REQUEST_TIMEOUT = 30
MAX_PAGES = 10_000
METADATA_BATCH_SIZE = 50
AVATAR_UUID = re.compile(r"/users/([^/]+)/avatar")

FRIENDS_QUERY = """
query GetAllFriends {
  allFriendsV2 {
    user { id username }
  }
}
"""

WATCHLIST_QUERY = """
query GetWatchlist($user: UserInput!, $first: PaginationInt!, $after: String) {
  userV2(user: $user) {
    ... on User {
      watchlist(first: $first, after: $after) {
        nodes { id title type guid }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""


class PlexWatchlistError(Exception):
    """Raised when a configured Plex watchlist cannot be fetched.

    Treating a fetch failure as an empty list would silently disable the
    exclusion and allow deletion of items the user wanted protected, so
    callers must handle this error and fail safe instead.
    """


def empty_watchlist_index():
    """Index with no protected titles."""
    return {"tmdb": {}, "tvdb": {}, "imdb": {}, "guids": {}}


class PlexWatchlist:
    """Fetch watchlists the configured Plex token can read."""

    def __init__(self, token, server_id):
        self.token = token
        self.server_id = server_id
        self._index = None
        self._unread_users_logged = False

    def get_items(self, media_type):
        """Return the combined watchlist index for ``movie`` or ``show``."""
        if media_type not in ("movie", "show"):
            raise ValueError("Invalid media type. Expected 'movie' or 'show'.")
        if self._index is None:
            self._index = self._load_index()
        return self._index[media_type]

    def _load_index(self):
        if not self.token:
            raise PlexWatchlistError("Plex token is missing, so watchlists cannot be read")
        if not self.server_id:
            raise PlexWatchlistError(
                "Plex server ID is missing, so friends with access cannot be identified"
            )

        owner = self._fetch_owner()
        index = {"movie": empty_watchlist_index(), "show": empty_watchlist_index()}
        seen_users = set()

        owner_label = owner.get("username") or owner.get("title") or "owner"
        owner_items = self._fetch_owner_watchlist()
        self._add_items(index, owner_items, owner_label)
        if owner.get("uuid"):
            seen_users.add(owner["uuid"])
        logger.info(
            f"Loaded {len(owner_items)} titles from the Plex watchlist of {owner_label}"
        )

        server_users = self._fetch_server_users()
        server_user_keys = set().union(*(_user_keys(user) for user in server_users))
        all_friends = self._fetch_friends()
        friends = [
            friend for friend in all_friends if _user_keys(friend) & server_user_keys
        ]
        logger.info(
            f"{len(friends)} of {len(all_friends)} Plex friends have access to this server"
        )
        for friend in friends:
            user_id = friend["id"]
            if user_id in seen_users:
                continue
            seen_users.add(user_id)
            label = friend.get("username") or user_id
            friend_items = self._fetch_friend_watchlist(user_id, label)
            self._add_items(index, friend_items, label)
            logger.debug(
                f"Loaded {len(friend_items)} titles from the Plex watchlist of {label}"
            )

        self._log_unreadable_users(owner, seen_users, friends, server_users)
        movie_count = _index_size(index["movie"])
        show_count = _index_size(index["show"])
        logger.info(
            f"Plex watchlist exclusion covers {movie_count} movies and {show_count} shows "
            f"from {len(seen_users)} readable account(s)"
        )
        return index

    def _headers(self):
        return {
            "Accept": "application/json",
            "X-Plex-Token": self.token,
            "X-Plex-Product": "Deleterr",
            "X-Plex-Client-Identifier": "deleterr-watchlist",
        }

    def _request(self, method, url, **kwargs):
        try:
            response = requests.request(
                method,
                url,
                headers=self._headers(),
                timeout=REQUEST_TIMEOUT,
                # Plex cloud endpoints: always verify TLS, even when local
                # services are configured with ssl_verify: false.
                verify=True,
                **kwargs,
            )
            response.raise_for_status()
            return response
        except PlexWatchlistError:
            raise
        except Exception as e:
            raise PlexWatchlistError(f"Failed to fetch Plex watchlist data from {url}: {e}") from e

    def _fetch_owner(self):
        response = self._request("GET", f"{PLEX_TV_BASE}/api/v2/user")
        try:
            data = response.json()
        except ValueError as e:
            raise PlexWatchlistError("Plex account response was not JSON") from e
        if not isinstance(data, dict) or not (data.get("uuid") or data.get("username") or data.get("id")):
            raise PlexWatchlistError("Plex account response did not identify the token owner")
        return data

    def _fetch_owner_watchlist(self):
        items = []
        start = 0
        for _ in range(MAX_PAGES):
            response = self._request(
                "GET",
                f"{DISCOVER_BASE}/library/sections/watchlist/all",
                params={
                    "includeGuids": 1,
                    "X-Plex-Container-Start": start,
                    "X-Plex-Container-Size": PAGE_SIZE,
                },
            )
            container = _media_container(response)
            metadata = container.get("Metadata", [])
            if metadata is None:
                metadata = []
            if not isinstance(metadata, list):
                raise PlexWatchlistError("Owner watchlist response had malformed metadata")
            items.extend(metadata)
            total = container.get("totalSize")
            size = container.get("size", len(metadata))
            if not metadata:
                if isinstance(total, int) and start < total:
                    raise PlexWatchlistError(
                        "Owner watchlist pagination stopped before every title was returned"
                    )
                break
            start += size if isinstance(size, int) and size > 0 else len(metadata)
            if isinstance(total, int) and start >= total:
                break
            if not isinstance(total, int) and len(metadata) < PAGE_SIZE:
                break
        else:
            raise PlexWatchlistError("Owner watchlist pagination exceeded the page limit")
        return items

    def _fetch_friends(self):
        payload = self._graphql(FRIENDS_QUERY)
        friends = payload.get("allFriendsV2")
        if friends is None:
            raise PlexWatchlistError("Plex friends list was missing from the community API response")
        if not isinstance(friends, list):
            raise PlexWatchlistError("Plex friends list was malformed")
        parsed = []
        for entry in friends:
            user = (entry or {}).get("user") if isinstance(entry, dict) else None
            if not isinstance(user, dict) or not user.get("id"):
                raise PlexWatchlistError("Plex friends list contained a user without an id")
            parsed.append(user)
        return parsed

    def _fetch_friend_watchlist(self, user_id, label):
        items = []
        cursor = None
        seen_cursors = set()
        for _ in range(MAX_PAGES):
            payload = self._graphql(
                WATCHLIST_QUERY,
                {"user": {"id": user_id}, "first": PAGE_SIZE, "after": cursor},
            )
            user = payload.get("userV2")
            if not isinstance(user, dict):
                raise PlexWatchlistError(
                    f"Could not read the Plex watchlist of {label}. "
                    "The community API did not return that user"
                )
            watchlist = user.get("watchlist")
            if not isinstance(watchlist, dict):
                raise PlexWatchlistError(
                    f"Could not read the Plex watchlist of {label}. "
                    "The watchlist was unavailable"
                )
            nodes = watchlist.get("nodes")
            if not isinstance(nodes, list):
                raise PlexWatchlistError(
                    f"Plex watchlist of {label} was malformed"
                )
            items.extend(nodes)
            page_info = watchlist.get("pageInfo")
            if not isinstance(page_info, dict) or not isinstance(page_info.get("hasNextPage"), bool):
                raise PlexWatchlistError(
                    f"Plex watchlist of {label} was missing pagination data"
                )
            if not page_info["hasNextPage"]:
                break
            cursor = page_info.get("endCursor")
            if not cursor or cursor in seen_cursors:
                raise PlexWatchlistError(
                    f"Plex watchlist pagination for {label} did not advance"
                )
            seen_cursors.add(cursor)
        else:
            raise PlexWatchlistError(
                f"Plex watchlist pagination for {label} exceeded the page limit"
            )
        return self._enrich_items(items, label)

    def _enrich_items(self, items, label):
        """Fill in external IDs when GraphQL only returned a Plex guid."""
        missing_ids = []
        for item in items:
            if not isinstance(item, dict):
                raise PlexWatchlistError(f"Plex watchlist of {label} contained a malformed title")
            if _external_ids(item) == (None, None, None) and item.get("id"):
                missing_ids.append(str(item["id"]))
        if not missing_ids:
            return items

        metadata_by_id = {}
        for offset in range(0, len(missing_ids), METADATA_BATCH_SIZE):
            batch = missing_ids[offset:offset + METADATA_BATCH_SIZE]
            response = self._request(
                "GET",
                f"{DISCOVER_BASE}/library/metadata/{','.join(batch)}",
                params={"includeGuids": 1},
            )
            container = _media_container(response)
            metadata = container.get("Metadata", [])
            if metadata is None:
                metadata = []
            if not isinstance(metadata, list):
                raise PlexWatchlistError(
                    f"Could not load Plex metadata for watchlist titles of {label}"
                )
            for entry in metadata:
                if isinstance(entry, dict):
                    key = str(entry.get("ratingKey") or entry.get("id") or "")
                    if key:
                        metadata_by_id[key] = entry
                    guid = entry.get("guid")
                    if guid:
                        metadata_by_id[str(guid)] = entry

        enriched = []
        for item in items:
            extra = metadata_by_id.get(str(item.get("id"))) or metadata_by_id.get(str(item.get("guid") or ""))
            if extra:
                merged = dict(extra)
                merged.update({k: v for k, v in item.items() if v})
                if extra.get("Guid"):
                    merged["Guid"] = extra["Guid"]
                if extra.get("guid") and not merged.get("guid"):
                    merged["guid"] = extra["guid"]
                enriched.append(merged)
            else:
                if _external_ids(item) == (None, None, None) and not item.get("guid"):
                    raise PlexWatchlistError(
                        f"Could not identify watchlist title '{item.get('title', 'unknown')}' "
                        f"for {label}"
                    )
                enriched.append(item)
        return enriched

    def _graphql(self, query, variables=None):
        body = {"query": query}
        if variables is not None:
            body["variables"] = variables
        response = self._request("POST", COMMUNITY_URL, json=body)
        try:
            payload = response.json()
        except ValueError as e:
            raise PlexWatchlistError("Plex community API response was not JSON") from e
        if not isinstance(payload, dict):
            raise PlexWatchlistError("Plex community API response was malformed")
        errors = payload.get("errors")
        if errors:
            raise PlexWatchlistError(f"Plex community API returned an error: {errors}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise PlexWatchlistError("Plex community API response had no data")
        return data

    def _log_unreadable_users(self, owner, seen_users, friends, server_users):
        if self._unread_users_logged:
            return
        self._unread_users_logged = True
        unread = []
        try:
            for user in self._list_home_users():
                uuid = user.get("uuid")
                restricted = user.get("restricted")
                name = user.get("title") or user.get("username") or uuid or "home user"
                if restricted:
                    unread.append(f"{name} (managed home user, no watchlist)")
                elif uuid and uuid not in seen_users:
                    unread.append(f"{name} (home user is not a Plex friend)")
        except PlexWatchlistError as e:
            logger.warning(
                f"Could not list every Plex user while checking watchlists: {e}. "
                "Readable owner and friend watchlists are still used."
            )
        owner_id = str(owner.get("id") or "")
        friend_keys = set().union(*(_user_keys(friend) for friend in friends))
        for user in server_users:
            user_id = str(user.get("id") or "")
            if user_id and user_id == owner_id:
                continue
            # Home users are covered by the home user list above.
            if str(user.get("home")) == "1" or _user_keys(user) & friend_keys:
                continue
            name = user.get("title") or user.get("username") or "shared user"
            unread.append(f"{name} (shared user is not a Plex friend)")
        if unread:
            logger.warning(
                "Plex watchlist exclusion cannot read every server user. "
                "Protected titles come from the token owner and Plex friends "
                "whose watchlists are visible. Unreadable users: "
                + "; ".join(unread)
            )

    def _list_home_users(self):
        response = self._request("GET", f"{PLEX_TV_BASE}/api/v2/home/users")
        return _parse_user_list(response, "users")

    def _fetch_server_users(self):
        """Return the users the configured server is shared with."""
        response = self._request("GET", f"{PLEX_TV_BASE}/api/users")
        users = []
        for user in _parse_user_list(response, "User"):
            servers = user.get("Server") or []
            if not isinstance(servers, list) or not all(isinstance(s, dict) for s in servers):
                raise PlexWatchlistError("Plex user list response was malformed")
            if any(server.get("machineIdentifier") == self.server_id for server in servers):
                users.append(user)
        return users

    def _add_items(self, index, items, user_label):
        for item in items:
            if not isinstance(item, dict):
                raise PlexWatchlistError(
                    f"Plex watchlist of {user_label} contained a malformed title"
                )
            media_type = str(item.get("type") or "").strip().lower()
            if media_type not in ("movie", "show"):
                continue
            tmdb_id, tvdb_id, imdb_id = _external_ids(item)
            guid = item.get("guid")
            bucket = index[media_type]
            record = {"user": user_label, "title": item.get("title")}
            if tmdb_id is not None:
                bucket["tmdb"][tmdb_id] = record
            if tvdb_id is not None:
                bucket["tvdb"][tvdb_id] = record
            if imdb_id:
                bucket["imdb"][imdb_id] = record
            if guid:
                bucket["guids"][str(guid)] = record
            if tmdb_id is None and tvdb_id is None and not imdb_id and not guid:
                raise PlexWatchlistError(
                    f"Could not identify watchlist title '{item.get('title', 'unknown')}' "
                    f"for {user_label}"
                )


def _user_keys(user):
    """Return the keys that identify one account in both Plex user APIs.

    /api/users has no UUID field, but the avatar URL contains it.
    """
    keys = set()
    avatar = AVATAR_UUID.search(user.get("thumb") or "")
    uuid = avatar.group(1) if avatar else user.get("id")
    if uuid:
        keys.add(("uuid", str(uuid).lower()))
    username = (user.get("username") or "").strip().lower()
    if username:
        keys.add(("username", username))
    return keys


def _index_size(bucket):
    return max(
        len(bucket["guids"]),
        len(bucket["tmdb"]),
        len(bucket["imdb"]),
        len(bucket["tvdb"]),
        0,
    )


def _media_container(response):
    try:
        payload = response.json()
    except ValueError as e:
        raise PlexWatchlistError("Plex Discover response was not JSON") from e
    container = payload.get("MediaContainer") if isinstance(payload, dict) else None
    if not isinstance(container, dict):
        raise PlexWatchlistError("Plex Discover response had no MediaContainer")
    return container


def _parse_user_list(response, key):
    content_type = (response.headers.get("Content-Type") or "").lower()
    text = response.text or ""
    if "json" in content_type or text.lstrip().startswith("{") or text.lstrip().startswith("["):
        try:
            payload = response.json()
        except ValueError as e:
            raise PlexWatchlistError("Plex user list response was not JSON") from e
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            if not {key, "users", "User"} & payload.keys():
                raise PlexWatchlistError("Plex user list response was malformed")
            users = payload.get(key) or payload.get("users") or payload.get("User") or []
            if isinstance(users, dict):
                users = [users]
            if not isinstance(users, list):
                raise PlexWatchlistError("Plex user list response was malformed")
            return [item for item in users if isinstance(item, dict)]
        raise PlexWatchlistError("Plex user list response was malformed")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as e:
        raise PlexWatchlistError("Plex user list response was not valid XML") from e
    if root.tag != "MediaContainer":
        raise PlexWatchlistError("Plex user list response was malformed")
    users = []
    for node in list(root):
        user = dict(node.attrib)
        user["Server"] = [dict(server.attrib) for server in node.findall("Server")]
        users.append(user)
    return users


def provider_ids_from_guid(value):
    """Return TMDB, TVDB, and IMDb IDs parsed from one Plex GUID string."""
    text = str(value or "")
    return (
        _guid_int(text, ("tmdb://", "com.plexapp.agents.themoviedb://")),
        _guid_int(text, ("tvdb://", "com.plexapp.agents.thetvdb://")),
        _guid_text(text, ("imdb://", "com.plexapp.agents.imdb://")),
    )


def _external_ids(item):
    tmdb_id = tvdb_id = None
    imdb_id = None
    guids = item.get("Guid") or item.get("guids") or []
    if isinstance(guids, dict):
        guids = [guids]
    values = []
    if isinstance(guids, list):
        for guid in guids:
            if isinstance(guid, dict):
                values.append(str(guid.get("id") or ""))
            else:
                values.append(str(guid))
    if item.get("guid"):
        values.append(str(item["guid"]))
    for value in values:
        parsed_tmdb, parsed_tvdb, parsed_imdb = provider_ids_from_guid(value)
        tmdb_id = tmdb_id or parsed_tmdb
        tvdb_id = tvdb_id or parsed_tvdb
        imdb_id = imdb_id or parsed_imdb
    return tmdb_id, tvdb_id, imdb_id


def _guid_int(value, prefixes):
    for prefix in prefixes:
        if value.startswith(prefix):
            raw = value[len(prefix):].split("/")[0].split("?")[0]
            try:
                return int(raw)
            except ValueError:
                return None
    return None


def _guid_text(value, prefixes):
    for prefix in prefixes:
        if value.startswith(prefix):
            raw = value[len(prefix):].split("/")[0].split("?")[0].strip().lower()
            return raw or None
    return None
