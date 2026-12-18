"""IMDb list exclusions via IMDb's GraphQL API (Kometa-style).

Fetches public list items through https://api.graphql.imdb.com/ using the
persisted ``TitleListMainPage`` query. The query hash is loaded from
Kometa's IMDb-Hash repo (same source Kometa uses) so it stays current when
IMDb rotates hashes, with a known-good fallback if that fetch fails.
"""

import re
from urllib.parse import urlparse

import requests

from app import logger

GRAPHQL_URL = "https://api.graphql.imdb.com/"
LIST_HASH_URL = (
    "https://raw.githubusercontent.com/Kometa-Team/IMDb-Hash/master/LIST_HASH"
)
# Known-good TitleListMainPage hash (Kometa IMDb-Hash); used if LIST_HASH_URL fails.
FALLBACK_LIST_HASH = (
    "dc98c1b896ffcb97e619b888d27721ff40fea6985fd022bca920615ed744ee0b"
)
PAGE_SIZE = 100
DEFAULT_MAX_ITEMS = 1000
REQUEST_TIMEOUT = 30
# Hard ceiling so a broken hasNextPage=true loop cannot run forever.
MAX_PAGES = 10_000

# Bare list id, or an imdb.com URL whose path is exactly /list/ls….
_BARE_LIST_ID = re.compile(r"^ls\d+$", re.IGNORECASE)
_IMDB_LIST_PATH = re.compile(r"^/list/(ls\d+)/?$", re.IGNORECASE)
_IMDB_LIST_HOSTS = frozenset({"imdb.com", "www.imdb.com", "m.imdb.com"})
_TITLE_ID = re.compile(r"(tt)?\d+")


class ImdbError(Exception):
    """Raised when a configured IMDb list cannot be fetched.

    Treating a fetch failure as an empty list would silently disable the
    exclusion and allow deletion of items the user wanted protected, so
    callers must handle this error and fail safe instead.
    """


class Imdb:
    def __init__(self, ssl_verify=True):
        self.ssl_verify = ssl_verify
        self._list_hash = None

    @property
    def list_hash(self):
        if self._list_hash is None:
            self._list_hash = self._load_list_hash()
        return self._list_hash

    def _load_list_hash(self):
        try:
            response = requests.get(
                LIST_HASH_URL,
                timeout=REQUEST_TIMEOUT,
                # Public GitHub endpoint: always verify TLS, even when local
                # services are configured with ssl_verify: false.
                verify=True,
            )
            response.raise_for_status()
            hash_value = response.text.strip()
            if re.fullmatch(r"[0-9a-fA-F]{64}", hash_value):
                return hash_value
            logger.warning(
                "IMDb list hash from Kometa IMDb-Hash looked invalid; "
                "using built-in fallback"
            )
        except Exception as e:
            logger.warning(
                f"Could not fetch IMDb list hash from Kometa IMDb-Hash "
                f"({type(e).__name__}: {e}); using built-in fallback"
            )
        return FALLBACK_LIST_HASH

    def get_all_items_for_url(self, media_type, imdb_config):
        if media_type not in ["movie", "show"]:
            raise ValueError("Invalid media type. Expected 'movie' or 'show'.")

        items = {}
        max_items_per_list = imdb_config.get("max_items_per_list", DEFAULT_MAX_ITEMS)
        if (
            isinstance(max_items_per_list, bool)
            or not isinstance(max_items_per_list, int)
            or max_items_per_list <= 0
        ):
            raise ImdbError(
                f"IMDb max_items_per_list must be a positive integer, "
                f"got {max_items_per_list!r}"
            )
        for entry in imdb_config.get("lists", []):
            list_id = extract_list_id(entry)
            if not list_id:
                raise ImdbError(
                    f"Could not extract IMDb list id from: {entry}"
                )
            list_items = self._fetch_list_items(list_id, max_items_per_list)
            _process_imdb_item_list(items, list_items, entry)
        return items

    def _fetch_list_items(self, list_id, max_items_per_list):
        """Fetch IMDb title ids from a public list, following pagination.

        Continues until ``max_items_per_list`` unique titles are reached or
        the API reports the end of the list. Malformed pages and stuck
        pagination raise ``ImdbError`` so callers fail closed instead of
        treating a partial fetch as a complete exclusion set.

        Legitimate duplicate titles within a list are kept as a single
        exclusion entry. Completeness against ``total`` uses the number of
        edges received (including duplicates), because IMDb's total counts
        list entries rather than unique titles. The first page's ``total``
        is kept; a later page that reports a different total fails closed.
        Stopping at ``max_items_per_list`` is valid when that total stays
        consistent and the list continues past the cap. A terminal page is
        checked for completeness before the cap, so a short final page
        cannot succeed just because the unique-title cap was reached.
        """
        all_ids = []
        seen_ids = set()
        seen_cursors = set()
        fetched_edges = 0
        expected_total = None
        after = None

        try:
            for page in range(MAX_PAGES):
                remaining = max_items_per_list - len(all_ids)
                if remaining <= 0:
                    break

                first = min(PAGE_SIZE, remaining)
                payload = self._graphql_payload(list_id, first, after)
                response_json = self._graph_request(payload)
                self._raise_for_graphql_errors(response_json, list_id)

                edges, page_info, total = self._parse_list_page(
                    response_json, list_id
                )
                expected_total = self._require_stable_total(
                    expected_total, total, list_id
                )
                page_ids = self._extract_page_ids(edges, list_id)
                fetched_edges += len(page_ids)
                # Deduplicate within the page first so duplicates cannot inflate
                # the unique-title count toward the cap. In-page duplicates of a
                # new title still count as one unique exclusion.
                unique_page_ids = list(dict.fromkeys(page_ids))

                new_ids = [
                    imdb_id
                    for imdb_id in unique_page_ids
                    if imdb_id not in seen_ids
                ]
                # Duplicate titles across pages are allowed (real lists include
                # them). Stuck pagination is detected via repeated endCursor.
                all_ids.extend(new_ids)
                seen_ids.update(new_ids)

                has_next = page_info["hasNextPage"]
                end_cursor = page_info.get("endCursor")
                self._reject_repeated_cursor(seen_cursors, end_cursor, list_id)
                self._reject_excess_edges(
                    list_id, fetched_edges, expected_total
                )

                if not has_next:
                    self._reject_incomplete_terminal(
                        list_id, fetched_edges, expected_total, len(all_ids)
                    )
                    break
                if len(all_ids) >= max_items_per_list:
                    break
                # hasNextPage is true: do not trust total alone to end the
                # fetch (e.g. total=0 with hasNextPage=true).
                if not end_cursor or not unique_page_ids:
                    raise ImdbError(
                        f"IMDb list '{list_id}' pagination incomplete: "
                        f"hasNextPage is true but "
                        f"{'endCursor' if not end_cursor else 'title ids'} "
                        f"missing before reaching max_items_per_list "
                        f"({len(all_ids)} of {max_items_per_list})"
                    )

                after = end_cursor
                logger.debug(
                    f"IMDb list {list_id}: fetched page {page + 1}, "
                    f"{len(all_ids)} unique ids ({fetched_edges} edges) so far"
                )
            else:
                raise ImdbError(
                    f"IMDb list '{list_id}' exceeded {MAX_PAGES} pages "
                    f"without reaching the end or max_items_per_list"
                )

        except ImdbError:
            raise
        except Exception as e:
            logger.error(f"Failed to fetch IMDb list items for {list_id}")
            logger.debug(f"Error: {e}")
            # Never return a partial page set as if it were the full list -
            # the caller would treat it as complete and delete unprotected items
            raise ImdbError(
                f"Failed to fetch IMDb list '{list_id}': "
                f"{type(e).__name__}: {e}"
            ) from e

        return all_ids[:max_items_per_list]

    @staticmethod
    def _require_stable_total(expected_total, total, list_id):
        """Keep the first page's total and reject a later page that changes it."""
        if expected_total is None:
            return total
        if total != expected_total:
            raise ImdbError(
                f"IMDb list '{list_id}' returned inconsistent pagination "
                f"(total changed from {expected_total} to {total})"
            )
        return expected_total

    @staticmethod
    def _reject_repeated_cursor(seen_cursors, end_cursor, list_id):
        """Reject a repeated nonempty cursor, including on the terminal page."""
        if not end_cursor:
            return
        if end_cursor in seen_cursors:
            raise ImdbError(
                f"IMDb list '{list_id}' pagination stuck: "
                f"repeated endCursor {end_cursor!r}"
            )
        seen_cursors.add(end_cursor)

    @staticmethod
    def _reject_excess_edges(list_id, fetched_edges, total):
        """More edges than ``total`` is contradictory, even with a next page."""
        if fetched_edges > total:
            raise ImdbError(
                f"IMDb list '{list_id}' returned contradictory pagination "
                f"(fetched {fetched_edges} list entries but total is {total})"
            )

    @staticmethod
    def _reject_incomplete_terminal(list_id, fetched_edges, total, unique_count):
        """A terminal page must account for the full reported total."""
        if fetched_edges < total:
            raise ImdbError(
                f"IMDb list '{list_id}' incomplete: "
                f"fetched {fetched_edges} of {total} list entries "
                f"({unique_count} unique titles) "
                f"but hasNextPage is false"
            )

    @staticmethod
    def _extract_page_ids(edges, list_id):
        """Require every edge to carry a usable title id."""
        page_ids = []
        for index, edge in enumerate(edges):
            if not isinstance(edge, dict):
                raise ImdbError(
                    f"IMDb list '{list_id}' returned a malformed edge "
                    f"at index {index}"
                )
            list_item = edge.get("listItem")
            if not isinstance(list_item, dict):
                raise ImdbError(
                    f"IMDb list '{list_id}' returned a malformed edge "
                    f"at index {index} (missing listItem)"
                )
            imdb_id = list_item.get("id")
            if not isinstance(imdb_id, str):
                raise ImdbError(
                    f"IMDb list '{list_id}' returned a malformed edge "
                    f"at index {index} (missing title id)"
                )
            imdb_id = imdb_id.strip().lower()
            if not imdb_id or not _TITLE_ID.fullmatch(imdb_id):
                raise ImdbError(
                    f"IMDb list '{list_id}' returned a malformed edge "
                    f"at index {index} (invalid title id)"
                )
            # Normalize before dedupe and the cap so "123" and "tt123" are one title.
            page_ids.append(_normalize_imdb_id(imdb_id))
        return page_ids

    @staticmethod
    def _parse_list_page(response_json, list_id):
        """Validate one GraphQL list page and return edges, pageInfo, total.

        A missing or null connection, edges, pageInfo, or total is an error.
        ``total`` must be a non-negative integer on every page, including 0
        for an explicitly empty list.
        """
        data = response_json.get("data")
        if not isinstance(data, dict):
            raise ImdbError(
                f"IMDb list '{list_id}' returned malformed data "
                "(expected a data object)"
            )

        list_data = data.get("list")
        if not isinstance(list_data, dict):
            raise ImdbError(
                f"IMDb list '{list_id}' returned no list data "
                "(missing or inaccessible)"
            )

        search = list_data.get("titleListItemSearch")
        if not isinstance(search, dict):
            raise ImdbError(
                f"IMDb list '{list_id}' returned malformed list connection "
                "(missing titleListItemSearch)"
            )

        if "edges" not in search:
            raise ImdbError(
                f"IMDb list '{list_id}' returned malformed list connection "
                "(missing edges)"
            )
        edges = search["edges"]
        if not isinstance(edges, list):
            raise ImdbError(
                f"IMDb list '{list_id}' returned malformed list connection "
                "(edges must be a list)"
            )

        page_info = search.get("pageInfo")
        if not isinstance(page_info, dict):
            raise ImdbError(
                f"IMDb list '{list_id}' returned malformed pagination "
                "(missing pageInfo)"
            )
        if "hasNextPage" not in page_info:
            raise ImdbError(
                f"IMDb list '{list_id}' returned malformed pagination "
                "(missing hasNextPage)"
            )
        has_next = page_info["hasNextPage"]
        if not isinstance(has_next, bool):
            raise ImdbError(
                f"IMDb list '{list_id}' returned malformed pagination "
                "(hasNextPage must be a boolean)"
            )

        total = _require_non_negative_total(search, list_id)
        return edges, page_info, total

    def _graphql_payload(self, list_id, first, after=None):
        variables = {
            "locale": "en-US",
            "first": first,
            "lsConst": list_id,
            "isInPace": False,
            "sort": {"by": "LIST_ORDER", "order": "ASC"},
        }
        if after:
            variables["after"] = after
        return {
            "operationName": "TitleListMainPage",
            "variables": variables,
            "extensions": {
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": self.list_hash,
                }
            },
        }

    def _graph_request(self, payload):
        response = requests.post(
            GRAPHQL_URL,
            headers={
                "content-type": "application/json",
                "x-imdb-client-name": "imdb-web-next",
            },
            json=payload,
            timeout=REQUEST_TIMEOUT,
            # Public IMDb endpoint: always verify TLS, even when local
            # services are configured with ssl_verify: false.
            verify=True,
        )
        if response.status_code >= 400:
            raise ImdbError(
                f"IMDb GraphQL request failed with HTTP {response.status_code}"
            )
        try:
            return response.json()
        except ValueError as e:
            raise ImdbError(
                "IMDb GraphQL request returned a non-JSON response"
            ) from e

    @staticmethod
    def _raise_for_graphql_errors(response_json, list_id):
        errors = response_json.get("errors")
        if not errors:
            return
        code = (
            (errors[0].get("extensions") or {}).get("code")
            if isinstance(errors[0], dict)
            else None
        )
        message = errors[0].get("message", "unknown error") if isinstance(errors[0], dict) else str(errors[0])
        if code == "RESOURCE_NOT_FOUND":
            raise ImdbError(f"IMDb list '{list_id}' does not exist")
        if code == "FORBIDDEN":
            raise ImdbError(
                f"IMDb list '{list_id}' is private and cannot be accessed"
            )
        raise ImdbError(f"IMDb GraphQL error for list '{list_id}': {message}")


def _require_non_negative_total(search, list_id):
    """Require ``total`` on every page, including 0 for an empty list.

    ``bool`` is a subclass of ``int``, so True/False are rejected explicitly.
    A missing or null total must not skip the completeness check.
    """
    if "total" not in search:
        raise ImdbError(
            f"IMDb list '{list_id}' returned malformed pagination "
            "(missing total)"
        )
    total = search["total"]
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        raise ImdbError(
            f"IMDb list '{list_id}' returned malformed pagination "
            "(total must be a non-negative integer)"
        )
    return total


def extract_list_id(value):
    """Extract an IMDb list id (ls…) from a bare id or imdb.com list URL.

    Accepts only:
      - a bare id matching ``^ls\\d+$`` (case-insensitive)
      - an http(s) URL whose host is ``imdb.com``, ``www.imdb.com``, or
        ``m.imdb.com`` and whose path is exactly ``/list/ls…`` (optional
        trailing slash). Query strings and fragments that IMDb URLs
        normally carry are fine. Scheme-less URLs are rejected.

    Rejects path suffixes (``…/ls006405458extra``), embedded URLs, lookalike
    hosts, and prefixed junk before a real IMDb URL.
    """
    if value is None:
        return None
    text = str(value).strip()
    if _BARE_LIST_ID.fullmatch(text):
        return text.lower()

    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower()
    if host not in _IMDB_LIST_HOSTS:
        return None
    match = _IMDB_LIST_PATH.fullmatch(parsed.path or "")
    if not match:
        return None
    return match.group(1).lower()


def _process_imdb_item_list(items, list_items, source):
    """Index IMDb list items by normalized imdb id (tt…)."""
    for imdb_id in list_items:
        normalized = _normalize_imdb_id(imdb_id)
        if not normalized:
            continue
        items[normalized] = {"imdb": {"id": normalized}, "list": source}


def _normalize_imdb_id(imdb_id):
    if not imdb_id:
        return None
    text = str(imdb_id).strip().lower()
    if text.startswith("tt"):
        return text
    if text.isdigit():
        return f"tt{text}"
    return text
