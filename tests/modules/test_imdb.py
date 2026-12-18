from unittest.mock import MagicMock, patch

import pytest
import requests

from app.modules.imdb import (
    FALLBACK_LIST_HASH,
    Imdb,
    ImdbError,
    _process_imdb_item_list,
    extract_list_id,
)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("https://www.imdb.com/list/ls006405458/", "ls006405458"),
        ("https://imdb.com/list/ls006405458", "ls006405458"),
        ("http://www.imdb.com/list/ls000000001/?ref_=ttls_li_i", "ls000000001"),
        ("ls006405458", "ls006405458"),
        ("LS006405458", "ls006405458"),
        ("https://www.imdb.com/title/tt0137523/", None),
        ("https://mdblist.com/lists/user/list", None),
        ("not-a-list", None),
        ("", None),
        (None, None),
    ],
)
def test_extract_list_id(value, expected):
    assert extract_list_id(value) == expected


@pytest.mark.parametrize("media_type", ["movie", "show"])
def test_get_all_items_for_url_valid_types(media_type):
    imdb = Imdb()
    imdb._fetch_list_items = MagicMock(return_value=["tt0137523", "tt0111161"])

    config = {
        "max_items_per_list": 100,
        "lists": ["https://www.imdb.com/list/ls006405458/"],
    }

    result = imdb.get_all_items_for_url(media_type, config)

    imdb._fetch_list_items.assert_called_once_with("ls006405458", 100)
    assert "tt0137523" in result
    assert "tt0111161" in result
    assert result["tt0137523"]["list"] == config["lists"][0]


def test_get_all_items_for_url_accepts_bare_list_id():
    imdb = Imdb()
    imdb._fetch_list_items = MagicMock(return_value=["tt0000001"])

    result = imdb.get_all_items_for_url(
        "movie", {"lists": ["ls006405458"], "max_items_per_list": 50}
    )

    imdb._fetch_list_items.assert_called_once_with("ls006405458", 50)
    assert "tt0000001" in result


def test_get_all_items_for_url_invalid_type():
    imdb = Imdb()
    with pytest.raises(ValueError, match="Invalid media type"):
        imdb.get_all_items_for_url("invalid", {"lists": []})


def test_get_all_items_for_url_invalid_entry_raises():
    imdb = Imdb()
    with pytest.raises(ImdbError, match="Could not extract"):
        imdb.get_all_items_for_url("movie", {"lists": ["https://example.com/not-imdb"]})


def _graphql_page(ids, *, has_next=False, end_cursor=None, total=None):
    return {
        "data": {
            "list": {
                "titleListItemSearch": {
                    "total": total if total is not None else len(ids),
                    "pageInfo": {
                        "hasNextPage": has_next,
                        "endCursor": end_cursor,
                    },
                    "edges": [{"listItem": {"id": i}} for i in ids],
                }
            }
        }
    }


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_list_items_pagination(mock_hash, mock_post):
    imdb = Imdb()

    first = MagicMock()
    first.status_code = 200
    first.json.return_value = _graphql_page(
        [f"tt{i:07d}" for i in range(100)],
        has_next=True,
        end_cursor="cursor-1",
        total=150,
    )

    second = MagicMock()
    second.status_code = 200
    second.json.return_value = _graphql_page(
        [f"tt{i:07d}" for i in range(100, 150)],
        has_next=False,
        end_cursor="cursor-2",
        total=150,
    )

    mock_post.side_effect = [first, second]

    result = imdb._fetch_list_items("ls006405458", 1000)

    assert len(result) == 150
    assert mock_post.call_count == 2
    first_vars = mock_post.call_args_list[0][1]["json"]["variables"]
    assert first_vars["first"] == 100
    assert "after" not in first_vars
    second_vars = mock_post.call_args_list[1][1]["json"]["variables"]
    assert second_vars["after"] == "cursor-1"


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_list_items_respects_max_items(mock_hash, mock_post):
    imdb = Imdb()

    response = MagicMock()
    response.status_code = 200
    response.json.return_value = _graphql_page(
        [f"tt{i:07d}" for i in range(100)],
        has_next=True,
        end_cursor="cursor-1",
        total=500,
    )
    mock_post.return_value = response

    result = imdb._fetch_list_items("ls006405458", 50)

    assert len(result) == 50
    assert mock_post.call_count == 1
    assert mock_post.call_args[1]["json"]["variables"]["first"] == 50


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_list_items_http_error_raises(mock_hash, mock_post):
    imdb = Imdb()
    response = MagicMock()
    response.status_code = 403
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="HTTP 403"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_list_items_connection_error_raises(mock_hash, mock_post):
    imdb = Imdb()
    mock_post.side_effect = requests.exceptions.ConnectionError("down")

    with pytest.raises(ImdbError, match="Failed to fetch"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_list_items_private_list_raises(mock_hash, mock_post):
    imdb = Imdb()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "errors": [
            {
                "message": "Forbidden",
                "extensions": {"code": "FORBIDDEN"},
            }
        ]
    }
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="private"):
        imdb._fetch_list_items("ls999999999", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_list_items_missing_list_raises(mock_hash, mock_post):
    imdb = Imdb()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "errors": [
            {
                "message": "Not found",
                "extensions": {"code": "RESOURCE_NOT_FOUND"},
            }
        ]
    }
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="does not exist"):
        imdb._fetch_list_items("ls000000000", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_list_items_empty_list_ok(mock_hash, mock_post):
    imdb = Imdb()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = _graphql_page([], has_next=False, total=0)
    mock_post.return_value = response

    assert imdb._fetch_list_items("ls006405458", 100) == []


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_list_items_partial_page_failure_raises(mock_hash, mock_post):
    """A mid-pagination failure must not return a partial set as complete."""
    imdb = Imdb()

    first = MagicMock()
    first.status_code = 200
    first.json.return_value = _graphql_page(
        [f"tt{i:07d}" for i in range(100)],
        has_next=True,
        end_cursor="cursor-1",
        total=200,
    )
    mock_post.side_effect = [first, requests.exceptions.Timeout("timed out")]

    with pytest.raises(ImdbError, match="Failed to fetch"):
        imdb._fetch_list_items("ls006405458", 1000)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_continues_past_assumed_page_fullness(mock_hash, mock_post):
    """Pagination must follow the cursor until the item cap, not a page budget.

    With max_items_per_list=150 and 50-id pages, a budget of ceil(150/100)=2
    would stop early and leave 50 titles unprotected.
    """
    imdb = Imdb()
    pages = []
    for start in (0, 50, 100):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = _graphql_page(
            [f"tt{i:07d}" for i in range(start, start + 50)],
            has_next=start < 100,
            end_cursor=f"cursor-{start}" if start < 100 else None,
            total=150,
        )
        pages.append(response)
    mock_post.side_effect = pages

    result = imdb._fetch_list_items("ls006405458", 150)

    assert len(result) == 150
    assert mock_post.call_count == 3


@pytest.mark.parametrize(
    "payload",
    [
        {"data": {"list": {}}},
        {"data": {"list": {"titleListItemSearch": None}}},
        {
            "data": {
                "list": {
                    "titleListItemSearch": {
                        "total": 0,
                        "pageInfo": {"hasNextPage": False},
                    }
                }
            }
        },
        {
            "data": {
                "list": {
                    "titleListItemSearch": {
                        "total": 0,
                        "edges": [],
                    }
                }
            }
        },
        {
            "data": {
                "list": {
                    "titleListItemSearch": {
                        "total": 0,
                        "edges": [],
                        "pageInfo": {},
                    }
                }
            }
        },
    ],
    ids=[
        "empty-list-object",
        "null-connection",
        "missing-edges",
        "missing-pageInfo",
        "missing-hasNextPage",
    ],
)
@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_malformed_list_response_raises(mock_hash, mock_post, payload):
    """Malformed successful HTTP bodies must not look like an empty list."""
    imdb = Imdb()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = payload
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="malformed|no list data"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_stuck_pagination_missing_cursor_raises(mock_hash, mock_post):
    """hasNextPage without a cursor before the cap must fail closed."""
    imdb = Imdb()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = _graphql_page(
        [f"tt{i:07d}" for i in range(50)],
        has_next=True,
        end_cursor=None,
        total=150,
    )
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="pagination incomplete"):
        imdb._fetch_list_items("ls006405458", 150)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_stuck_pagination_empty_page_ids_raises(mock_hash, mock_post):
    """hasNextPage with no usable title ids before the cap must fail closed."""
    imdb = Imdb()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "data": {
            "list": {
                "titleListItemSearch": {
                    "total": 150,
                    "pageInfo": {
                        "hasNextPage": True,
                        "endCursor": "cursor-1",
                    },
                    "edges": [],
                }
            }
        }
    }
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="pagination incomplete"):
        imdb._fetch_list_items("ls006405458", 150)


@pytest.mark.parametrize("bad_limit", [0, -1, 1.5, "100", True, False, None])
def test_nonpositive_or_noninteger_max_items_raises(bad_limit):
    imdb = Imdb()
    with pytest.raises(ImdbError, match="max_items_per_list"):
        imdb.get_all_items_for_url(
            "movie",
            {"lists": ["ls006405458"], "max_items_per_list": bad_limit},
        )


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_malformed_edge_title_id_raises(mock_hash, mock_post):
    """Edges without a title id must fail closed, not look like an empty list."""
    imdb = Imdb()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "data": {
            "list": {
                "titleListItemSearch": {
                    "total": 1,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "edges": [{"listItem": {}}],
                }
            }
        }
    }
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="malformed edge"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_repeated_page_without_new_ids_raises(mock_hash, mock_post):
    """A nonempty page that adds no new unique ids must fail closed."""
    imdb = Imdb()
    page = _graphql_page(
        [f"tt{i:07d}" for i in range(100)],
        has_next=True,
        end_cursor="cursor-1",
        total=200,
    )
    first = MagicMock(status_code=200)
    first.json.return_value = page
    second = MagicMock(status_code=200)
    second.json.return_value = page
    mock_post.side_effect = [first, second]

    with pytest.raises(ImdbError, match="pagination stuck"):
        imdb._fetch_list_items("ls006405458", 200)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_terminal_page_below_reported_total_raises(mock_hash, mock_post):
    """hasNextPage false with fewer titles than total must fail closed."""
    imdb = Imdb()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = _graphql_page(
        [],
        has_next=False,
        end_cursor=None,
        total=2,
    )
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="incomplete"):
        imdb._fetch_list_items("ls006405458", 100)


def test_process_imdb_item_list_indexes_by_imdb_id():
    items = {}
    _process_imdb_item_list(items, ["tt0137523", "0111161", "tt0000001"], "ls1")

    assert "tt0137523" in items
    assert "tt0111161" in items
    assert "tt0000001" in items
    assert items["tt0137523"]["list"] == "ls1"


@patch("app.modules.imdb.requests.get")
def test_list_hash_falls_back_when_remote_hash_unavailable(mock_get):
    mock_get.side_effect = requests.exceptions.ConnectionError("offline")
    imdb = Imdb()
    assert imdb.list_hash == FALLBACK_LIST_HASH


@patch("app.modules.imdb.requests.get")
def test_list_hash_uses_remote_when_valid(mock_get):
    remote = "a" * 64
    response = MagicMock()
    response.text = remote + "\n"
    response.raise_for_status = MagicMock()
    mock_get.return_value = response

    imdb = Imdb()
    assert imdb.list_hash == remote
