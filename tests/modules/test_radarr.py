import pytest
from unittest.mock import MagicMock
from app.modules.radarr import DRadarr

@pytest.fixture
def dradarr():
    radarr = DRadarr("TestRadarr", "http://localhost:7878", "API_KEY")
    radarr.instance = MagicMock()
    return radarr

def test_get_movies(dradarr):
    dradarr.instance.movie.get.return_value = [{"title": "Test Movie"}]
    movies = dradarr.get_movies()
    assert movies == [{"title": "Test Movie"}]
    dradarr.instance.movie.get.assert_called_once()

def test_get_movie(dradarr):
    dradarr.instance.movie.get.return_value = {"title": "Test Movie"}
    movie = dradarr.get_movie(1)
    assert movie == {"title": "Test Movie"}
    dradarr.instance.movie.get.assert_called_once_with(tmdb_id=1)

def test_get_tags(dradarr):
    dradarr.instance.tag.get.return_value = [{"id": 1, "label": "Test Tag"}]
    tags = dradarr.get_tags()
    assert tags == [{"id": 1, "label": "Test Tag"}]
    dradarr.instance.tag.get.assert_called_once()

def test_get_movie_file_unwraps_a_list(dradarr):
    dradarr.instance.movie_file.get.return_value = [{"id": 9, "mediaInfo": {"videoCodec": "x265"}}]
    assert dradarr.get_movie_file(9)["id"] == 9
    dradarr.instance.movie_file.get.assert_called_once_with(9)


def test_get_movie_file_returns_an_object(dradarr):
    dradarr.instance.movie_file.get.return_value = {"id": 9}
    assert dradarr.get_movie_file(9) == {"id": 9}
    dradarr.instance.movie_file.get.assert_called_once_with(9)


def test_get_root_folder(dradarr):
    dradarr.instance.root_folder.get.return_value = [{"path": "/data/movies"}]
    assert dradarr.get_root_folder() == [{"path": "/data/movies"}]
    dradarr.instance.root_folder.get.assert_called_once_with()


def test_get_movie_by_id(dradarr):
    dradarr.instance.movie.get.return_value = {"id": 101, "title": "Movie A"}
    assert dradarr.get_movie_by_id(101)["title"] == "Movie A"
    dradarr.instance.movie.get.assert_called_once_with(101)


def test_get_commands(dradarr):
    dradarr.instance.command.get.return_value = [{"id": 1, "name": "BulkMoveMovie"}]
    assert dradarr.get_commands()[0]["name"] == "BulkMoveMovie"
    dradarr.instance.command.get.assert_called_once_with()


def test_get_quality_profiles(dradarr):
    dradarr.instance.quality_profile.get.return_value = [{"id": 1, "name": "Test Profile"}]
    profiles = dradarr.get_quality_profiles()
    assert profiles == [{"id": 1, "name": "Test Profile"}]
    dradarr.instance.quality_profile.get.assert_called_once()

def test_check_movie_has_tags(dradarr):
    dradarr.instance.tag.get.return_value = [{"id": 1, "label": "Test Tag"}]
    movie = {"tags": [1]}
    result = dradarr.check_movie_has_tags(movie, ["Test Tag"])
    assert result

def test_check_movie_has_quality_profiles(dradarr):
    dradarr.instance.quality_profile.get.return_value = [{"id": 1, "name": "Test Profile"}]
    movie = {"qualityProfileId": 1}
    result = dradarr.check_movie_has_quality_profiles(movie, ["Test Profile"])
    assert result

def test_get_disk_space(dradarr):
    dradarr.instance.system.get_diskspace.return_value = [{"path": "/mnt", "freeSpace": 1000000}]
    disk_space = dradarr.get_disk_space()
    assert disk_space == [{"path": "/mnt", "freeSpace": 1000000}]
    dradarr.instance.system.get_diskspace.assert_called_once()

def test_validate_connection_success(dradarr):
    dradarr.instance.system.get_health.return_value = True
    result = dradarr.validate_connection()
    assert result
    dradarr.instance.system.get_health.assert_called_once()

def test_validate_connection_failure(dradarr, monkeypatch):
    def mock_get_health():
        raise Exception("Connection error")
    monkeypatch.setattr(dradarr.instance.system, "get_health", mock_get_health)
    result = dradarr.validate_connection()
    assert not result


def test_del_movie(dradarr):
    dradarr.instance.movie.delete.return_value = None
    dradarr.del_movie(123, delete_files=True, add_exclusion=False)
    dradarr.instance.movie.delete.assert_called_once_with(123, delete_files=True, add_exclusion=False)


def test_del_movie_with_exclusion(dradarr):
    dradarr.instance.movie.delete.return_value = None
    dradarr.del_movie(456, delete_files=True, add_exclusion=True)
    dradarr.instance.movie.delete.assert_called_once_with(456, delete_files=True, add_exclusion=True)


# Edge case tests for check_movie_has_tags
def test_check_movie_has_tags_no_match(dradarr):
    """Test when movie has tags but none match the filter."""
    dradarr.instance.tag.get.return_value = [
        {"id": 1, "label": "Tag1"},
        {"id": 2, "label": "Tag2"},
    ]
    movie = {"tags": [1]}  # Movie has Tag1
    result = dradarr.check_movie_has_tags(movie, ["Tag3"])  # Filter for Tag3
    assert not result


def test_check_movie_has_tags_empty_movie_tags(dradarr):
    """Test when movie has no tags."""
    dradarr.instance.tag.get.return_value = [{"id": 1, "label": "Test Tag"}]
    movie = {"tags": []}
    result = dradarr.check_movie_has_tags(movie, ["Test Tag"])
    assert not result


def test_check_movie_has_tags_missing_tags_key(dradarr):
    """Test when movie doesn't have a tags key."""
    dradarr.instance.tag.get.return_value = [{"id": 1, "label": "Test Tag"}]
    movie = {}  # No tags key at all
    result = dradarr.check_movie_has_tags(movie, ["Test Tag"])
    assert not result


def test_check_movie_has_tags_empty_filter(dradarr):
    """Test when filter list is empty."""
    dradarr.instance.tag.get.return_value = [{"id": 1, "label": "Test Tag"}]
    movie = {"tags": [1]}
    result = dradarr.check_movie_has_tags(movie, [])
    assert not result


def test_check_movie_has_tags_multiple_matches(dradarr):
    """Test when movie has multiple matching tags."""
    dradarr.instance.tag.get.return_value = [
        {"id": 1, "label": "Tag1"},
        {"id": 2, "label": "Tag2"},
        {"id": 3, "label": "Tag3"},
    ]
    movie = {"tags": [1, 2]}
    result = dradarr.check_movie_has_tags(movie, ["Tag1", "Tag2"])
    assert result


def test_check_movie_has_tags_partial_match(dradarr):
    """Test when movie has only some of the filtered tags."""
    dradarr.instance.tag.get.return_value = [
        {"id": 1, "label": "Tag1"},
        {"id": 2, "label": "Tag2"},
    ]
    movie = {"tags": [1]}  # Movie only has Tag1
    result = dradarr.check_movie_has_tags(movie, ["Tag1", "Tag2"])  # Filter wants both
    assert result  # Should match if ANY tag matches


# Edge case tests for check_movie_has_quality_profiles
def test_check_movie_has_quality_profiles_no_match(dradarr):
    """Test when movie quality profile doesn't match filter."""
    dradarr.instance.quality_profile.get.return_value = [
        {"id": 1, "name": "Profile1"},
        {"id": 2, "name": "Profile2"},
    ]
    movie = {"qualityProfileId": 1}
    result = dradarr.check_movie_has_quality_profiles(movie, ["Profile3"])
    assert not result


def test_check_movie_has_quality_profiles_empty_filter(dradarr):
    """Test when filter list is empty."""
    dradarr.instance.quality_profile.get.return_value = [{"id": 1, "name": "Profile1"}]
    movie = {"qualityProfileId": 1}
    result = dradarr.check_movie_has_quality_profiles(movie, [])
    assert not result


def test_check_movie_has_quality_profiles_missing_key(dradarr):
    """Test when movie doesn't have qualityProfileId."""
    dradarr.instance.quality_profile.get.return_value = [{"id": 1, "name": "Profile1"}]
    movie = {}  # No qualityProfileId
    result = dradarr.check_movie_has_quality_profiles(movie, ["Profile1"])
    assert not result


def test_check_movie_has_quality_profiles_multiple_filters(dradarr):
    """Test when filtering for multiple quality profiles."""
    dradarr.instance.quality_profile.get.return_value = [
        {"id": 1, "name": "Profile1"},
        {"id": 2, "name": "Profile2"},
    ]
    movie = {"qualityProfileId": 2}
    result = dradarr.check_movie_has_quality_profiles(movie, ["Profile1", "Profile2"])
    assert result


# Caching tests
def test_get_tags_caching(dradarr):
    """Test that tags are cached after first call."""
    dradarr.instance.tag.get.return_value = [{"id": 1, "label": "Test Tag"}]

    # First call should fetch from API
    tags1 = dradarr.get_tags()
    # Second call should use cache
    tags2 = dradarr.get_tags()

    assert tags1 == tags2
    # API should only be called once
    assert dradarr.instance.tag.get.call_count == 1


def test_get_quality_profiles_caching(dradarr):
    """Test that quality profiles are cached after first call."""
    dradarr.instance.quality_profile.get.return_value = [{"id": 1, "name": "Test Profile"}]

    # First call should fetch from API
    profiles1 = dradarr.get_quality_profiles()
    # Second call should use cache
    profiles2 = dradarr.get_quality_profiles()

    assert profiles1 == profiles2
    # API should only be called once
    assert dradarr.instance.quality_profile.get.call_count == 1


def test_check_movie_has_tags_case_insensitive(dradarr):
    """Test that tag matching is case-insensitive."""
    dradarr.instance.tag.get.return_value = [
        {"id": 1, "label": "4K-Protection"},
        {"id": 2, "label": "keep"},
    ]
    movie = {"tags": [1, 2]}

    # Test various case combinations
    assert dradarr.check_movie_has_tags(movie, ["4k-protection"])  # lowercase
    assert dradarr.check_movie_has_tags(movie, ["4K-PROTECTION"])  # uppercase
    assert dradarr.check_movie_has_tags(movie, ["KEEP"])  # uppercase
    assert dradarr.check_movie_has_tags(movie, ["Keep"])  # mixed case


# __getattr__ delegation tests
def test_getattr_delegates_to_instance(dradarr):
    """Test that __getattr__ delegates unknown methods to the pyarr instance."""
    # Mock a method that exists on Radarr but not on DRadarr
    dradarr.instance.system.get_status = MagicMock(return_value={"version": "5.0"})

    # Should delegate to instance and return result
    result = dradarr.system.get_status()
    assert result == {"version": "5.0"}
    dradarr.instance.system.get_status.assert_called_once()


def test_getattr_raises_for_nonexistent():
    """Test that __getattr__ raises AttributeError for truly nonexistent methods.

    Uses a real Radarr client (with invalid URL) to test that nonexistent methods
    raise AttributeError properly. MagicMock allows any attribute by default.
    """
    from app.modules.radarr import DRadarr

    # Create a DRadarr with a real (but invalid) Radarr instance
    dradarr = DRadarr("Test", "http://invalid:7878", "fake-key")

    with pytest.raises(AttributeError) as exc_info:
        dradarr.this_method_does_not_exist()
    assert "this_method_does_not_exist" in str(exc_info.value)
