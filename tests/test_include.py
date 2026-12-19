"""Force-delete rules: the library include section (#464). Plex, Radarr and Sonarr are faked, titles are made up."""

import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.config import Config
from app.deleterr import Deleterr
from app.inclusions import InclusionIndex
from app.media_cleaner import MediaCleaner
from app.modules.radarr import DRadarr
from app.modules.sonarr import DSonarr
from app.report import DryRunReport
from app.schema import find_unknown_keys
from app.validate import check_rules

NOW = datetime.now()
ARR_TAGS = [{"id": 7, "label": "remove"}, {"id": 8, "label": "keep"}]
REMOVE, KEEP = 7, 8


def film(key, name, added=900, watched=None, labels=(), tags=(), genres=(), size=None):
    """A title in Plex and in Radarr or Sonarr. added and watched are days ago, tags are Arr tag ids."""
    return {"key": key, "name": name, "added": added, "watched": watched, "labels": labels,
            "tags": list(tags), "genres": genres, "size": size or 1000 * key}


def movies_library(**rules):
    return {"name": "Films", "radarr": "Radarr Test", "action_mode": "delete",
            "last_watched_threshold": 180, "added_at_threshold": 30,
            "max_actions_per_run": 10, "preview_next": 0, **rules}


def plex_item(t):
    return MagicMock(
        guid=f"plex://item/{t['key']}", guids=[], ratingKey=t["key"], title=t["name"], year=2001,
        collections=[], genres=[MagicMock(tag=g) for g in t["genres"]], labels=[MagicMock(tag=label) for label in t["labels"]],
        studio=None, addedAt=NOW - timedelta(days=t["added"]), isPartialObject=lambda: False,
    )


def label_choices(items):
    """One filter choice per label title. Keys are ids, as Plex returns them."""
    titles = []
    for item in items:
        for tag in item.labels:
            if tag.tag.lower() not in {title.lower() for title in titles}:
                titles.append(tag.tag)
    return [SimpleNamespace(title=title, key=str(index + 1)) for index, title in enumerate(titles)]


def labelled(items, choices):
    """PlexAPI matches a label string against the choice id or the title, without case."""
    def search(label):
        if isinstance(label, str):
            hit = next((c for c in choices if label.lower() in {str(c.key).lower(), c.title.lower()}), None)
            name = hit.title if hit else label
        else:
            name = label.title
        return [i for i in items if name.lower() in {tag.tag.lower() for tag in i.labels}]
    return search


def build(library, titles, dry_run=True):
    """A Deleterr's services the way main() builds them, with Plex and the Arr faked."""
    config = MagicMock(settings={
        "dry_run": dry_run,
        "plex": {"url": "http://plex.invalid", "token": "t"},
        "radarr": [{"name": "Radarr Test", "url": "http://radarr.invalid", "api_key": "k"}],
        "sonarr": [{"name": "Sonarr Test", "url": "http://sonarr.invalid", "api_key": "k"}],
        "libraries": [library],
    })
    items = [plex_item(t) for t in titles]
    plex_library = MagicMock(key=1, totalSize=len(items))
    plex_library.all.return_value = items
    choices = label_choices(items)
    plex_library.listFilterChoices.return_value = choices
    plex_library.search.side_effect = labelled(items, choices)
    arr = MagicMock()
    arr.get_disk_space.return_value = []
    arr.get_tags.return_value = ARR_TAGS
    arr.check_movie_has_tags.side_effect = lambda movie, tags: DRadarr.check_movie_has_tags(arr, movie, tags)
    arr.check_series_has_tags.side_effect = lambda series, tags: DSonarr.check_series_has_tags(arr, series, tags)
    media = [
        {"id": t["key"], "title": t["name"], "sortTitle": t["name"].lower(), "year": 2001, "alternateTitles": [],
         "tags": t["tags"], "movieFileId": 1, "sizeOnDisk": t["size"], "path": f"/media/{t['name']}",
         "seriesType": "standard", "statistics": {"sizeOnDisk": t["size"], "episodeFileCount": 1}}
        for t in titles
    ]
    arr.get_movies.return_value = media
    arr.get_series.return_value = media
    with patch("app.media_cleaner.PlexServer"), patch("app.modules.plex_watch_provider.PlexServer"):
        cleaner = MediaCleaner(config)
    cleaner.get_plex_library = MagicMock(return_value=plex_library)
    cleaner.watch_provider = MagicMock()
    cleaner.watch_provider.get_activity.return_value = {
        f"plex://item/{t['key']}": {"last_watched": NOW - timedelta(days=t["watched"]), "title": t["name"], "year": 2001}
        for t in titles if t["watched"] is not None
    }
    return config, cleaner, arr, plex_library


def run(library, titles, death_row=(), dry_run=True, setup=None):
    """One Deleterr run. Returns the library's report and the faked Arr and Plex library."""
    config, cleaner, arr, plex_library = build(library, titles, dry_run=dry_run)
    if setup:
        setup(cleaner, arr, plex_library)
    items = {i.title: i for i in plex_library.all.return_value}
    plex = MagicMock()
    plex.get_library.return_value = plex_library
    plex.get_collection.return_value.items.return_value = [items[name] for name in death_row]
    plex.find_item.side_effect = lambda library, title=None, **ids: items.get(title)
    report = DryRunReport() if dry_run else None
    with patch("app.deleterr.MediaCleaner", return_value=cleaner), \
            patch("app.deleterr.PlexMediaServer", return_value=plex), patch("app.deleterr.StateManager"), \
            patch("app.deleterr.NotificationManager"), \
            patch("app.deleterr.DRadarr", return_value=arr), patch("app.deleterr.DSonarr", return_value=arr):
        instance = Deleterr(config, report=report)
    assert instance.library_failures == []
    films = report.to_dict()["libraries"][0] if report else None
    return films, arr, plex_library


def parts_in_one_collection(cleaner, arr, plex_library):
    collection = MagicMock(title="Saga")
    collection.items.return_value = [i for i in plex_library.all.return_value if i.title.startswith("Part")]
    plex_library.collections.return_value = [collection]


def catalogue_items(plex_library):
    return plex_library.all.return_value


def titles(entries):
    return [e["title"] for e in entries]


def kept(films):
    return {k["title"]: k["rule"] for k in films["kept"]}


# One title each rule would keep, one that qualifies anyway, and one with no rule against it.
CATALOGUE = [
    film(1, "Recent Drama", watched=10, labels=["remove"]),
    film(2, "New Arrival", added=3, labels=["remove"]),
    film(3, "Old Western", watched=400),
    film(4, "Recent Comedy", watched=5),
]


class TestThresholdsDoNotApply:
    def test_a_labelled_title_skips_last_watched_and_added_at_thresholds(self):
        films, _, _ = run(movies_library(include={"plex_labels": ["remove"]}), CATALOGUE)

        assert titles(films["would_delete"]) == ["New Arrival", "Recent Drama", "Old Western"]
        assert kept(films) == {"Recent Comedy": "last_watched_threshold"}

    def test_without_the_label_the_same_titles_are_kept(self):
        films, _, _ = run(movies_library(), CATALOGUE)

        assert titles(films["would_delete"]) == ["Old Western"]
        assert kept(films) == {
            "Recent Drama": "last_watched_threshold", "New Arrival": "added_at_threshold",
            "Recent Comedy": "last_watched_threshold",
        }

    @pytest.mark.parametrize("watch_status, protected", [("watched", "New Arrival"), ("unwatched", "Recent Drama")])
    def test_a_labelled_title_skips_watch_status(self, watch_status, protected):
        library = movies_library(watch_status=watch_status, include={"plex_labels": ["remove"]})

        films, _, _ = run(library, CATALOGUE)

        assert protected in titles(films["would_delete"])

    def test_a_labelled_title_just_watched_is_not_kept_by_its_own_collection(self):
        catalogue = [film(1, "Part One"), film(2, "Part Two", watched=5, labels=["remove"]), film(3, "Old Western", watched=400)]
        library = movies_library(apply_last_watch_threshold_to_collections=True, include={"plex_labels": ["remove"]})

        films, _, _ = run(library, catalogue, setup=parts_in_one_collection)

        assert titles(films["would_delete"]) == ["Part Two", "Old Western"]
        assert kept(films) == {"Part One": "apply_last_watch_threshold_to_collections"}

    def test_label_matching_ignores_case(self):
        catalogue = [film(1, "Recent Drama", watched=10, labels=["Remove"])]

        films, _, _ = run(movies_library(include={"plex_labels": ["REMOVE"]}), catalogue)

        assert titles(films["would_delete"]) == ["Recent Drama"]
        assert films["would_delete"][0]["matched"][0]["value"] == "REMOVE"

    def test_a_radarr_tag_includes_a_movie(self):
        catalogue = [film(1, "Recent Drama", watched=10, tags=[REMOVE]), film(2, "Recent Comedy", watched=5, tags=[KEEP])]

        films, _, _ = run(movies_library(include={"radarr": {"tags": ["Remove"]}}), catalogue)

        assert titles(films["would_delete"]) == ["Recent Drama"]
        assert films["would_delete"][0]["matched"] == [
            {"rule": "include.radarr.tags", "value": "Remove", "detail": "included by Radarr tag 'Remove'"},
        ]

    def test_a_sonarr_tag_includes_a_show(self):
        library = {"name": "Series", "sonarr": "Sonarr Test", "action_mode": "delete",
                   "last_watched_threshold": 180, "include": {"sonarr": {"tags": ["remove"]}}}
        catalogue = [film(1, "Recent Show", watched=10, tags=[REMOVE]), film(2, "Other Show", watched=5)]

        films, _, _ = run(library, catalogue)

        assert (films["type"], titles(films["would_delete"])) == ("show", ["Recent Show"])
        assert films["would_delete"][0]["matched"][0]["detail"] == "included by Sonarr tag 'remove'"
        assert kept(films) == {"Other Show": "last_watched_threshold"}

    def test_the_report_names_the_label_instead_of_the_thresholds(self):
        films, _, _ = run(movies_library(include={"plex_labels": ["remove"]}), CATALOGUE)

        matched = {e["title"]: e["matched"] for e in films["would_delete"]}
        assert matched["Recent Drama"] == [
            {"rule": "include.plex_labels", "value": "remove", "detail": "included by label 'remove'"},
        ]
        assert [m["rule"] for m in matched["Old Western"]] == ["last_watched_threshold", "added_at_threshold"]

    def test_the_log_says_the_thresholds_do_not_apply(self, caplog):
        with caplog.at_level(logging.INFO, logger="deleterr"):
            run(movies_library(include={"plex_labels": ["remove"]}), CATALOGUE)

        assert "Recent Drama is included by label 'remove', so the watch and age thresholds do not apply" in caplog.text


class TestExclusionsStillWin:
    def test_a_keep_label_beats_a_remove_label(self):
        catalogue = [film(1, "Family Favourite", watched=10, labels=["remove", "keep"]), film(2, "Old Western", watched=400)]
        library = movies_library(include={"plex_labels": ["remove"]}, exclude={"plex_labels": ["keep"]})

        films, _, _ = run(library, catalogue)

        assert titles(films["would_delete"]) == ["Old Western"]
        assert kept(films) == {"Family Favourite": "exclude.plex_labels"}

    def test_a_radarr_keep_tag_beats_a_radarr_remove_tag(self):
        catalogue = [film(1, "Family Favourite", watched=10, tags=[REMOVE, KEEP]), film(2, "Old Western", watched=400)]
        library = movies_library(include={"radarr": {"tags": ["remove"]}}, exclude={"radarr": {"tags": ["keep"]}})

        films, _, _ = run(library, catalogue)

        assert kept(films) == {"Family Favourite": "exclude.radarr"}

    @pytest.mark.parametrize("lists, rule", [
        ({"trakt_movies": {501: {"list": "favourites"}}}, "exclude.trakt"),
        ({"mdblist_items": {501: {"list": "favourites"}}}, "exclude.mdblist"),
        ({"imdb_items": {"tt0000501": {"list": "ls1"}}}, "exclude.imdb"),
    ])
    def test_an_exclusion_list_beats_a_remove_label(self, lists, rule):
        library = movies_library(include={"plex_labels": ["remove"]})
        _, cleaner, arr, plex_library = build(library, CATALOGUE[:1])
        cleaner.report = DryRunReport()
        media = arr.get_movies.return_value
        media[0].update(tmdbId=501, imdbId="tt0000501")

        candidates = list(cleaner.process_library_rules(
            library, plex_library, media, cleaner.watch_provider.get_activity.return_value,
            radarr_instance=arr, **{"trakt_movies": {}, **lists},
        ))

        assert candidates == []
        cleaner.report.add_library(library, "movie", "Radarr Test", [], [])
        assert kept(cleaner.report.to_dict()["libraries"][0]) == {"Recent Drama": rule}

    def test_keep_collections_together_keeps_an_included_title_whose_collection_does_not_qualify(self):
        catalogue = [film(1, "Part One", watched=5), film(2, "Part Two", watched=5, labels=["remove"]), film(3, "Old Western", watched=400)]
        library = movies_library(keep_collections_together=True, include={"plex_labels": ["remove"]})

        films, _, _ = run(library, catalogue, setup=parts_in_one_collection)

        assert titles(films["would_delete"]) == ["Old Western"]
        assert kept(films) == {"Part One": "last_watched_threshold", "Part Two": "keep_collections_together"}


class TestFirstInLine:
    def test_included_titles_come_before_the_sort_order_and_keep_it_among_themselves(self):
        catalogue = [
            film(1, "Alpha", watched=400, size=10), film(2, "Bravo", watched=400, labels=["remove"], size=20),
            film(3, "Charlie", watched=400, size=30), film(4, "Delta", watched=400, tags=[REMOVE], size=40),
        ]
        library = movies_library(sort={"field": "size", "order": "asc"},
                                 include={"plex_labels": ["remove"], "radarr": {"tags": ["remove"]}})

        films, _, _ = run(library, catalogue)

        assert titles(films["would_delete"]) == ["Bravo", "Delta", "Alpha", "Charlie"]

    def test_included_titles_count_toward_max_actions_per_run(self):
        catalogue = [film(k, name, watched=400, labels=["remove"] if k > 1 else ()) for k, name in
                     [(1, "Alpha"), (2, "Bravo"), (3, "Charlie"), (4, "Delta")]]
        library = movies_library(max_actions_per_run=2, preview_next=1, include={"plex_labels": ["remove"]})

        films, _, _ = run(library, catalogue)

        assert titles(films["would_delete"]) == ["Bravo", "Charlie"]
        assert titles(films["next_up"]) == ["Delta"]

    def test_a_live_run_deletes_the_included_title_from_radarr(self):
        catalogue = [film(1, "Recent Drama", watched=10, labels=["remove"]), film(2, "Recent Comedy", watched=5)]

        _, arr, _ = run(movies_library(include={"plex_labels": ["remove"]}), catalogue, dry_run=False)

        assert [c.args[0] for c in arr.del_movie.call_args_list] == [1]


class TestLeavingSoon:
    LIBRARY = movies_library(leaving_soon={"batch_size": 2, "collection": {"name": "Leaving Soon"}},
                             include={"plex_labels": ["remove"]})
    TITLES = [
        film(1, "Alpha", watched=400), film(2, "Bravo", watched=400),
        film(3, "Recent Drama", watched=10, labels=["remove"]),
    ]

    def test_an_included_title_enters_the_batch_first_and_counts_toward_batch_size(self):
        films, _, _ = run(self.LIBRARY, self.TITLES)

        assert titles(films["would_delete"]) == []
        assert titles(films["next_up"]) == ["Recent Drama", "Alpha"]

    def test_the_next_run_deletes_it_while_it_still_has_the_label(self):
        films, _, _ = run(self.LIBRARY, self.TITLES, death_row=["Recent Drama"])

        assert titles(films["would_delete"]) == ["Recent Drama"]
        assert films["would_delete"][0]["matched"][0]["rule"] == "include.plex_labels"

    def test_removing_the_label_before_the_next_run_saves_it(self):
        unlabelled = [film(3, "Recent Drama", watched=10) if t["key"] == 3 else t for t in self.TITLES]

        films, _, _ = run(self.LIBRARY, unlabelled, death_row=["Recent Drama"])

        assert titles(films["would_delete"]) == []
        assert kept(films) == {"Recent Drama": "last_watched_threshold"}


class TestFailSafe:
    def test_a_failed_label_search_forces_nothing_and_the_normal_rules_apply(self, caplog):
        def plex_is_down(cleaner, arr, plex_library):
            plex_library.listFilterChoices.side_effect = RuntimeError("plex is down")

        with caplog.at_level(logging.WARNING, logger="deleterr"):
            films, _, _ = run(movies_library(include={"plex_labels": ["remove"]}), CATALOGUE, setup=plex_is_down)

        assert titles(films["would_delete"]) == ["Old Western"]
        assert kept(films)["Recent Drama"] == "last_watched_threshold"
        assert "Could not look up Plex label 'remove'" in caplog.text

    def test_a_failed_tag_read_forces_nothing(self):
        catalogue = [film(1, "Recent Drama", watched=10, tags=[REMOVE]), film(2, "Old Western", watched=400)]

        def radarr_is_down(cleaner, arr, plex_library):
            arr.get_tags.side_effect = RuntimeError("radarr is down")

        films, _, _ = run(movies_library(include={"radarr": {"tags": ["remove"]}}), catalogue, setup=radarr_is_down)

        assert titles(films["would_delete"]) == ["Old Western"]

    def test_sonarr_tags_on_a_radarr_library_are_ignored(self):
        catalogue = [film(1, "Recent Drama", watched=10, tags=[REMOVE])]

        films, arr, _ = run(movies_library(include={"sonarr": {"tags": ["remove"]}}), catalogue)

        assert titles(films["would_delete"]) == []
        arr.get_tags.assert_not_called()


class TestExistingConfigsAreUnchanged:
    @pytest.mark.parametrize("include", ["absent", None, {}, {"plex_labels": []}])
    def test_no_include_rules_give_the_same_candidates_and_never_search_plex(self, include):
        library = movies_library(sort={"field": "size", "order": "desc"})
        if include != "absent":
            library["include"] = include
        catalogue = CATALOGUE + [film(5, "Dusty Comedy"), film(6, "Another Old", watched=300)]

        films, arr, plex_library = run(library, catalogue)

        assert titles(films["would_delete"]) == ["Another Old", "Dusty Comedy", "Old Western"]
        plex_library.search.assert_not_called()
        plex_library.listFilterChoices.assert_not_called()
        arr.get_tags.assert_not_called()

    @pytest.mark.parametrize("include", [None, {}, {"plex_labels": []}])
    def test_no_include_rules_never_read_the_plex_item(self, include):
        class BarePlexItem:
            def __getattr__(self, name):
                raise AssertionError(f"read {name}")

        index = InclusionIndex(include, MagicMock())

        assert index.match({"tags": [1]}, BarePlexItem()) is None

    def test_a_scalar_label_is_not_searched_one_character_at_a_time(self):
        plex_library = MagicMock()

        assert not InclusionIndex({"plex_labels": "remove"}, plex_library)

        plex_library.search.assert_not_called()

    def test_a_scalar_tag_is_not_matched_as_its_characters(self):
        instance = MagicMock()
        instance.get_tags.return_value = [{"id": 1, "label": "r"}]

        index = InclusionIndex({"radarr": {"tags": "remove"}}, MagicMock(), radarr_instance=instance)

        assert index.match({"tags": [1]}, MagicMock(ratingKey=9)) is None

    def test_a_missing_radarr_tag_is_logged_and_marks_nothing(self, caplog):
        catalogue = [film(1, "Recent Drama", watched=10, tags=[REMOVE])]

        with caplog.at_level(logging.WARNING, logger="deleterr"):
            films, _, _ = run(movies_library(include={"radarr": {"tags": ["remvoe"]}}), catalogue)

        assert titles(films["would_delete"]) == []
        assert "Radarr has no tag 'remvoe'" in caplog.text

    def test_a_missing_sonarr_tag_is_logged(self, caplog):
        library = {"name": "Series", "sonarr": "Sonarr Test", "action_mode": "delete",
                   "last_watched_threshold": 180, "include": {"sonarr": {"tags": ["remvoe"]}}}

        with caplog.at_level(logging.WARNING, logger="deleterr"):
            films, _, _ = run(library, [film(1, "Recent Show", watched=10, tags=[REMOVE])])

        assert titles(films["would_delete"]) == []
        assert "Sonarr has no tag 'remvoe'" in caplog.text

    def test_a_numeric_include_label_matches_a_title_not_a_label_id(self):
        catalogue = [film(1, "Recent Drama", watched=10, labels=["leaving-soon"])]

        def label_id_is_seven(cleaner, arr, plex_library):
            choice = SimpleNamespace(title="leaving-soon", key="7")
            plex_library.listFilterChoices.return_value = [choice]
            plex_library.search.side_effect = labelled(catalogue_items(plex_library), [choice])

        films, _, _ = run(movies_library(include={"plex_labels": ["7"]}), catalogue, setup=label_id_is_seven)

        assert titles(films["would_delete"]) == []
        assert kept(films) == {"Recent Drama": "last_watched_threshold"}

    def test_a_label_titled_with_a_number_still_matches(self):
        catalogue = [film(1, "Recent Drama", watched=10, labels=["7"])]

        def title_is_seven(cleaner, arr, plex_library):
            choice = SimpleNamespace(title="7", key="99")
            plex_library.listFilterChoices.return_value = [choice]
            plex_library.search.side_effect = labelled(catalogue_items(plex_library), [choice])

        films, _, _ = run(movies_library(include={"plex_labels": ["7"]}), catalogue, setup=title_is_seven)

        assert titles(films["would_delete"]) == ["Recent Drama"]

    def test_a_label_nobody_has_changes_nothing(self):
        library = movies_library(include={"plex_labels": ["nobody-has-this"]})

        films, _, _ = run(library, CATALOGUE)

        assert titles(films["would_delete"]) == ["Old Western"]


@pytest.fixture
def exits():
    with patch("app.config.hang_on_error", side_effect=SystemExit(1)):
        yield


def settings_with(library):
    return {
        "radarr": [{"name": "Radarr Test", "url": "http://radarr.invalid", "api_key": "k"}],
        "sonarr": [{"name": "Sonarr Test", "url": "http://sonarr.invalid", "api_key": "k"}],
        "libraries": [library],
    }


class TestConfigValidation:
    @pytest.mark.parametrize("include", [None, {}, {"plex_labels": ["remove"]}, {"radarr": {"tags": ["remove"]}}])
    def test_valid_include_sections_pass(self, include, exits):
        assert Config(settings_with(movies_library(include=include))).validate_libraries()

    @pytest.mark.parametrize("library, path", [
        (movies_library(include={"sonarr": {"tags": ["remove"]}}), "libraries[0].include.sonarr"),
        ({"name": "Series", "sonarr": "Sonarr Test", "action_mode": "delete",
          "include": {"radarr": {"tags": ["remove"]}}}, "libraries[0].include.radarr"),
    ])
    def test_tags_for_the_other_instance_type_are_rejected(self, library, path, exits):
        with pytest.raises(SystemExit):
            Config(settings_with(library)).validate_libraries()

        assert [issue.path for issue in check_rules(settings_with(library))] == [path]

    @pytest.mark.parametrize("labels, include", [
        ({}, ["Leaving-Soon"]),
        ({"name": "going-away"}, ["remove", "going-away"]),
    ])
    def test_the_leaving_soon_label_cannot_force_delete(self, labels, include, exits):
        library = movies_library(leaving_soon={"labels": labels}, include={"plex_labels": include})

        with pytest.raises(SystemExit):
            Config(settings_with(library)).validate_libraries()

        assert [issue.path for issue in check_rules(settings_with(library))] == ["libraries[0].include.plex_labels"]

    def test_the_leaving_soon_label_is_fine_when_labels_are_not_used(self, exits):
        library = movies_library(leaving_soon={"collection": {"name": "Leaving Soon"}},
                                 include={"plex_labels": ["leaving-soon"]})

        assert Config(settings_with(library)).validate_libraries()

    @pytest.mark.parametrize("include, path", [
        ("remove", "libraries[0].include"),
        ({"plex_labels": "remove"}, "libraries[0].include.plex_labels"),
        ({"plex_labels": ["remove", 1]}, "libraries[0].include.plex_labels"),
        ({"radarr": "remove"}, "libraries[0].include.radarr"),
        ({"radarr": {"tags": "remove"}}, "libraries[0].include.radarr.tags"),
    ])
    def test_a_scalar_include_value_is_rejected(self, include, path, exits):
        library = movies_library(include=include)

        with pytest.raises(SystemExit):
            Config(settings_with(library)).validate_libraries()

        assert [issue.path for issue in check_rules(settings_with(library))] == [path]

    def test_a_scalar_sonarr_tag_is_rejected(self, exits):
        library = {"name": "Series", "sonarr": "Sonarr Test", "action_mode": "delete",
                   "include": {"sonarr": {"tags": "remove"}}}

        with pytest.raises(SystemExit):
            Config(settings_with(library)).validate_libraries()

        assert [issue.path for issue in check_rules(settings_with(library))] == ["libraries[0].include.sonarr.tags"]

    def test_a_sibling_leaving_soon_label_cannot_force_delete(self, exits):
        settings = settings_with(movies_library(include={"plex_labels": ["going-away"]}))
        settings["libraries"].append({
            "name": "Films", "id": "weekly", "radarr": "Radarr Test", "action_mode": "delete",
            "leaving_soon": {"labels": {"name": "going-away"}},
        })

        with pytest.raises(SystemExit):
            Config(settings).validate_libraries()

        issues = check_rules(settings)
        assert [(issue.path, "weekly" in issue.message) for issue in issues] == [
            ("libraries[0].include.plex_labels", True),
        ]

    def test_a_sibling_label_matches_the_plex_library_without_case_or_spaces(self, exits):
        settings = settings_with(movies_library(include={"plex_labels": ["Going-Away"]}))
        settings["libraries"].append({
            "name": " films ", "radarr": "Radarr Test", "action_mode": "delete",
            "leaving_soon": {"labels": {"name": "going-away"}},
        })

        with pytest.raises(SystemExit):
            Config(settings).validate_libraries()

    def test_a_leaving_soon_label_on_another_plex_library_is_allowed(self, exits):
        settings = settings_with(movies_library(include={"plex_labels": ["going-away"]}))
        settings["libraries"].append({
            "name": "Shows", "sonarr": "Sonarr Test", "action_mode": "delete",
            "leaving_soon": {"labels": {"name": "going-away"}},
        })

        assert Config(settings).validate_libraries()

    def test_an_unknown_include_key_is_reported(self):
        settings = settings_with(movies_library(include={"plex_label": ["remove"], "radarr": {"tag": ["remove"]}}))

        unknown = {key.path: key.suggestions for key in find_unknown_keys(settings)}

        assert unknown == {
            "libraries[0].include.plex_label": ("plex_labels",),
            "libraries[0].include.radarr.tag": ("tags",),
        }
