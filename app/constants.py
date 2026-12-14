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
VALID_ACTION_MODES = ["delete"]

SETTINGS_PER_ACTION = {
    "add_list_exclusion_on_delete": ["delete"],
}

SETTINGS_PER_INSTANCE = {
    "add_list_exclusion_on_delete": ["radarr"],
    "keep_collections_together": ["radarr"],
}

# Key set on a candidate dict when it must be deleted together with other
# Plex collection members (keep_collections_together). The value is the
# collection label shown in logs and notifications.
COLLECTION_GROUP_KEY = "_collection_group"
