from app import logger
from app.modules.arr_client import connect_sonarr


class DSonarr:
    def __init__(self, sonarr_name, sonarr_url, sonarr_api_key):
        self.quality_profiles = None
        self.tags = None
        self.sonarr_url = sonarr_url
        self.sonarr_api_key = sonarr_api_key
        self.sonarr_name = sonarr_name

        self.instance = connect_sonarr(sonarr_url, sonarr_api_key)

    def __getattr__(self, name):
        """Delegate unknown attributes to the underlying Sonarr client.

        This is a safeguard to prevent AttributeError when wrapper methods
        are missing. It logs a warning so developers know to add an explicit
        wrapper method.
        """
        if hasattr(self.instance, name):
            logger.warning(
                "DSonarr.%s() not explicitly defined, delegating to Sonarr. "
                "Consider adding an explicit wrapper method.",
                name
            )
            return getattr(self.instance, name)
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")

    def get_series(self):
        return self.instance.series.get()

    def get_series_by_tvdb(self, tvdb_id):
        return self.instance.series.get(tvdb_id, tvdb=True)

    def get_tags(self):
        if not self.tags:
            self.tags = self.instance.tag.get()

        return self.tags

    def get_quality_profiles(self):
        if not self.quality_profiles:
            self.quality_profiles = self.instance.quality_profile.get()

        return self.quality_profiles

    def check_series_has_tags(self, series, tags):
        series_tags = series.get("tags", [])

        # Get the numeric id of all the tags (case-insensitive comparison)
        tags_lower = [t.lower() for t in tags]
        tag_ids = [tag['id'] for tag in self.get_tags() if tag["label"].lower() in tags_lower]

        # See if series tags and tags have any common elements
        return bool(set(series_tags) & set(tag_ids))

    def check_series_has_quality_profiles(self, series, quality_profiles):
        series_quality_profile = series.get("qualityProfileId", 0)

        # Get the numeric id of all the quality profiles
        quality_profile_ids = [quality_profile['id'] for quality_profile in self.get_quality_profiles() if quality_profile["name"] in quality_profiles]

        # See if series quality profile is in the list
        return series_quality_profile in quality_profile_ids

    def get_disk_space(self):
        return self.instance.system.get_diskspace()

    def get_root_folder(self):
        return self.instance.root_folder.get()

    def move_series(self, series_id, root_folder):
        """Move a series to another root folder. Sonarr's series editor moves the files."""
        return self.instance.series.bulk_update({
            "seriesIds": [series_id],
            "rootFolderPath": root_folder,
            "moveFiles": True,
        })

    def get_series_by_id(self, series_id):
        return self.instance.series.get(series_id)

    def get_episode(self, series_id, series=False):
        if series:
            return self.instance.episode.get(series_id=series_id)
        return self.instance.episode.get(series_id)

    def get_episode_files(self, series_id):
        """Episode files for a series, including mediaInfo Radarr-style quality fields."""
        return self.instance.episode_file.get(series_id=series_id)

    def upd_episode_monitor(self, episode_ids, monitored):
        return self.instance.episode.monitor(episode_ids, monitored)

    def del_episode_file(self, episode_file_id):
        return self.instance.episode_file.delete(episode_file_id)

    def del_series(self, series_id, delete_files=False, add_exclusion=False):
        return self.instance.series.delete(
            series_id, delete_files=delete_files, add_exclusion=add_exclusion
        )

    def unmonitor_series(self, series_id):
        # Sonarr has no partial update here, so send back a fresh copy of the whole series.
        # Seasons are unmonitored too: Sonarr only re-monitors episodes when a season's
        # flag changes, so a later request (e.g. from Seerr) would otherwise download nothing.
        series = self.instance.series.get(series_id)
        series["monitored"] = False
        for season in series.get("seasons", []):
            season["monitored"] = False
        return self.instance.series.update(series)

    def validate_connection(self):
        try:
            self.instance.system.get_health()
            return True
        except Exception as e:
            logger.debug("Error: %s", e)
        return False
