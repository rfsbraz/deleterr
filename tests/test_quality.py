"""Match titles by Radarr/Sonarr file quality: resolution, codec and bitrate."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.media_cleaner import MediaCleaner
from app.quality import (
    all_files_match,
    any_file_matches,
    file_matches,
    file_quality,
    library_quality_rules,
    normalize_codec,
    normalize_resolution,
    parse_bitrate,
    quality_rules_active,
)
from pydantic import ValidationError

from app.schema import DeleterrConfig, find_unknown_keys
from app.validate import check_rules


def movie_file(resolution="1920x1080", codec="x264", bitrate=8_000_000, quality_resolution=1080):
    return {
        "id": 1,
        "quality": {"quality": {"name": f"Bluray-{quality_resolution}p", "resolution": quality_resolution}},
        "mediaInfo": {
            "resolution": resolution,
            "videoCodec": codec,
            "videoBitrate": bitrate,
        },
    }


def radarr_movie(title, file_info, movie_id=1):
    return {
        "id": movie_id,
        "title": title,
        "year": 2001,
        "alternateTitles": [],
        "movieFileId": file_info.get("id", 1) if file_info else 0,
        "movieFile": file_info,
        "sizeOnDisk": 100,
        "path": f"/movies/{title}",
        "tmdbId": movie_id,
    }


def plex_item(rating_key, title):
    return MagicMock(
        guid=f"plex://movie/{rating_key}", guids=[], ratingKey=rating_key,
        title=title, year=2001, collections=[], genres=[], labels=[],
        studio=None, addedAt=datetime(2015, 1, 1), isPartialObject=lambda: False,
    )


@pytest.fixture
def media_cleaner():
    config = MagicMock(settings={"plex": {"url": "http://plex", "token": "t"}, "dry_run": True})
    with patch("app.media_cleaner.PlexServer"), \
            patch("app.modules.plex_watch_provider.PlexServer"):
        yield MediaCleaner(config)


def _setup_movies(media_cleaner, movies):
    items = [plex_item(movie["id"], movie["title"]) for movie in movies]
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = items
    media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
    media_cleaner.watch_provider = MagicMock()
    media_cleaner.watch_provider.get_activity.return_value = {
        f"plex://movie/{movie['id']}": {
            "last_watched": datetime.now() - timedelta(days=400),
            "title": movie["title"],
            "year": 2001,
        }
        for movie in movies
    }
    radarr = MagicMock()
    radarr.get_movies.return_value = movies
    return radarr


def _titles(candidates):
    return [item["title"] for item in candidates]


LIBRARY = {
    "name": "Movies",
    "radarr": "Radarr",
    "action_mode": "delete",
    "last_watched_threshold": 30,
}


class TestNormalize:
    def test_resolution_aliases_and_pixel_size(self):
        assert normalize_resolution("4K") == 2160
        assert normalize_resolution("2160p") == 2160
        assert normalize_resolution("3840x2160") == 2160
        assert normalize_resolution("8K") == 4320
        assert normalize_resolution("4320p") == 4320
        assert normalize_resolution("7680x4320") == 4320
        assert normalize_resolution("5120x2880") is None
        assert normalize_resolution("1920x800") == 1080
        assert normalize_resolution(1080) == 1080
        assert normalize_resolution("0x0") is None
        assert normalize_resolution("0") is None
        assert normalize_resolution(0) is None

    def test_codec_aliases(self):
        assert normalize_codec("x265") == "hevc"
        assert normalize_codec("H.264") == "h264"
        assert normalize_codec("AV1") == "av1"

    def test_bitrate_converts_arr_bits_per_second_to_kbps(self):
        assert parse_bitrate(12_500_000) == 12500
        assert parse_bitrate("8 000 kbps") == 8000
        assert parse_bitrate(0) is None


class TestFileMatching:
    def test_empty_rules_are_inactive(self):
        assert quality_rules_active({}) is False
        assert quality_rules_active({"resolutions": []}) is False
        assert library_quality_rules({"name": "Movies"}) == (None, None)

    def test_file_matches_every_set_field(self):
        quality = file_quality(movie_file("3840x2160", "hevc", 45_000_000, 2160))
        assert file_matches(quality, {"resolutions": ["4k"], "video_codecs": ["x265"]}) is True
        assert file_matches(quality, {"resolutions": ["1080p"]}) is False
        assert file_matches(quality, {"min_bitrate": 40000}) is True
        assert file_matches(quality, {"max_bitrate": 20000}) is False

    def test_known_resolution_mismatch_does_not_need_other_fields(self):
        quality = file_quality(movie_file("1920x1080", "x264", 0, 1080))
        assert file_matches(quality, {"resolutions": ["2160p"], "min_bitrate": 40000}) is False

    def test_eight_k_is_not_four_k(self):
        quality = file_quality(movie_file("7680x4320", "hevc", 80_000_000, 4320))
        assert file_matches(quality, {"resolutions": ["2160p"]}) is False
        assert file_matches(quality, {"resolutions": ["8k"]}) is True

    def test_missing_needed_field_is_unknown(self):
        quality = file_quality({"mediaInfo": {"resolution": "1920x1080"}})
        assert file_matches(quality, {"video_codecs": ["hevc"]}) is None

    def test_falls_back_to_quality_resolution(self):
        quality = file_quality({"quality": {"quality": {"resolution": 2160}}})
        assert quality["resolution"] == 2160

    def test_zero_media_info_resolution_falls_back(self):
        quality = file_quality({
            "mediaInfo": {"resolution": "0x0"},
            "quality": {"quality": {"resolution": 2160}},
        })
        assert quality["resolution"] == 2160

    def test_show_exclusion_matches_any_episode_and_limit_needs_every_file(self):
        files = [
            movie_file("1920x1080", "x264", 8_000_000, 1080),
            movie_file("3840x2160", "hevc", 40_000_000, 2160),
        ]
        assert any_file_matches(files, {"resolutions": ["2160p"]}) is True
        assert all_files_match(files, {"resolutions": ["2160p"]}) is False
        assert all_files_match(files, {"resolutions": ["1080p", "2160p"]}) is True


class TestMovieLibraryRules:
    def test_existing_library_without_quality_is_unchanged(self, media_cleaner):
        movies = [
            radarr_movie("Film A", movie_file(), 1),
            radarr_movie("Film B", movie_file("3840x2160", "hevc", 40_000_000, 2160), 2),
        ]
        radarr = _setup_movies(media_cleaner, movies)

        titles = _titles(media_cleaner.get_ordered_candidates(LIBRARY, radarr, "movie"))

        assert titles == ["Film A", "Film B"]
        radarr.get_movie_file.assert_not_called()

    def test_quality_limit_only_deletes_matching_resolution(self, media_cleaner):
        movies = [
            radarr_movie("HD Film", movie_file(), 1),
            radarr_movie("UHD Film", movie_file("3840x2160", "hevc", 40_000_000, 2160), 2),
        ]
        radarr = _setup_movies(media_cleaner, movies)
        library = {**LIBRARY, "quality": {"resolutions": ["2160p"]}}

        titles = _titles(media_cleaner.get_ordered_candidates(library, radarr, "movie"))

        assert titles == ["UHD Film"]

    def test_quality_limit_does_not_treat_eight_k_as_four_k(self, media_cleaner):
        movies = [
            radarr_movie("UHD Film", movie_file("3840x2160", "hevc", 40_000_000, 2160), 1),
            radarr_movie("Eight K Film", movie_file("7680x4320", "hevc", 80_000_000, 4320), 2),
        ]
        radarr = _setup_movies(media_cleaner, movies)
        library = {**LIBRARY, "quality": {"resolutions": ["2160p"]}}

        titles = _titles(media_cleaner.get_ordered_candidates(library, radarr, "movie"))

        assert titles == ["UHD Film"]

    def test_exclude_quality_keeps_high_bitrate_files(self, media_cleaner):
        movies = [
            radarr_movie("Encode", movie_file(bitrate=8_000_000), 1),
            radarr_movie("Remux", movie_file(bitrate=45_000_000), 2),
        ]
        radarr = _setup_movies(media_cleaner, movies)
        library = {**LIBRARY, "exclude": {"quality": {"min_bitrate": 40000}}}

        titles = _titles(media_cleaner.get_ordered_candidates(library, radarr, "movie"))

        assert titles == ["Encode"]

    def test_exclude_and_limit_work_together(self, media_cleaner):
        movies = [
            radarr_movie("HD Film", movie_file(), 1),
            radarr_movie("UHD Encode", movie_file("3840x2160", "hevc", 18_000_000, 2160), 2),
            radarr_movie("UHD Remux", movie_file("3840x2160", "hevc", 60_000_000, 2160), 3),
        ]
        radarr = _setup_movies(media_cleaner, movies)
        library = {
            **LIBRARY,
            "quality": {"resolutions": ["2160p"]},
            "exclude": {"quality": {"min_bitrate": 40000}},
        }

        titles = _titles(media_cleaner.get_ordered_candidates(library, radarr, "movie"))

        assert titles == ["UHD Encode"]

    def test_codec_limit_treats_aliases_as_the_same_codec(self, media_cleaner):
        movies = [
            radarr_movie("AVC Film", movie_file(codec="x264"), 1),
            radarr_movie("HEVC Film", movie_file(codec="x265"), 2),
        ]
        radarr = _setup_movies(media_cleaner, movies)
        library = {**LIBRARY, "quality": {"video_codecs": ["hevc"]}}

        titles = _titles(media_cleaner.get_ordered_candidates(library, radarr, "movie"))

        assert titles == ["HEVC Film"]

    def test_fetches_movie_file_when_listing_omits_media_info(self, media_cleaner):
        movie = radarr_movie("UHD Film", None, 1)
        movie["movieFileId"] = 9
        movie["movieFile"] = None
        radarr = _setup_movies(media_cleaner, [movie])
        radarr.get_movie_file.return_value = movie_file("3840x2160", "hevc", 20_000_000, 2160)
        library = {**LIBRARY, "quality": {"resolutions": ["4k"]}}

        titles = _titles(media_cleaner.get_ordered_candidates(library, radarr, "movie"))

        assert titles == ["UHD Film"]
        radarr.get_movie_file.assert_called_once_with(9)

    def test_empty_file_list_is_kept_when_excluding_by_quality(self, media_cleaner):
        movie = radarr_movie("No File Info", None, 1)
        movie["movieFileId"] = 0
        movie["movieFile"] = None
        radarr = _setup_movies(media_cleaner, [movie])
        library = {**LIBRARY, "exclude": {"quality": {"resolutions": ["2160p"]}}}

        titles = _titles(media_cleaner.get_ordered_candidates(library, radarr, "movie"))

        assert titles == []

    def test_unreadable_file_quality_is_kept(self, media_cleaner):
        movie = radarr_movie("Mystery", None, 1)
        movie["movieFileId"] = 9
        movie["movieFile"] = None
        radarr = _setup_movies(media_cleaner, [movie])
        radarr.get_movie_file.side_effect = RuntimeError("radarr down")
        library = {**LIBRARY, "exclude": {"quality": {"resolutions": ["2160p"]}}}

        titles = _titles(media_cleaner.get_ordered_candidates(library, radarr, "movie"))

        assert titles == []


class TestShowLibraryRules:
    def _setup_shows(self, media_cleaner, shows, files_by_id):
        items = [
            MagicMock(
                guid=f"plex://show/{show['id']}", guids=[], ratingKey=show["id"],
                title=show["title"], year=2001, collections=[], genres=[], labels=[],
                studio=None, addedAt=datetime(2015, 1, 1), isPartialObject=lambda: False,
            )
            for show in shows
        ]
        plex_library = MagicMock(key=2, totalSize=len(items))
        plex_library.all.return_value = items
        media_cleaner.get_plex_library = MagicMock(return_value=plex_library)
        media_cleaner.watch_provider = MagicMock()
        media_cleaner.watch_provider.get_activity.return_value = {
            f"plex://show/{show['id']}": {
                "last_watched": datetime.now() - timedelta(days=400),
                "title": show["title"],
                "year": 2001,
            }
            for show in shows
        }
        sonarr = MagicMock()
        sonarr.get_series.return_value = shows
        sonarr.get_episode_files.side_effect = lambda series_id: files_by_id[series_id]
        return sonarr

    def test_show_is_kept_when_any_episode_matches_exclusion(self, media_cleaner):
        shows = [
            {
                "id": 11, "title": "Mixed Show", "year": 2001, "alternateTitles": [],
                "seriesType": "standard", "tvdbId": 11,
                "statistics": {"sizeOnDisk": 100, "episodeFileCount": 2},
            },
            {
                "id": 12, "title": "HD Show", "year": 2001, "alternateTitles": [],
                "seriesType": "standard", "tvdbId": 12,
                "statistics": {"sizeOnDisk": 100, "episodeFileCount": 1},
            },
        ]
        files = {
            11: [movie_file(), movie_file("3840x2160", "hevc", 40_000_000, 2160)],
            12: [movie_file()],
        }
        sonarr = self._setup_shows(media_cleaner, shows, files)
        library = {
            "name": "TV Shows", "sonarr": "Sonarr", "action_mode": "delete",
            "last_watched_threshold": 30, "series_type": "standard",
            "exclude": {"quality": {"resolutions": ["2160p"]}},
        }

        titles = _titles(media_cleaner.get_ordered_candidates(library, sonarr, "show"))

        assert titles == ["HD Show"]

    def test_show_limit_requires_every_episode_to_match(self, media_cleaner):
        shows = [
            {
                "id": 11, "title": "Mixed Show", "year": 2001, "alternateTitles": [],
                "seriesType": "standard", "tvdbId": 11,
                "statistics": {"sizeOnDisk": 100, "episodeFileCount": 2},
            },
            {
                "id": 12, "title": "UHD Show", "year": 2001, "alternateTitles": [],
                "seriesType": "standard", "tvdbId": 12,
                "statistics": {"sizeOnDisk": 100, "episodeFileCount": 1},
            },
        ]
        files = {
            11: [movie_file(), movie_file("3840x2160", "hevc", 40_000_000, 2160)],
            12: [movie_file("3840x2160", "hevc", 40_000_000, 2160)],
        }
        sonarr = self._setup_shows(media_cleaner, shows, files)
        library = {
            "name": "TV Shows", "sonarr": "Sonarr", "action_mode": "delete",
            "last_watched_threshold": 30, "series_type": "standard",
            "quality": {"resolutions": ["2160p"]},
        }

        titles = _titles(media_cleaner.get_ordered_candidates(library, sonarr, "show"))

        assert titles == ["UHD Show"]


def _settings(**library):
    return {
        "plex": {"url": "http://plex.invalid:32400", "token": "token-fiction"},
        "radarr": [{"name": "Radarr", "url": "http://radarr.invalid:7878", "api_key": "key-fiction"}],
        "libraries": [{"name": "Movies", "radarr": "Radarr", "action_mode": "delete", **library}],
    }


def test_schema_accepts_quality_rules():
    DeleterrConfig.model_validate(_settings(
        quality={"resolutions": ["2160p"]},
        exclude={"quality": {"min_bitrate": 40000, "video_codecs": ["hevc"]}},
    ))
    assert find_unknown_keys(_settings(quality={"resolutions": ["2160p"]})) == []


def test_schema_rejects_min_bitrate_above_max():
    with pytest.raises(ValidationError):
        DeleterrConfig.model_validate(_settings(quality={"min_bitrate": 20000, "max_bitrate": 10000}))


def test_startup_rejects_quality_that_is_not_a_mapping():
    errors = check_rules(_settings(quality=["2160p"]))
    assert errors
    assert any("quality" in error.path for error in errors)
