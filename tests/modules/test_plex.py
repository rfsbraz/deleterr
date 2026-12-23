# encoding: utf-8
"""Unit tests for PlexMediaServer class."""

import pytest
from unittest.mock import MagicMock, patch, PropertyMock

from app.modules.plex import PlexMediaServer
from app.modules.media_server import BaseMediaServer


class TestPlexMediaServerInterface:
    """Test that PlexMediaServer properly implements BaseMediaServer."""

    def test_implements_base_class(self):
        """Verify PlexMediaServer is a subclass of BaseMediaServer."""
        assert issubclass(PlexMediaServer, BaseMediaServer)

    @patch("app.modules.plex.PlexServer")
    def test_init_creates_server_connection(self, mock_plex_server):
        """Test that initialization creates a PlexServer instance."""
        plex = PlexMediaServer("http://localhost:32400", "test-token")
        mock_plex_server.assert_called_once()
        assert plex.server == mock_plex_server.return_value

    @patch("app.modules.plex.PlexServer")
    def test_init_with_ssl_verify_false(self, mock_plex_server):
        """Test that SSL verification setting is passed to session."""
        plex = PlexMediaServer("http://localhost:32400", "test-token", ssl_verify=False)
        # The session.verify should be set to False
        call_kwargs = mock_plex_server.call_args
        session = call_kwargs[1]["session"]
        assert session.verify is False

    @patch("app.modules.plex.PlexServer")
    def test_init_with_custom_timeout(self, mock_plex_server):
        """Test that custom timeout is passed to PlexServer."""
        plex = PlexMediaServer("http://localhost:32400", "test-token", timeout=60)
        call_kwargs = mock_plex_server.call_args
        assert call_kwargs[1]["timeout"] == 60


class TestPlexMediaServerLibrary:
    """Test library operations."""

    @pytest.fixture
    def plex_server(self):
        """Create a PlexMediaServer with mocked PlexServer."""
        with patch("app.modules.plex.PlexServer") as mock:
            server = PlexMediaServer("http://localhost:32400", "test-token")
            yield server, mock.return_value

    def test_get_library(self, plex_server):
        """Test getting a library by name."""
        plex, mock_server = plex_server
        mock_library = MagicMock()
        mock_server.library.section.return_value = mock_library

        result = plex.get_library("Movies")

        mock_server.library.section.assert_called_once_with("Movies")
        assert result == mock_library


class TestPlexMediaServerCollections:
    """Test collection operations."""

    @pytest.fixture
    def plex_server(self):
        """Create a PlexMediaServer with mocked PlexServer."""
        with patch("app.modules.plex.PlexServer") as mock:
            server = PlexMediaServer("http://localhost:32400", "test-token")
            yield server, mock.return_value

    def test_get_existing_collection(self, plex_server):
        """Test getting an existing collection."""
        plex, _ = plex_server
        mock_library = MagicMock()
        mock_collection = MagicMock()
        mock_library.collection.return_value = mock_collection

        result = plex.get_or_create_collection(mock_library, "Leaving Soon")

        mock_library.collection.assert_called_once_with("Leaving Soon")
        assert result == mock_collection

    def test_create_collection_when_not_found_with_items(self, plex_server):
        """Test creating a collection when it doesn't exist and items are provided."""
        from plexapi.exceptions import NotFound

        plex, _ = plex_server
        mock_library = MagicMock()
        mock_library.collection.side_effect = NotFound("Not found")
        mock_new_collection = MagicMock()
        mock_library.createCollection.return_value = mock_new_collection
        mock_items = [MagicMock(), MagicMock()]

        result = plex.get_or_create_collection(mock_library, "Leaving Soon", items=mock_items)

        mock_library.createCollection.assert_called_once_with(
            title="Leaving Soon", smart=False, items=mock_items
        )
        assert result == mock_new_collection

    def test_create_collection_when_not_found_no_items_returns_none(self, plex_server):
        """Test that None is returned when collection doesn't exist and no items provided."""
        from plexapi.exceptions import NotFound

        plex, _ = plex_server
        mock_library = MagicMock()
        mock_library.collection.side_effect = NotFound("Not found")

        result = plex.get_or_create_collection(mock_library, "Leaving Soon")

        mock_library.createCollection.assert_not_called()
        assert result is None

    def test_set_collection_items_replaces_all(self, plex_server):
        """Test that set_collection_items replaces all items."""
        plex, _ = plex_server
        mock_collection = MagicMock()
        current_items = [MagicMock(), MagicMock()]
        mock_collection.items.return_value = current_items
        new_items = [MagicMock(), MagicMock(), MagicMock()]

        plex.set_collection_items(mock_collection, new_items)

        mock_collection.removeItems.assert_called_once_with(current_items)
        mock_collection.addItems.assert_called_once_with(new_items)

    def test_set_collection_items_empty_collection(self, plex_server):
        """Test setting items on an empty collection."""
        plex, _ = plex_server
        mock_collection = MagicMock()
        mock_collection.items.return_value = []
        new_items = [MagicMock()]

        plex.set_collection_items(mock_collection, new_items)

        mock_collection.removeItems.assert_not_called()
        mock_collection.addItems.assert_called_once_with(new_items)

    def test_set_collection_items_to_empty(self, plex_server):
        """Test clearing a collection by setting empty items."""
        plex, _ = plex_server
        mock_collection = MagicMock()
        current_items = [MagicMock()]
        mock_collection.items.return_value = current_items

        plex.set_collection_items(mock_collection, [])

        mock_collection.removeItems.assert_called_once_with(current_items)
        mock_collection.addItems.assert_not_called()

    def test_set_collection_items_returns_added_on_success(self, plex_server):
        """A successful batch add returns the full list of items."""
        plex, _ = plex_server
        mock_collection = MagicMock()
        mock_collection.items.return_value = []
        new_items = [MagicMock(), MagicMock()]

        result_collection, added = plex.set_collection_items(mock_collection, new_items)

        assert added == new_items
        assert result_collection is mock_collection

    def test_set_collection_items_falls_back_to_per_item_on_batch_failure(self, plex_server):
        """If the batch add is rejected (e.g. Plex 400), fall back to per-item adds."""
        plex, _ = plex_server
        mock_collection = MagicMock()
        mock_collection.items.return_value = []
        item_a, item_b = MagicMock(), MagicMock()

        def add_items_side_effect(items):
            # Reject the multi-item batch (mirrors the Plex 400 on the batch URI),
            # accept single-item adds.
            if len(items) > 1:
                raise Exception("(400) bad_request")

        mock_collection.addItems.side_effect = add_items_side_effect

        _, added = plex.set_collection_items(mock_collection, [item_a, item_b])

        assert added == [item_a, item_b]
        # One failed batch call + one successful call per item
        assert mock_collection.addItems.call_count == 3

    def test_set_collection_items_returns_only_successfully_added(self, plex_server):
        """Per-item fallback returns only the items that were actually added."""
        plex, _ = plex_server
        mock_collection = MagicMock()
        mock_collection.items.return_value = []
        item_ok, item_bad = MagicMock(), MagicMock()

        def add_items_side_effect(items):
            if len(items) > 1:
                raise Exception("(400) bad_request")  # batch fails
            if items == [item_bad]:
                raise Exception("(400) bad_request")  # this one keeps failing

        mock_collection.addItems.side_effect = add_items_side_effect

        _, added = plex.set_collection_items(mock_collection, [item_ok, item_bad])

        assert added == [item_ok]

    def test_set_collection_items_returns_empty_when_all_fail_no_library(self, plex_server):
        """When nothing can be added and no library is given, return an empty list."""
        plex, _ = plex_server
        mock_collection = MagicMock()
        mock_collection.items.return_value = []
        mock_collection.addItems.side_effect = Exception("(400) bad_request")

        result_collection, added = plex.set_collection_items(mock_collection, [MagicMock(), MagicMock()])

        assert added == []
        assert result_collection is mock_collection

    def test_set_collection_items_recreates_collection_when_all_fail_with_library(self, plex_server):
        """When every add fails and a library is given, delete and recreate the collection."""
        plex, _ = plex_server
        mock_collection = MagicMock()
        mock_collection.title = "Leaving Soon"
        mock_collection.items.return_value = []
        mock_collection.addItems.side_effect = Exception("(400) bad_request")
        mock_library = MagicMock()
        mock_new_collection = MagicMock()
        mock_library.createCollection.return_value = mock_new_collection
        new_items = [MagicMock(), MagicMock()]

        result_collection, added = plex.set_collection_items(
            mock_collection, new_items, library=mock_library
        )

        mock_collection.delete.assert_called_once()
        mock_library.createCollection.assert_called_once_with(
            title="Leaving Soon", smart=False, items=new_items
        )
        assert result_collection is mock_new_collection
        assert added == new_items

    def test_set_collection_items_keeps_original_when_recreate_fails(self, plex_server):
        """If delete-and-recreate itself fails, fall back to the original collection and empty added list."""
        plex, _ = plex_server
        mock_collection = MagicMock()
        mock_collection.title = "Leaving Soon"
        mock_collection.items.return_value = []
        mock_collection.addItems.side_effect = Exception("(400) bad_request")
        mock_collection.delete.side_effect = Exception("network error")
        mock_library = MagicMock()

        result_collection, added = plex.set_collection_items(
            mock_collection, [MagicMock()], library=mock_library
        )

        assert result_collection is mock_collection
        assert added == []


class TestPlexMediaServerLabels:
    """Test label operations."""

    @pytest.fixture
    def plex_server(self):
        """Create a PlexMediaServer with mocked PlexServer."""
        with patch("app.modules.plex.PlexServer") as mock:
            server = PlexMediaServer("http://localhost:32400", "test-token")
            yield server, mock.return_value

    def test_add_label(self, plex_server):
        """Test adding a label to an item."""
        plex, _ = plex_server
        mock_item = MagicMock()

        plex.add_label(mock_item, "leaving-soon")

        mock_item.addLabel.assert_called_once_with("leaving-soon")

    def test_add_label_handles_error(self, plex_server):
        """Test that add_label handles errors gracefully."""
        plex, _ = plex_server
        mock_item = MagicMock()
        mock_item.title = "Test Movie"
        mock_item.addLabel.side_effect = Exception("API Error")

        # Should not raise exception
        plex.add_label(mock_item, "leaving-soon")

    def test_remove_label(self, plex_server):
        """Test removing a label from an item."""
        plex, _ = plex_server
        mock_item = MagicMock()

        plex.remove_label(mock_item, "leaving-soon")

        mock_item.removeLabel.assert_called_once_with("leaving-soon")

    def test_remove_label_handles_error(self, plex_server):
        """Test that remove_label handles errors gracefully."""
        plex, _ = plex_server
        mock_item = MagicMock()
        mock_item.title = "Test Movie"
        mock_item.removeLabel.side_effect = Exception("API Error")

        # Should not raise exception
        plex.remove_label(mock_item, "leaving-soon")

    def test_get_items_with_label(self, plex_server):
        """Test getting all items with a specific label."""
        plex, _ = plex_server
        mock_library = MagicMock()
        mock_items = [MagicMock(), MagicMock()]
        mock_library.search.return_value = mock_items

        result = plex.get_items_with_label(mock_library, "leaving-soon")

        mock_library.search.assert_called_once_with(label="leaving-soon")
        assert result == mock_items

    def test_get_items_with_label_handles_error(self, plex_server):
        """Test that get_items_with_label handles errors gracefully."""
        plex, _ = plex_server
        mock_library = MagicMock()
        mock_library.search.side_effect = Exception("API Error")

        result = plex.get_items_with_label(mock_library, "leaving-soon")

        assert result == []


class TestPlexMediaServerFindItem:
    """Test item finding operations."""

    @pytest.fixture
    def plex_server(self):
        """Create a PlexMediaServer with mocked PlexServer."""
        with patch("app.modules.plex.PlexServer") as mock:
            server = PlexMediaServer("http://localhost:32400", "test-token")
            yield server, mock.return_value

    def test_find_item_by_tmdb_id(self, plex_server):
        """Test finding an item by TMDB ID."""
        plex, _ = plex_server
        mock_library = MagicMock()
        mock_item = MagicMock()
        mock_library.search.return_value = [mock_item]

        result = plex.find_item(mock_library, tmdb_id=550)

        mock_library.search.assert_called_with(guid="tmdb://550")
        assert result == mock_item

    def test_find_item_by_tvdb_id(self, plex_server):
        """Test finding an item by TVDB ID."""
        plex, _ = plex_server
        mock_library = MagicMock()
        mock_item = MagicMock()
        # When only tvdb_id is provided, only tvdb search is performed
        mock_library.search.return_value = [mock_item]

        result = plex.find_item(mock_library, tvdb_id=81189)

        mock_library.search.assert_called_with(guid="tvdb://81189")
        assert result == mock_item

    def test_find_item_by_imdb_id(self, plex_server):
        """Test finding an item by IMDB ID."""
        plex, _ = plex_server
        mock_library = MagicMock()
        mock_item = MagicMock()
        # When only imdb_id is provided, only imdb search is performed
        mock_library.search.return_value = [mock_item]

        result = plex.find_item(mock_library, imdb_id="tt0137523")

        mock_library.search.assert_called_with(guid="imdb://tt0137523")
        assert result == mock_item

    def test_find_item_by_title_and_year(self, plex_server):
        """Test finding an item by title and year."""
        plex, _ = plex_server
        mock_library = MagicMock()
        mock_item = MagicMock()
        mock_item.title = "Test Movie"
        mock_item.year = 2020
        mock_library.search.return_value = [mock_item]

        result = plex.find_item(mock_library, title="Test Movie", year=2020)

        mock_library.search.assert_called_with(title="Test Movie")
        assert result == mock_item

    def test_find_item_by_title_with_year_tolerance(self, plex_server):
        """Test finding an item allows 2-year tolerance."""
        plex, _ = plex_server
        mock_library = MagicMock()
        mock_item = MagicMock()
        mock_item.title = "Test Movie"
        mock_item.year = 2018  # 2 years off from 2020
        mock_library.search.return_value = [mock_item]

        result = plex.find_item(mock_library, title="Test Movie", year=2020)

        assert result == mock_item

    @staticmethod
    def _title_search(*items):
        """Library where only the title search returns the given (title, year) items."""
        found = []
        for title, year in items:
            item = MagicMock(year=year)
            item.title = title
            found.append(item)
        library = MagicMock()
        library.search.side_effect = lambda guid=None, title=None: [] if guid else found
        return library, found

    @pytest.mark.parametrize("year", [2022, None])
    def test_find_item_ignores_partial_title_matches(self, plex_server, year):
        """Plex also returns titles that only contain the searched one (#494)."""
        plex, _ = plex_server
        library, items = self._title_search(("The Alpha Story", 2020), ("Alpha", 2022))

        assert plex.find_item(library, tmdb_id=1, title="alpha", year=year) is items[1]

        library, _ = self._title_search(("The Alpha Story", 2020))
        assert plex.find_item(library, tmdb_id=1, title="Alpha", year=year) is None

    def test_find_item_prefers_the_closest_year(self, plex_server):
        plex, _ = plex_server
        library, items = self._title_search(("Alpha", 2020), ("Alpha", 2021), ("Alpha", 2022))

        assert plex.find_item(library, title="Alpha", year=2022) is items[2]

    def test_find_item_accepts_the_year_in_the_plex_title(self, plex_server):
        plex, _ = plex_server
        library, items = self._title_search(("Alpha (2022)", 2022))

        assert plex.find_item(library, title="Alpha", year=2022) is items[0]

    @pytest.mark.parametrize("items, year", [
        ([("Alpha", 2021), ("Alpha", 2023)], 2022),
        ([("Alpha", 1990), ("Alpha", 2022)], None),
    ])
    def test_find_item_returns_none_when_ambiguous(self, plex_server, items, year):
        plex, _ = plex_server
        library, _ = self._title_search(*items)

        assert plex.find_item(library, title="Alpha", year=year) is None

    def test_find_item_returns_none_when_not_found(self, plex_server):
        """Test that find_item returns None when item not found."""
        plex, _ = plex_server
        mock_library = MagicMock()
        mock_library.search.return_value = []

        result = plex.find_item(mock_library, title="Nonexistent")

        assert result is None


def test_get_items_with_label_can_raise_instead_of_returning_an_empty_list():
    library = MagicMock(title="Films")
    library.search.side_effect = RuntimeError("plex is down")
    server = PlexMediaServer.__new__(PlexMediaServer)

    assert server.get_items_with_label(library, "leaving-soon") == []
    with pytest.raises(RuntimeError):
        server.get_items_with_label(library, "leaving-soon", raise_errors=True)
