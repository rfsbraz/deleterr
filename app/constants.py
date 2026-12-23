# Valid sort fields
VALID_SORT_FIELDS = [
    "title",
    "size",
    "release_year",
    "runtime",
    "added_date",
    "rating",
    "seasons",
    "episodes",
    "last_watched",
]

VALID_INSTANCE_TYPES = ["radarr", "sonarr"]

# Valid sort orders
VALID_SORT_ORDERS = ["asc", "desc"]

# Valid action modes
VALID_ACTION_MODES = ["delete", "delete_unmonitor", "move"]

# Unmonitors the item and deletes only its files. The Radarr/Sonarr entry stays.
ACTION_DELETE_UNMONITOR = "delete_unmonitor"

# Moves the item to move.root_folder through Radarr/Sonarr. Files stay playable.
ACTION_MOVE = "move"

SETTINGS_PER_ACTION = {
    "add_list_exclusion_on_delete": ["delete"],
    "move": ["move"],
}

# How long to wait for Radarr/Sonarr to finish moving files before giving up.
MOVE_TIMEOUT_SECONDS = 600
MOVE_POLL_SECONDS = 2

SETTINGS_PER_INSTANCE = {
    "add_list_exclusion_on_delete": ["radarr", "sonarr"],
    "keep_collections_together": ["radarr"],
}

# Key set on a candidate dict when it must be deleted together with other
# Plex collection members (keep_collections_together). The value is the
# collection label shown in logs and notifications.
COLLECTION_GROUP_KEY = "_collection_group"

# Key set on a candidate dict with the rating key of the Plex item the rules
# were checked against. Leaving Soon tags and deletes by this item.
PLEX_RATING_KEY = "_plex_rating_key"
