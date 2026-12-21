"""
Integration tests for action_mode 'delete_unmonitor' (#233).

They check against real Radarr and Sonarr that the item ends up unmonitored and
that its entry stays. The seeded items have no files, so the file deletion
itself is covered by the unit tests.
"""

from unittest.mock import MagicMock, patch

import pytest

from app.media_cleaner import MediaCleaner

pytestmark = pytest.mark.integration

LIBRARY = {"name": "Test", "action_mode": "delete_unmonitor"}


@pytest.fixture
def monitored_movie(radarr_seeder, radarr_client):
    movie = radarr_seeder.add_movie({"title": "Interstellar", "year": 2014, "tmdbId": 157336})
    assert "id" in movie, f"Failed to add test movie: {movie}"
    try:
        radarr_client.http_utils.request(
            "movie/editor",
            method="PUT",
            json_data={"movieIds": [movie["id"]], "monitored": True},
        )
        stored = radarr_client.movie.get(movie["id"])
        assert stored["monitored"] is True
        yield stored
    finally:
        radarr_seeder.delete_movie(movie["id"])


@pytest.fixture
def monitored_series(sonarr_seeder, sonarr_client):
    """A series with the series, every season and every episode monitored."""
    series = sonarr_seeder.add_series({"title": "The Expanse", "tvdbId": 280619})
    assert "id" in series, f"Failed to add test series: {series}"
    try:
        stored = sonarr_client.series.get(series["id"])
        stored["monitored"] = True
        for season in stored["seasons"]:
            season["monitored"] = True
        sonarr_client.series.update(stored)
        episodes = sonarr_client.episode.get(series_id=series["id"])
        sonarr_client.episode.monitor([episode["id"] for episode in episodes], True)

        stored = sonarr_client.series.get(series["id"])
        assert stored["monitored"] is True
        assert stored["seasons"] and all(season["monitored"] for season in stored["seasons"])
        assert episodes and all(
            episode["monitored"] for episode in sonarr_client.episode.get(series_id=series["id"])
        )
        yield stored
    finally:
        sonarr_seeder.delete_series(series["id"])


def _assert_nothing_monitored(sonarr_client, series_id):
    series = sonarr_client.series.get(series_id)
    assert series["monitored"] is False
    assert not any(season["monitored"] for season in series["seasons"])
    assert not any(episode["monitored"] for episode in sonarr_client.episode.get(series_id=series_id))


@pytest.fixture
def media_cleaner(integration_config):
    config = MagicMock(settings={**integration_config, "dry_run": False})
    with patch("app.media_cleaner.PlexServer"):
        return MediaCleaner(config)


class TestWrappers:
    def test_dradarr_unmonitor_movie_keeps_the_entry(self, dradarr_client, radarr_client, monitored_movie):
        dradarr_client.unmonitor_movie(monitored_movie["id"])

        movie = radarr_client.movie.get(monitored_movie["id"])
        assert movie["monitored"] is False
        assert movie["tmdbId"] == 157336

    def test_dsonarr_unmonitor_series_keeps_the_entry(self, dsonarr_client, sonarr_client, monitored_series):
        """Unmonitoring the seasons also makes Sonarr unmonitor their episodes."""
        dsonarr_client.unmonitor_series(monitored_series["id"])

        series = sonarr_client.series.get(monitored_series["id"])
        assert series["tvdbId"] == 280619
        assert series["qualityProfileId"] == monitored_series["qualityProfileId"]
        _assert_nothing_monitored(sonarr_client, monitored_series["id"])


class TestDeletion:
    def test_movie_stays_in_radarr_unmonitored(self, media_cleaner, dradarr_client, radarr_client, monitored_movie):
        media_cleaner.delete_movie_if_allowed(LIBRARY, dradarr_client, monitored_movie)

        movie = radarr_client.movie.get(monitored_movie["id"])
        assert movie["monitored"] is False
        assert movie["hasFile"] is False

    def test_series_stays_in_sonarr_unmonitored(self, media_cleaner, dsonarr_client, sonarr_client, monitored_series):
        assert media_cleaner.delete_series(dsonarr_client, monitored_series, keep_entry=True) is True

        assert sonarr_client.series.get(monitored_series["id"])["tvdbId"] == 280619
        _assert_nothing_monitored(sonarr_client, monitored_series["id"])
