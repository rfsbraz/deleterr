# encoding: utf-8
"""Unit tests for StateManager."""

import json
import os

import pytest

from app.state import (
    StateManager,
    STATE_VERSION,
    find_leaving_soon_state_key_collisions,
    leaving_soon_state_key,
    previous_leaving_soon_state_keys,
    find_ambiguous_leaving_soon_migrations,
)


@pytest.fixture
def state_file(tmp_path):
    """Provide a temporary state file path."""
    return str(tmp_path / ".deleterr_state.json")


@pytest.fixture
def state_manager(state_file):
    """Create a StateManager with a temp file."""
    return StateManager(state_file=state_file)


class TestStateManagerLoadSave:
    """Tests for load/save operations."""

    def test_load_missing_file_returns_empty(self, state_manager):
        """Loading when file doesn't exist returns empty state."""
        state = state_manager.load()
        assert state == {"version": STATE_VERSION, "leaving_soon": {}}

    def test_save_and_load_roundtrip(self, state_manager):
        """Data survives a save/load cycle."""
        state = {
            "version": STATE_VERSION,
            "leaving_soon": {
                "Movies": {
                    "12345": "2026-03-01T13:27:49",
                    "12346": "2026-03-01T13:27:49",
                }
            },
        }
        state_manager.save(state)
        loaded = state_manager.load()
        assert loaded == state

    def test_load_corrupt_json_returns_empty(self, state_file, state_manager):
        """Corrupt JSON file returns empty state."""
        with open(state_file, "w") as f:
            f.write("{not valid json")
        state = state_manager.load()
        assert state == {"version": STATE_VERSION, "leaving_soon": {}}

    def test_load_wrong_version_returns_empty(self, state_file, state_manager):
        """State file with wrong version returns empty state."""
        with open(state_file, "w") as f:
            json.dump({"version": 999, "leaving_soon": {}}, f)
        state = state_manager.load()
        assert state == {"version": STATE_VERSION, "leaving_soon": {}}

    def test_load_non_dict_returns_empty(self, state_file, state_manager):
        """State file with non-dict content returns empty state."""
        with open(state_file, "w") as f:
            json.dump([1, 2, 3], f)
        state = state_manager.load()
        assert state == {"version": STATE_VERSION, "leaving_soon": {}}

    def test_atomic_write_no_partial_file(self, state_file, state_manager):
        """Save creates file atomically — file is complete or absent."""
        state = {
            "version": STATE_VERSION,
            "leaving_soon": {"Movies": {"123": "2026-03-01T00:00:00"}},
        }
        state_manager.save(state)

        # File should exist and be valid JSON
        with open(state_file, "r") as f:
            data = json.load(f)
        assert data == state


class TestStateManagerTaggedDates:
    """Tests for get/set tagged dates."""

    def test_get_tagged_dates_empty(self, state_manager):
        """Returns empty dict for unknown library."""
        assert state_manager.get_tagged_dates("Movies") == {}

    def test_set_and_get_tagged_dates(self, state_manager):
        """Set tagged dates and retrieve them."""
        items = {"12345": "2026-03-01T13:27:49", "12346": "2026-03-01T13:28:00"}
        state_manager.set_tagged_dates("Movies", items)

        result = state_manager.get_tagged_dates("Movies")
        assert result == items

    def test_set_tagged_dates_preserves_existing(self, state_manager):
        """Existing tagged dates are not overwritten by new calls."""
        state_manager.set_tagged_dates("Movies", {"123": "2026-03-01T00:00:00"})
        state_manager.set_tagged_dates("Movies", {"123": "2026-03-08T00:00:00", "456": "2026-03-08T00:00:00"})

        result = state_manager.get_tagged_dates("Movies")
        # Original date for key "123" should be preserved
        assert result["123"] == "2026-03-01T00:00:00"
        # New key should be added
        assert result["456"] == "2026-03-08T00:00:00"

    def test_set_tagged_dates_multiple_libraries(self, state_manager):
        """Different libraries have independent state."""
        state_manager.set_tagged_dates("Movies", {"100": "2026-03-01T00:00:00"})
        state_manager.set_tagged_dates("Anime", {"200": "2026-03-02T00:00:00"})

        assert state_manager.get_tagged_dates("Movies") == {"100": "2026-03-01T00:00:00"}
        assert state_manager.get_tagged_dates("Anime") == {"200": "2026-03-02T00:00:00"}

    def test_set_tagged_dates_converts_key_to_string(self, state_manager):
        """Rating keys passed as int are stored as string."""
        state_manager.set_tagged_dates("Movies", {12345: "2026-03-01T00:00:00"})
        result = state_manager.get_tagged_dates("Movies")
        assert "12345" in result


class TestStateManagerRemoveItems:
    """Tests for removing items from state."""

    def test_remove_items(self, state_manager):
        """Remove specific items from a library."""
        state_manager.set_tagged_dates(
            "Movies",
            {"100": "2026-03-01T00:00:00", "200": "2026-03-01T00:00:00", "300": "2026-03-01T00:00:00"},
        )
        state_manager.remove_items("Movies", ["100", "300"])

        result = state_manager.get_tagged_dates("Movies")
        assert result == {"200": "2026-03-01T00:00:00"}

    def test_remove_items_empty_list(self, state_manager):
        """Removing empty list is a no-op."""
        state_manager.set_tagged_dates("Movies", {"100": "2026-03-01T00:00:00"})
        state_manager.remove_items("Movies", [])
        assert state_manager.get_tagged_dates("Movies") == {"100": "2026-03-01T00:00:00"}

    def test_remove_items_unknown_library(self, state_manager):
        """Removing from non-existent library is a no-op."""
        state_manager.remove_items("NonExistent", ["100"])
        # Should not raise

    def test_remove_all_items_cleans_library(self, state_manager):
        """Removing all items from a library cleans up the entry."""
        state_manager.set_tagged_dates("Movies", {"100": "2026-03-01T00:00:00"})
        state_manager.remove_items("Movies", ["100"])

        state = state_manager.load()
        assert "Movies" not in state.get("leaving_soon", {})


class TestStateManagerCleanup:
    """Tests for cleanup_library."""

    def test_cleanup_removes_stale_entries(self, state_manager):
        """Entries not in active set are removed."""
        state_manager.set_tagged_dates(
            "Movies",
            {"100": "2026-03-01T00:00:00", "200": "2026-03-01T00:00:00", "300": "2026-03-01T00:00:00"},
        )
        state_manager.cleanup_library("Movies", active_rating_keys={"200"})

        result = state_manager.get_tagged_dates("Movies")
        assert result == {"200": "2026-03-01T00:00:00"}

    def test_cleanup_empty_library_is_noop(self, state_manager):
        """Cleanup on library with no state is a no-op."""
        state_manager.cleanup_library("Movies", active_rating_keys=set())

    def test_cleanup_accepts_int_keys(self, state_manager):
        """Active keys can be int or str."""
        state_manager.set_tagged_dates("Movies", {"100": "2026-03-01T00:00:00"})
        state_manager.cleanup_library("Movies", active_rating_keys={100})

        result = state_manager.get_tagged_dates("Movies")
        assert result == {"100": "2026-03-01T00:00:00"}


SAMPLE = {
    "version": STATE_VERSION,
    "leaving_soon": {"Movies": {"12345": "2026-03-01T13:27:49"}},
}


class TestStateBackupAndRecovery:
    """A bad state file is recovered from the backup instead of wiping timers (#295)."""

    def test_save_keeps_a_backup(self, state_file, state_manager):
        state_manager.save(SAMPLE)
        with open(state_file + ".bak", encoding="utf-8") as f:
            assert json.load(f) == SAMPLE

    def test_corrupt_file_is_recovered_from_backup(self, state_file, state_manager):
        state_manager.save(SAMPLE)
        with open(state_file, "w") as f:
            f.write("{not valid json")
        assert state_manager.load() == SAMPLE

    def test_non_dict_file_is_recovered_from_backup(self, state_file, state_manager):
        state_manager.save(SAMPLE)
        with open(state_file, "w") as f:
            json.dump([1, 2, 3], f)
        assert state_manager.load() == SAMPLE

    def test_corrupt_backup_falls_back_to_empty(self, state_file, state_manager):
        for path in (state_file, state_file + ".bak"):
            with open(path, "w") as f:
                f.write("{not valid json")
        assert state_manager.load() == {"version": STATE_VERSION, "leaving_soon": {}}

    def test_missing_file_is_recovered_from_backup(self, state_file, state_manager):
        state_manager.save(SAMPLE)
        os.remove(state_file)
        assert state_manager.load() == SAMPLE

    def test_reset_logs_an_error_and_save_keeps_the_unreadable_file(
        self, state_file, state_manager, caplog
    ):
        with open(state_file, "w") as f:
            f.write("{not valid json")
        with caplog.at_level("ERROR"):
            state = state_manager.load()
        assert "leaving soon timers" in caplog.text
        state_manager.save(state)
        assert kept_files(state_file) == {
            os.path.basename(state_file): "{not valid json"
        }

    def test_load_does_not_change_files(self, state_file, state_manager):
        for path in (state_file, state_file + ".bak"):
            with open(path, "w") as f:
                f.write("{not valid json")
        before = sorted(os.listdir(os.path.dirname(state_file)))
        state_manager.load()
        assert sorted(os.listdir(os.path.dirname(state_file))) == before

    def test_newer_version_is_kept_when_recovering_from_backup(
        self, state_file, state_manager
    ):
        state_manager.save(SAMPLE)
        newer = {"version": STATE_VERSION + 1, "leaving_soon": {"Movies": {"1": "x"}}}
        with open(state_file, "w") as f:
            json.dump(newer, f)
        state = state_manager.load()
        assert state == SAMPLE
        state_manager.save(state)
        kept = kept_files(state_file)
        assert json.loads(kept[os.path.basename(state_file)]) == newer

    def test_unusable_backup_is_kept_too(self, state_file, state_manager):
        newer = {"version": STATE_VERSION + 1, "leaving_soon": {}}
        for path in (state_file, state_file + ".bak"):
            with open(path, "w") as f:
                json.dump(newer, f)
        state_manager.save(state_manager.load())
        assert set(kept_files(state_file)) == {
            os.path.basename(state_file),
            os.path.basename(state_file) + ".bak",
        }


def kept_files(state_file):
    """{original name: content} of the files set aside as .reset-<date>."""
    folder = os.path.dirname(state_file)
    kept = {}
    for name in os.listdir(folder):
        if ".reset-" in name:
            with open(os.path.join(folder, name)) as f:
                kept[name.split(".reset-")[0]] = f.read()
    return kept


class TestStateMigration:
    """A STATE_VERSION bump migrates old files instead of wiping them (#295)."""

    def test_old_version_is_migrated(self, state_file, state_manager, monkeypatch):
        from app import state as state_module

        def v2_to_v3(data):
            data["leaving_soon"] = {
                lib: {k: {"tagged": ts} for k, ts in items.items()}
                for lib, items in data["leaving_soon"].items()
            }
            return data

        with open(state_file, "w") as f:
            json.dump({"version": 2, "leaving_soon": {"Movies": {"1": "t"}}}, f)
        monkeypatch.setattr(state_module, "STATE_VERSION", 3)
        monkeypatch.setattr(state_module, "MIGRATIONS", {2: v2_to_v3})
        assert state_manager.load() == {
            "version": 3,
            "leaving_soon": {"Movies": {"1": {"tagged": "t"}}},
        }

    def test_missing_migration_does_not_wipe(self, state_file, state_manager, monkeypatch):
        from app import state as state_module

        with open(state_file, "w") as f:
            json.dump({"version": 2, "leaving_soon": {"Movies": {"1": "t"}}}, f)
        monkeypatch.setattr(state_module, "STATE_VERSION", 3)
        monkeypatch.setattr(state_module, "MIGRATIONS", {})
        state = state_manager.load()
        assert state["leaving_soon"] == {}
        state_manager.save(state)
        assert list(kept_files(state_file)) == [os.path.basename(state_file)]

    def test_v1_migration_preserves_existing_timers(self, state_file, state_manager):
        """STATE_VERSION 1 files keep their library-name timers after upgrade (#452)."""
        v1 = {
            "version": 1,
            "leaving_soon": {
                "Movies": {"100": "2026-03-01T13:27:49", "200": "2026-03-02T10:00:00"},
                "TV Shows": {"300": "2026-03-03T08:00:00"},
            },
        }
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(v1, f)

        loaded = state_manager.load()
        assert loaded["version"] == STATE_VERSION
        assert loaded["leaving_soon"] == v1["leaving_soon"]
        assert state_manager.get_tagged_dates("Movies") == v1["leaving_soon"]["Movies"]
        assert state_manager.get_tagged_dates("TV Shows") == v1["leaving_soon"]["TV Shows"]


class TestLeavingSoonStateKey:
    """Per-rule state keys isolate multiple rules on the same Plex library (#452)."""

    def test_single_rule_uses_library_name(self):
        library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "standard",
            "leaving_soon": {"duration": "7d"},
        }
        assert leaving_soon_state_key(library, [library]) == "TV Shows"

    def test_explicit_id_wins(self):
        library = {
            "id": "tv-daily",
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "daily",
            "leaving_soon": {"duration": "3d"},
        }
        peers = [
            library,
            {
                "name": "TV Shows",
                "sonarr": "Sonarr",
                "series_type": "standard",
                "leaving_soon": {"duration": "7d"},
            },
        ]
        assert leaving_soon_state_key(library, peers) == "tv-daily"

    def test_multi_rule_disambiguates_by_series_type(self):
        standard = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "standard",
            "leaving_soon": {"batch_size": 10, "duration": "7d"},
        }
        daily = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "daily",
            "leaving_soon": {"batch_size": 5, "duration": "3d"},
        }
        libraries = [standard, daily]
        assert leaving_soon_state_key(standard, libraries) == (
            "TV Shows::sonarr=Sonarr::series_type=standard"
        )
        assert leaving_soon_state_key(daily, libraries) == (
            "TV Shows::sonarr=Sonarr::series_type=daily"
        )

    def test_multi_rule_disambiguates_by_radarr_instance(self):
        hd = {
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"duration": "7d"},
        }
        uhd = {
            "name": "Movies",
            "radarr": "Radarr 4K",
            "leaving_soon": {"duration": "14d"},
        }
        libraries = [hd, uhd]
        assert leaving_soon_state_key(hd, libraries) == "Movies::radarr=Radarr"
        assert leaving_soon_state_key(uhd, libraries) == "Movies::radarr=Radarr 4K"

    def test_identical_fingerprints_share_key_until_ids_disambiguate(self):
        """List position is never a state key; colliding fingerprints need unique ids."""
        first = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "standard",
            "leaving_soon": {"batch_size": 10, "duration": "7d"},
        }
        second = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "standard",
            "leaving_soon": {"batch_size": 5, "duration": "3d"},
        }
        libraries = [first, second]
        fingerprint = "TV Shows::sonarr=Sonarr::series_type=standard"
        assert leaving_soon_state_key(first, libraries) == fingerprint
        assert leaving_soon_state_key(second, libraries) == fingerprint
        assert find_leaving_soon_state_key_collisions(libraries)

        first["id"] = "tv-a"
        second["id"] = "tv-b"
        assert leaving_soon_state_key(first, libraries) == "tv-a"
        assert leaving_soon_state_key(second, libraries) == "tv-b"
        assert find_leaving_soon_state_key_collisions(libraries) == []

    def test_previous_keys_include_fingerprint_when_sibling_removed(self):
        library = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "daily",
            "leaving_soon": {"duration": "3d"},
        }
        assert previous_leaving_soon_state_keys(library, [library]) == [
            "TV Shows::sonarr=Sonarr::series_type=daily"
        ]

    def test_previous_keys_include_name_for_explicit_id_sole_rule(self):
        library = {
            "id": "movies-hd",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"duration": "7d"},
        }
        assert previous_leaving_soon_state_keys(library, [library]) == [
            "Movies::radarr=Radarr",
            "Movies",
        ]

    def test_previous_keys_skip_buckets_owned_by_another_rule(self):
        movies = {
            "id": "movies-hd",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"duration": "7d"},
        }
        tv = {
            "id": "Movies",
            "name": "TV",
            "radarr": "Radarr",
            "leaving_soon": {"duration": "7d"},
        }
        assert "Movies" not in previous_leaving_soon_state_keys(movies, [movies, tv])

    def test_previous_keys_omit_shared_name_while_siblings_exist(self):
        standard = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "standard",
            "leaving_soon": {"duration": "7d"},
        }
        daily = {
            "name": "TV Shows",
            "sonarr": "Sonarr",
            "series_type": "daily",
            "leaving_soon": {"duration": "3d"},
        }
        assert previous_leaving_soon_state_keys(standard, [standard, daily]) == []


class TestLeavingSoonStateKeyCollisions:
    def test_duplicate_ids_are_rejected(self):
        libraries = [
            {
                "id": "shared",
                "name": "Movies",
                "radarr": "Radarr",
                "leaving_soon": {"duration": "7d"},
            },
            {
                "id": "shared",
                "name": "Movies",
                "radarr": "Radarr 4K",
                "leaving_soon": {"duration": "14d"},
            },
        ]
        errors = find_leaving_soon_state_key_collisions(libraries)
        assert errors
        assert any("state key" in e or "same 'id'" in e for e in errors)

    def test_explicit_id_colliding_with_library_name_is_rejected(self):
        libraries = [
            {
                "name": "TV",
                "radarr": "Radarr",
                "leaving_soon": {"duration": "7d"},
            },
            {
                "id": "TV",
                "name": "Movies",
                "radarr": "Radarr",
                "leaving_soon": {"duration": "7d"},
            },
        ]
        errors = find_leaving_soon_state_key_collisions(libraries)
        assert errors
        assert any("TV" in e for e in errors)

    def test_same_instance_without_ids_is_rejected(self):
        libraries = [
            {
                "name": "Movies",
                "radarr": "Radarr",
                "leaving_soon": {"duration": "7d"},
            },
            {
                "name": "Movies",
                "radarr": "Radarr",
                "leaving_soon": {"duration": "3d"},
            },
        ]
        errors = find_leaving_soon_state_key_collisions(libraries)
        assert errors
        assert any("unique 'id'" in e for e in errors)

    def test_two_rules_cannot_adopt_the_same_live_fingerprint(self):
        """A fingerprint bucket must not be claimed by two newly id'd rules."""
        hd_a = {
            "id": "movies-hd-a",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"duration": "7d"},
        }
        hd_b = {
            "id": "movies-hd-b",
            "name": "Movies",
            "radarr": "Radarr",
            "leaving_soon": {"duration": "3d"},
        }
        uhd = {
            "name": "Movies",
            "radarr": "Radarr 4K",
            "leaving_soon": {"duration": "14d"},
        }
        libraries = [hd_a, hd_b, uhd]
        fingerprint = "Movies::radarr=Radarr"
        assert previous_leaving_soon_state_keys(hd_a, libraries) == []
        assert previous_leaving_soon_state_keys(hd_b, libraries) == []
        errors = find_ambiguous_leaving_soon_migrations(
            libraries, {fingerprint: {"100": "2026-03-01T00:00:00"}}
        )
        assert errors
        assert fingerprint in errors[0]
        assert find_ambiguous_leaving_soon_migrations(libraries, {}) == []


class TestMultiRuleStateIsolation:
    """Rules that share a Plex library name must not share state buckets (#452)."""

    def test_set_and_get_are_isolated_per_rule(self, state_manager):
        key_a = "TV Shows::sonarr=Sonarr::series_type=standard"
        key_b = "TV Shows::sonarr=Sonarr::series_type=daily"
        state_manager.set_tagged_dates(key_a, {"100": "2026-03-01T00:00:00"})
        state_manager.set_tagged_dates(key_b, {"200": "2026-03-02T00:00:00"})

        assert state_manager.get_tagged_dates(key_a) == {"100": "2026-03-01T00:00:00"}
        assert state_manager.get_tagged_dates(key_b) == {"200": "2026-03-02T00:00:00"}
        assert state_manager.get_tagged_dates("TV Shows") == {}

    def test_remove_does_not_affect_sibling_rule(self, state_manager):
        key_a = "TV Shows::sonarr=Sonarr::series_type=standard"
        key_b = "TV Shows::sonarr=Sonarr::series_type=daily"
        state_manager.set_tagged_dates(key_a, {"100": "2026-03-01T00:00:00"})
        state_manager.set_tagged_dates(key_b, {"200": "2026-03-02T00:00:00"})

        state_manager.remove_items(key_a, ["100"])

        assert state_manager.get_tagged_dates(key_a) == {}
        assert state_manager.get_tagged_dates(key_b) == {"200": "2026-03-02T00:00:00"}

    def test_cleanup_does_not_affect_sibling_rule(self, state_manager):
        key_a = "TV Shows::sonarr=Sonarr::series_type=standard"
        key_b = "TV Shows::sonarr=Sonarr::series_type=daily"
        state_manager.set_tagged_dates(
            key_a, {"100": "2026-03-01T00:00:00", "101": "2026-03-01T00:00:00"}
        )
        state_manager.set_tagged_dates(key_b, {"200": "2026-03-02T00:00:00"})

        state_manager.cleanup_library(key_a, active_rating_keys={"100"})

        assert state_manager.get_tagged_dates(key_a) == {"100": "2026-03-01T00:00:00"}
        assert state_manager.get_tagged_dates(key_b) == {"200": "2026-03-02T00:00:00"}

    def test_adopt_legacy_entries_splits_shared_v1_bucket(self, state_manager):
        """Multi-rule upgrade claims own timers from the shared library-name bucket."""
        state_manager.set_tagged_dates(
            "TV Shows",
            {
                "100": "2026-03-01T00:00:00",
                "200": "2026-03-02T00:00:00",
                "300": "2026-03-03T00:00:00",
            },
        )
        key_a = "TV Shows::sonarr=Sonarr::series_type=standard"
        key_b = "TV Shows::sonarr=Sonarr::series_type=daily"

        adopted_a = state_manager.adopt_legacy_entries(key_a, "TV Shows", {100, 300})
        adopted_b = state_manager.adopt_legacy_entries(key_b, "TV Shows", {200})

        assert adopted_a == {
            "100": "2026-03-01T00:00:00",
            "300": "2026-03-03T00:00:00",
        }
        assert adopted_b == {"200": "2026-03-02T00:00:00"}
        assert state_manager.get_tagged_dates(key_a) == adopted_a
        assert state_manager.get_tagged_dates(key_b) == adopted_b
        assert state_manager.get_tagged_dates("TV Shows") == {}

    def test_adopt_legacy_preserves_existing_rule_timestamps(self, state_manager):
        key_a = "TV Shows::sonarr=Sonarr::series_type=standard"
        state_manager.set_tagged_dates(key_a, {"100": "2026-01-01T00:00:00"})
        state_manager.set_tagged_dates("TV Shows", {"100": "2026-03-01T00:00:00"})

        state_manager.adopt_legacy_entries(key_a, "TV Shows", {100})

        # Existing per-rule timestamp wins over the legacy copy.
        assert state_manager.get_tagged_dates(key_a) == {"100": "2026-01-01T00:00:00"}
        assert state_manager.get_tagged_dates("TV Shows") == {}

    def test_single_rule_key_skips_adoption(self, state_manager):
        state_manager.set_tagged_dates("Movies", {"100": "2026-03-01T00:00:00"})
        adopted = state_manager.adopt_legacy_entries("Movies", "Movies", {100})
        assert adopted == {}
        assert state_manager.get_tagged_dates("Movies") == {"100": "2026-03-01T00:00:00"}

    def test_resolve_tagged_dates_adopts_fingerprint_when_sibling_removed(self, state_manager):
        fingerprint = "TV Shows::sonarr=Sonarr::series_type=daily"
        state_manager.set_tagged_dates(fingerprint, {"200": "2026-03-02T00:00:00"})

        tagged = state_manager.resolve_tagged_dates(
            "TV Shows", previous_keys=[fingerprint], persist=True
        )

        assert tagged == {"200": "2026-03-02T00:00:00"}
        assert state_manager.get_tagged_dates("TV Shows") == tagged
        assert state_manager.get_tagged_dates(fingerprint) == {}

    def test_memory_session_shares_adoptions_without_writing(self, state_manager, state_file):
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "version": STATE_VERSION,
                    "leaving_soon": {"Movies": {"100": "2026-03-01T00:00:00"}},
                },
                f,
            )
        before = open(state_file, "rb").read()
        state_manager.begin_memory_session()
        adopted = state_manager.adopt_legacy_entries(
            "movies-7d", "Movies", {"100"}, persist=True
        )
        assert adopted == {"100": "2026-03-01T00:00:00"}
        assert state_manager.get_tagged_dates("movies-7d") == adopted
        assert state_manager.get_tagged_dates("Movies") == {}
        assert open(state_file, "rb").read() == before

    def test_resolve_tagged_dates_dry_run_does_not_persist(self, state_manager, state_file):
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "version": STATE_VERSION,
                    "leaving_soon": {"Movies": {"100": "2026-03-01T00:00:00"}},
                },
                f,
            )
        before = open(state_file, "rb").read()

        tagged = state_manager.resolve_tagged_dates(
            "movies-hd", previous_keys=["Movies"], persist=False
        )

        assert tagged == {"100": "2026-03-01T00:00:00"}
        assert open(state_file, "rb").read() == before
        assert state_manager.get_tagged_dates("movies-hd") == {}
        assert state_manager.get_tagged_dates("Movies") == {"100": "2026-03-01T00:00:00"}
