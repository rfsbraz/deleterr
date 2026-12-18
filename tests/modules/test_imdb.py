from unittest.mock import MagicMock, patch

import pytest
import requests
from pydantic import ValidationError

from app.modules.imdb import (
    FALLBACK_LIST_HASH,
    Imdb,
    ImdbError,
    _process_imdb_item_list,
    extract_list_id,
)
from app.schema import ImdbExclusions


@pytest.mark.parametrize(
    "value, expected",
    [
        ("https://www.imdb.com/list/ls006405458/", "ls006405458"),
        ("https://imdb.com/list/ls006405458", "ls006405458"),
        ("http://www.imdb.com/list/ls000000001/?ref_=ttls_li_i", "ls000000001"),
        ("https://www.imdb.com/list/ls006405458/#fragment", "ls006405458"),
        ("https://m.imdb.com/list/ls006405458/", "ls006405458"),
        ("https://m.imdb.com/list/ls006405458", "ls006405458"),
        ("https://mimdb.com/list/ls006405458/", None),
        ("m.imdb.com/list/ls006405458/", None),
        ("ls006405458", "ls006405458"),
        ("LS006405458", "ls006405458"),
        ("https://www.imdb.com/title/tt0137523/", None),
        ("https://mdblist.com/lists/user/list", None),
        # Unanchored ls\d+ must not match non-IMDb URLs or suffix junk.
        ("https://trakt.tv/users/foo/lists/specials2024", None),
        ("ls006405458extra", None),
        ("https://www.imdb.com/list/ls006405458extra", None),
        ("https://evil.example/?next=https://www.imdb.com/list/ls006405458/", None),
        ("https://notimdb.com/list/ls006405458/", None),
        ("prefix https://www.imdb.com/list/ls006405458/", None),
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


@pytest.mark.parametrize("bad_limit", [True, False])
def test_imdb_exclusions_schema_rejects_bool_max_items(bad_limit):
    """Pydantic must not coerce True→1 / False→0 for max_items_per_list."""
    with pytest.raises(ValidationError):
        ImdbExclusions(max_items_per_list=bad_limit, lists=["ls006405458"])


@pytest.mark.parametrize("bad_limit", [0, -1])
def test_imdb_exclusions_schema_rejects_nonpositive_max_items(bad_limit):
    with pytest.raises(ValidationError):
        ImdbExclusions(max_items_per_list=bad_limit, lists=["ls006405458"])


def test_imdb_exclusions_schema_accepts_positive_max_items():
    cfg = ImdbExclusions(max_items_per_list=100, lists=["ls006405458"])
    assert cfg.max_items_per_list == 100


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
def test_fetch_repeated_page_same_cursor_raises(mock_hash, mock_post):
    """Repeating the same endCursor must fail closed (stuck pagination)."""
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

    with pytest.raises(ImdbError, match="repeated endCursor"):
        imdb._fetch_list_items("ls006405458", 200)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_duplicate_only_continuing_page_with_new_cursor_ok(mock_hash, mock_post):
    """hasNextPage true with only already-seen titles must not fail by itself.

    Stuck pagination is detected via repeated cursors, not duplicate titles.
    """
    imdb = Imdb()
    first = MagicMock(status_code=200)
    first.json.return_value = _graphql_page(
        ["tt0000001", "tt0000002"],
        has_next=True,
        end_cursor="cursor-1",
        total=4,
    )
    # Legitimate duplicate page with a new cursor, then a completing page.
    second = MagicMock(status_code=200)
    second.json.return_value = _graphql_page(
        ["tt0000001"],
        has_next=True,
        end_cursor="cursor-2",
        total=4,
    )
    third = MagicMock(status_code=200)
    third.json.return_value = _graphql_page(
        ["tt0000003"],
        has_next=False,
        end_cursor="cursor-3",
        total=4,
    )
    mock_post.side_effect = [first, second, third]

    result = imdb._fetch_list_items("ls006405458", 100)

    assert result == ["tt0000001", "tt0000002", "tt0000003"]
    assert mock_post.call_count == 3


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_terminal_page_below_reported_total_raises(mock_hash, mock_post):
    """hasNextPage false with fewer edges than total must fail closed."""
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


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_accepts_legitimate_duplicate_titles(mock_hash, mock_post):
    """A list entry that repeats a title must still succeed as one exclusion.

    Real list ls005526372 returned 1039 edges / 1038 unique titles (tt1637688
    twice). Completeness must use edge count vs total, not unique ids.
    """
    imdb = Imdb()
    total_edges = 1039
    unique_count = 1038
    pages = []
    # 10 full pages of 100 unique ids, then a final page with 39 edges where
    # one title (tt1637688) appears twice → 38 new + 1 duplicate = 39 edges.
    for page_index in range(10):
        start = page_index * 100
        ids = [f"tt{i:07d}" for i in range(start, start + 100)]
        response = MagicMock(status_code=200)
        response.json.return_value = _graphql_page(
            ids,
            has_next=True,
            end_cursor=f"cursor-{page_index}",
            total=total_edges,
        )
        pages.append(response)

    # Final page: 37 new titles + tt1637688 (already on page 0 as tt001637688?
    # Use the real duplicate id across pages: first occurrence early, second here.
    # Place first occurrence as tt1637688 on page 0 by overwriting one slot.
    pages[0].json.return_value = _graphql_page(
        ["tt1637688"] + [f"tt{i:07d}" for i in range(1, 100)],
        has_next=True,
        end_cursor="cursor-0",
        total=total_edges,
    )
    final_ids = [f"tt{i:07d}" for i in range(1000, 1037)] + [
        "tt1637688",
        f"tt{1037:07d}",
    ]
    assert len(final_ids) == 39
    final = MagicMock(status_code=200)
    final.json.return_value = _graphql_page(
        final_ids,
        has_next=False,
        end_cursor="cursor-final",
        total=total_edges,
    )
    pages.append(final)
    mock_post.side_effect = pages

    result = imdb._fetch_list_items("ls005526372", 5000)

    assert len(result) == unique_count
    assert "tt1637688" in result
    assert mock_post.call_count == 11


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_in_page_duplicates_do_not_inflate_unique_count(mock_hash, mock_post):
    """Duplicates within one page must not count multiple times toward the cap."""
    imdb = Imdb()
    response = MagicMock(status_code=200)
    response.json.return_value = _graphql_page(
        ["tt0000001", "tt0000001", "tt0000001", "tt0000002"],
        has_next=False,
        total=4,
    )
    mock_post.return_value = response

    result = imdb._fetch_list_items("ls006405458", 100)

    assert result == ["tt0000001", "tt0000002"]


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_terminal_page_of_only_duplicates_ok(mock_hash, mock_post):
    """A final page that only repeats an earlier title must still succeed."""
    imdb = Imdb()
    first = MagicMock(status_code=200)
    first.json.return_value = _graphql_page(
        ["tt0000001", "tt0000002"],
        has_next=True,
        end_cursor="cursor-1",
        total=3,
    )
    second = MagicMock(status_code=200)
    second.json.return_value = _graphql_page(
        ["tt0000001"],
        has_next=False,
        end_cursor="cursor-2",
        total=3,
    )
    mock_post.side_effect = [first, second]

    result = imdb._fetch_list_items("ls006405458", 100)

    assert result == ["tt0000001", "tt0000002"]
    assert mock_post.call_count == 2


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_total_zero_with_has_next_raises(mock_hash, mock_post):
    """total alone must not confirm end when hasNextPage is true."""
    imdb = Imdb()
    response = MagicMock(status_code=200)
    response.json.return_value = _graphql_page(
        [],
        has_next=True,
        end_cursor=None,
        total=0,
    )
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="pagination incomplete"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_whitespace_title_id_raises(mock_hash, mock_post):
    """Whitespace-only title ids must fail closed, not count as empty."""
    imdb = Imdb()
    response = MagicMock(status_code=200)
    response.json.return_value = {
        "data": {
            "list": {
                "titleListItemSearch": {
                    "total": 1,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "edges": [{"listItem": {"id": "   "}}],
                }
            }
        }
    }
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="invalid title id"):
        imdb._fetch_list_items("ls006405458", 100)


@pytest.mark.parametrize("bad_total", [True, False, -1, -5, 1.5, "10"])
@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_invalid_total_raises(mock_hash, mock_post, bad_total):
    imdb = Imdb()
    response = MagicMock(status_code=200)
    response.json.return_value = {
        "data": {
            "list": {
                "titleListItemSearch": {
                    "total": bad_total,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "edges": [],
                }
            }
        }
    }
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="total must be a non-negative integer"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_terminal_page_missing_total_raises(mock_hash, mock_post):
    """A later page without total must not return a partial exclusion set.

    First page reports total=3 but only two titles; the terminal page omits
    total. That must raise instead of accepting the two titles.
    """
    imdb = Imdb()
    first = MagicMock(status_code=200)
    first.json.return_value = _graphql_page(
        ["tt0000001", "tt0000002"],
        has_next=True,
        end_cursor="cursor-1",
        total=3,
    )
    second_body = _graphql_page(
        [],
        has_next=False,
        end_cursor=None,
        total=0,
    )
    del second_body["data"]["list"]["titleListItemSearch"]["total"]
    second = MagicMock(status_code=200)
    second.json.return_value = second_body
    mock_post.side_effect = [first, second]

    with pytest.raises(ImdbError, match="missing total"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_null_total_raises(mock_hash, mock_post):
    """A null total must fail closed, including on an otherwise empty page."""
    imdb = Imdb()
    response = MagicMock(status_code=200)
    response.json.return_value = {
        "data": {
            "list": {
                "titleListItemSearch": {
                    "total": None,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "edges": [],
                }
            }
        }
    }
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="total must be a non-negative integer"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_repeated_end_cursor_raises(mock_hash, mock_post):
    """A repeating endCursor must fail closed even if page content differs."""
    imdb = Imdb()
    first = MagicMock(status_code=200)
    first.json.return_value = _graphql_page(
        [f"tt{i:07d}" for i in range(100)],
        has_next=True,
        end_cursor="same-cursor",
        total=200,
    )
    second = MagicMock(status_code=200)
    second.json.return_value = _graphql_page(
        [f"tt{i:07d}" for i in range(100, 200)],
        has_next=True,
        end_cursor="same-cursor",
        total=200,
    )
    mock_post.side_effect = [first, second]

    with pytest.raises(ImdbError, match="repeated endCursor"):
        imdb._fetch_list_items("ls006405458", 500)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_repeated_cursor_on_terminal_page_raises(mock_hash, mock_post):
    """A terminal page that reuses an earlier endCursor must fail closed."""
    imdb = Imdb()
    first = MagicMock(status_code=200)
    first.json.return_value = _graphql_page(
        ["tt0000001", "tt0000002"],
        has_next=True,
        end_cursor="cursor-a",
        total=4,
    )
    second = MagicMock(status_code=200)
    second.json.return_value = _graphql_page(
        ["tt0000001", "tt0000002"],
        has_next=False,
        end_cursor="cursor-a",
        total=4,
    )
    mock_post.side_effect = [first, second]

    with pytest.raises(ImdbError, match="repeated endCursor"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_terminal_page_below_full_total_raises_despite_cap(mock_hash, mock_post):
    """Edge count must be compared to the full total, not min(total, cap).

    With cap=2, two duplicate edges reach min(total=3, cap=2) but leave an
    entry missing and unique titles below the cap.
    """
    imdb = Imdb()
    response = MagicMock(status_code=200)
    response.json.return_value = _graphql_page(
        ["tt0000001", "tt0000001"],
        has_next=False,
        end_cursor=None,
        total=3,
    )
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="incomplete"):
        imdb._fetch_list_items("ls006405458", 2)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_changed_total_on_later_page_raises(mock_hash, mock_post):
    """A later page must not replace the first page's total.

    Two titles with total=3, then an empty terminal page with total=0, used
    to succeed and drop the third title from the exclusion set.
    """
    imdb = Imdb()
    first = MagicMock(status_code=200)
    first.json.return_value = _graphql_page(
        ["tt0000001", "tt0000002"],
        has_next=True,
        end_cursor="cursor-1",
        total=3,
    )
    second = MagicMock(status_code=200)
    second.json.return_value = _graphql_page(
        [],
        has_next=False,
        end_cursor=None,
        total=0,
    )
    mock_post.side_effect = [first, second]

    with pytest.raises(ImdbError, match="total changed from 3 to 0"):
        imdb._fetch_list_items("ls006405458", 100)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_terminal_distinct_titles_below_total_raises_at_cap(mock_hash, mock_post):
    """A short terminal page must fail even when unique titles hit the cap.

    Two distinct titles, total=3, hasNextPage false, and cap=2 used to return
    those two titles because the cap check ran before completeness.
    """
    imdb = Imdb()
    response = MagicMock(status_code=200)
    response.json.return_value = _graphql_page(
        ["tt0000001", "tt0000002"],
        has_next=False,
        end_cursor=None,
        total=3,
    )
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="incomplete"):
        imdb._fetch_list_items("ls006405458", 2)


@pytest.mark.parametrize(
    "ids, total, has_next, cap",
    [
        (["tt0000001", "tt0000002", "tt0000003"], 1, False, 100),
        (["tt0000001", "tt0000002"], 0, False, 100),
        (["tt0000001", "tt0000002", "tt0000003"], 1, True, 2),
    ],
)
@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_edges_exceeding_total_raises(
    mock_hash, mock_post, ids, total, has_next, cap
):
    """More edges than total must fail closed, including before the cap."""
    imdb = Imdb()
    response = MagicMock(status_code=200)
    response.json.return_value = _graphql_page(
        ids,
        has_next=has_next,
        end_cursor="cursor-1" if has_next else None,
        total=total,
    )
    mock_post.return_value = response

    with pytest.raises(ImdbError, match="contradictory pagination"):
        imdb._fetch_list_items("ls006405458", cap)


@patch("app.modules.imdb.requests.post")
@patch.object(Imdb, "_load_list_hash", return_value=FALLBACK_LIST_HASH)
def test_fetch_normalizes_ids_before_dedupe_and_cap(mock_hash, mock_post):
    """Bare digits and tt-prefixed forms of the same title count once.

    With cap 2, ["123", "tt123", "tt5"] must keep tt5 instead of spending
    both slots on the two spellings of tt123.
    """
    imdb = Imdb()
    response = MagicMock(status_code=200)
    response.json.return_value = _graphql_page(
        ["123", "TT123", "tt5"],
        has_next=False,
        total=3,
    )
    mock_post.return_value = response

    result = imdb.get_all_items_for_url(
        "movie",
        {"lists": ["ls006405458"], "max_items_per_list": 2},
    )

    assert list(result) == ["tt123", "tt5"]


def test_process_imdb_item_list_indexes_by_imdb_id():
    items = {}
    _process_imdb_item_list(items, ["tt0137523", "0111161", "tt0000001"], "ls1")

    assert "tt0137523" in items
    assert "tt0111161" in items
    assert "tt0000001" in items
    assert items["tt0137523"]["list"] == "ls1"


def test_process_imdb_item_list_normalizes_uppercase():
    items = {}
    _process_imdb_item_list(items, ["TT0137523"], "ls1")
    assert "tt0137523" in items


@patch("app.modules.imdb.requests.post")
@patch("app.modules.imdb.requests.get")
def test_public_requests_verify_tls_when_ssl_verify_disabled(mock_get, mock_post):
    """Local ssl_verify=false must not disable TLS for IMDb or GitHub."""
    imdb = Imdb(ssl_verify=False)
    hash_response = MagicMock()
    hash_response.text = "ab" * 32
    hash_response.raise_for_status = MagicMock()
    mock_get.return_value = hash_response

    page = MagicMock(status_code=200)
    page.json.return_value = _graphql_page([], has_next=False, total=0)
    mock_post.return_value = page

    assert imdb._fetch_list_items("ls006405458", 10) == []
    assert mock_get.call_args.kwargs["verify"] is True
    assert mock_post.call_args.kwargs["verify"] is True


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
