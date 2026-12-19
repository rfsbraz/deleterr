# encoding: utf-8
"""Force-delete rules: the titles a library's include section marks for deletion (#464).

A marked title becomes a candidate without the watch and age thresholds.
Exclusions are still checked, so they still keep it.
"""

from dataclasses import dataclass
from typing import Optional

from app import logger

SOURCES = {
    "include.plex_labels": "label",
    "include.radarr.tags": "Radarr tag",
    "include.sonarr.tags": "Sonarr tag",
}


@dataclass(frozen=True)
class Inclusion:
    """The include rule that marked a title, and its label or tag as the config spells it."""

    rule: str
    value: str

    @property
    def detail(self) -> str:
        return f"included by {SOURCES[self.rule]} '{self.value}'"


class InclusionIndex:
    """The titles a library's include section marks, looked up once per scan.

    Falsy when nothing is marked. An absent or empty include makes no Plex or Arr call.
    A lookup that fails marks nothing, so a failure never causes a deletion.
    """

    def __init__(self, include, plex_library, radarr_instance=None, sonarr_instance=None):
        include = include if isinstance(include, dict) else {}
        self._by_rating_key = {}
        for label in _strings(include.get("plex_labels")):
            for item in _labelled(plex_library, label):
                self._by_rating_key.setdefault(item.ratingKey, Inclusion("include.plex_labels", label))
        self._by_tag_id = {}
        for name, instance in (("radarr", radarr_instance), ("sonarr", sonarr_instance)):
            section = include.get(name)
            tags = _strings(section.get("tags")) if isinstance(section, dict) else []
            if instance is not None and tags:
                self._by_tag_id.update(_tag_ids(name, instance, tags))

    def __bool__(self) -> bool:
        return bool(self._by_rating_key or self._by_tag_id)

    def first(self, candidates):
        """(media_data, plex_item) pairs with marked titles first, each group in its sort order.

        Marked titles go first so the run limits reach them before the sort order.
        With nothing marked, the pairs pass through unchanged and unread.
        """
        if not self:
            return candidates
        return sorted(candidates, key=lambda candidate: self.match(*candidate) is None)

    def match(self, media_data: dict, plex_item) -> Optional[Inclusion]:
        """The Inclusion that marks this title, or None. A Plex label wins over a Radarr or Sonarr tag."""
        if not self:
            return None
        if plex_item is not None and plex_item.ratingKey in self._by_rating_key:
            return self._by_rating_key[plex_item.ratingKey]
        tag_ids = set(media_data.get("tags") or ())
        return next((inclusion for tag_id, inclusion in self._by_tag_id.items() if tag_id in tag_ids), None)


def _label_choice(plex_library, label):
    """The library label whose title is this name, ignoring case.

    PlexAPI also matches a label string against the label id, so a configured
    "7" would otherwise select whichever label has id 7. An absent title matches nothing.
    """
    wanted = label.lower()
    for choice in plex_library.listFilterChoices("label"):
        if str(choice.title).lower() == wanted:
            return choice
    return None


def _labelled(plex_library, label):
    """Titles with this label. The search uses the resolved choice, so a label id cannot match."""
    try:
        choice = _label_choice(plex_library, label)
        if choice is None:
            return []
        return list(plex_library.search(label=choice))
    except Exception as e:
        logger.warning(
            f"Could not look up Plex label '{label}': {e}. "
            "No title is force-included by that label this run."
        )
        return []


def _tag_ids(name, instance, tags):
    """Each configured tag that exists on the instance, by tag id, in the configured order."""
    try:
        known = {str(tag["label"]).lower(): tag["id"] for tag in instance.get_tags()}
    except Exception as e:
        logger.warning(
            f"Could not read the {name.capitalize()} tags: {e}. "
            f"No title is force-included by include.{name}.tags this run."
        )
        return {}
    found = {}
    for tag in tags:
        tag_id = known.get(str(tag).lower())
        if tag_id is None:
            logger.warning(
                f"{name.capitalize()} has no tag '{tag}', so include.{name}.tags marks nothing with it this run."
            )
            continue
        found.setdefault(tag_id, Inclusion(f"include.{name}.tags", tag))
    return found


def _strings(value):
    """A list of labels or tags. Anything else, including a bare string, marks nothing.

    A bare string would otherwise be read one character at a time.
    """
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    return []
