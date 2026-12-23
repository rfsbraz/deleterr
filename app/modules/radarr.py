from app import logger
from app.modules.arr_client import connect_radarr


class DRadarr:
    def __init__(self, radarr_name, radarr_url, radarr_api_key):
        self.quality_profiles = None
        self.tags = None
        self.radarr_url = radarr_url
        self.radarr_api_key = radarr_api_key
        self.radarr_name = radarr_name

        self.instance = connect_radarr(radarr_url, radarr_api_key)

    def __getattr__(self, name):
        """Delegate unknown attributes to the underlying Radarr client.

        This is a safeguard to prevent AttributeError when wrapper methods
        are missing. It logs a warning so developers know to add an explicit
        wrapper method.
        """
        if hasattr(self.instance, name):
            logger.warning(
                "DRadarr.%s() not explicitly defined, delegating to Radarr. "
                "Consider adding an explicit wrapper method.",
                name
            )
            return getattr(self.instance, name)
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")

    def get_movies(self):
        return self.instance.movie.get()

    def get_movie(self, movie_id):
        # tmdb_id is passed through as written so IMDb ids keep the same query as before.
        return self.instance.movie.get(tmdb_id=movie_id)

    def get_tags(self):
        if not self.tags:
            self.tags = self.instance.tag.get()

        return self.tags

    def get_quality_profiles(self):
        if not self.quality_profiles:
            self.quality_profiles = self.instance.quality_profile.get()

        return self.quality_profiles

    def check_movie_has_tags(self, movie, tags):
        movie_tags = movie.get("tags", [])

        # Get the numeric id of all the tags (case-insensitive comparison)
        tags_lower = [t.lower() for t in tags]
        tag_ids = [tag['id'] for tag in self.get_tags() if tag["label"].lower() in tags_lower]

        # See if movie tags and tags have any common elements
        return bool(set(movie_tags) & set(tag_ids))

    def check_movie_has_quality_profiles(self, movie, quality_profiles):
        movie_quality_profile = movie.get("qualityProfileId", [])

        # Get the numeric id of all the tags
        quality_profile_ids = [quality_profile['id'] for quality_profile in self.get_quality_profiles() if quality_profile["name"] in quality_profiles]

        # See if movie tags and tags have any common elements
        return movie_quality_profile in quality_profile_ids

    def get_movie_file(self, movie_file_id):
        """The Radarr movie file, including mediaInfo. Older Radarr versions return a list."""
        result = self.instance.movie_file.get(movie_file_id)
        if isinstance(result, list):
            return result[0] if result else None
        return result

    def get_disk_space(self):
        return self.instance.system.get_diskspace()

    def get_root_folder(self):
        return self.instance.root_folder.get()

    def del_movie(self, movie_id, delete_files=False, add_exclusion=False):
        return self.instance.movie.delete(movie_id, delete_files=delete_files, add_exclusion=add_exclusion)

    def move_movie(self, movie_id, root_folder):
        """Move a movie to another root folder. Radarr's movie editor moves the files."""
        # pyarr 6 has no movie editor helper, same as unmonitor_movie.
        return self.instance.http_utils.request(
            "movie/editor",
            method="PUT",
            json_data={
                "movieIds": [movie_id],
                "rootFolderPath": root_folder,
                "moveFiles": True,
            },
        )

    def get_movie_by_id(self, movie_id):
        return self.instance.movie.get(movie_id)

    def get_commands(self):
        """Recent Radarr commands, including a bulk movie move that is still running."""
        return self.instance.command.get()

    def unmonitor_movie(self, movie_id):
        # pyarr 6 has no movie editor helper, so keep the same bulk-unmonitor call.
        return self.instance.http_utils.request(
            "movie/editor",
            method="PUT",
            json_data={"movieIds": [movie_id], "monitored": False},
        )

    def del_movie_file(self, movie_file_id):
        return self.instance.movie_file.delete(movie_file_id)

    def validate_connection(self):
        try:
            self.instance.system.get_health()
            return True
        except Exception as e:
            logger.debug("Error: %s", e)
        return False
