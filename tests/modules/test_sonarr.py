import pytest
from unittest.mock import MagicMock

from app.modules.sonarr import DSonarr


@pytest.fixture
def dsonarr():
    sonarr = DSonarr("TestSonarr", "http://localhost:8989", "API_KEY")
    sonarr.instance = MagicMock()
    return sonarr


def test_get_series(dsonarr):
    dsonarr.instance.series.get.return_value = [{"title": "Test Show"}]
    series = dsonarr.get_series()
    assert series == [{"title": "Test Show"}]
    dsonarr.instance.series.get.assert_called_once_with()


def test_get_series_by_tvdb(dsonarr):
    dsonarr.instance.series.get.return_value = [{"title": "Test Show", "tvdbId": 81189}]
    series = dsonarr.get_series_by_tvdb(81189)
    assert series == [{"title": "Test Show", "tvdbId": 81189}]
    dsonarr.instance.series.get.assert_called_once_with(81189, tvdb=True)


def test_get_tags(dsonarr):
    dsonarr.instance.tag.get.return_value = [{"id": 1, "label": "Test Tag"}]
    tags = dsonarr.get_tags()
    assert tags == [{"id": 1, "label": "Test Tag"}]
    dsonarr.instance.tag.get.assert_called_once()


def test_get_quality_profiles(dsonarr):
    dsonarr.instance.quality_profile.get.return_value = [{"id": 1, "name": "Test Profile"}]
    profiles = dsonarr.get_quality_profiles()
    assert profiles == [{"id": 1, "name": "Test Profile"}]
    dsonarr.instance.quality_profile.get.assert_called_once()


def test_get_root_folder(dsonarr):
    dsonarr.instance.root_folder.get.return_value = [{"path": "/data/tv"}]
    assert dsonarr.get_root_folder() == [{"path": "/data/tv"}]
    dsonarr.instance.root_folder.get.assert_called_once_with()


def test_get_series_by_id(dsonarr):
    dsonarr.instance.series.get.return_value = {"id": 201, "title": "Show A"}
    assert dsonarr.get_series_by_id(201)["title"] == "Show A"
    dsonarr.instance.series.get.assert_called_once_with(201)


def test_get_episode_files(dsonarr):
    dsonarr.instance.episode_file.get.return_value = [{"id": 11}]
    assert dsonarr.get_episode_files(201) == [{"id": 11}]
    dsonarr.instance.episode_file.get.assert_called_once_with(series_id=201)


def test_get_disk_space(dsonarr):
    dsonarr.instance.system.get_diskspace.return_value = [{"path": "/tv", "freeSpace": 1000000}]
    disk_space = dsonarr.get_disk_space()
    assert disk_space == [{"path": "/tv", "freeSpace": 1000000}]
    dsonarr.instance.system.get_diskspace.assert_called_once()


def test_get_episode_for_series(dsonarr):
    dsonarr.instance.episode.get.return_value = [{"id": 1}]
    episodes = dsonarr.get_episode(201, series=True)
    assert episodes == [{"id": 1}]
    dsonarr.instance.episode.get.assert_called_once_with(series_id=201)


def test_upd_episode_monitor(dsonarr):
    dsonarr.upd_episode_monitor([1, 2], False)
    dsonarr.instance.episode.monitor.assert_called_once_with([1, 2], False)


def test_del_episode_file(dsonarr):
    dsonarr.del_episode_file(11)
    dsonarr.instance.episode_file.delete.assert_called_once_with(11)


def test_del_series(dsonarr):
    dsonarr.del_series(201, delete_files=True, add_exclusion=False)
    dsonarr.instance.series.delete.assert_called_once_with(
        201, delete_files=True, add_exclusion=False
    )


def test_del_series_with_exclusion(dsonarr):
    dsonarr.del_series(201, delete_files=True, add_exclusion=True)
    dsonarr.instance.series.delete.assert_called_once_with(
        201, delete_files=True, add_exclusion=True
    )


def test_validate_connection_success(dsonarr):
    dsonarr.instance.system.get_health.return_value = []
    assert dsonarr.validate_connection() is True
    dsonarr.instance.system.get_health.assert_called_once()


def test_validate_connection_failure(dsonarr, monkeypatch):
    def mock_get_health():
        raise Exception("Connection error")

    monkeypatch.setattr(dsonarr.instance.system, "get_health", mock_get_health)
    assert dsonarr.validate_connection() is False


def test_getattr_raises_for_nonexistent():
    sonarr = DSonarr("Test", "http://invalid:8989", "fake-key")

    with pytest.raises(AttributeError) as exc_info:
        sonarr.this_method_does_not_exist()
    assert "this_method_does_not_exist" in str(exc_info.value)
