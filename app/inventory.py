# encoding: utf-8
"""deleterr --inventory: list what exists on the setup and check the names settings.yaml uses.

Read only. It lists Plex libraries, Radarr and Sonarr tags and quality profiles and
Tautulli users, then flags every name in the config that does not exist.
"""

import json

from app import logger
from app.config import VALIDATION_REQUEST_TIMEOUT_SECONDS
from app.modules.plex import PlexMediaServer
from app.modules.radarr import DRadarr
from app.modules.sonarr import DSonarr
from app.modules.tautulli import Tautulli
from app.validate import read_settings

ARR = ("radarr", "sonarr")


def _client(key):
    return DRadarr if key == "radarr" else DSonarr


def _dig(data, *keys):
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def collect(path):
    result = {"config": path, "plex": None, "radarr": [], "sonarr": [], "tautulli": None,
              "referenced": [], "missing": [], "errors": [], "warnings": []}
    settings, issues = read_settings(path)
    if settings is None:
        result["errors"] = [{"path": i.path, "message": i.message} for i in issues]
        return result

    secrets = list(logger.configured_secrets(settings))
    ssl_verify = settings.get("ssl_verify", False)

    def read(where, fetch):
        try:
            return fetch()
        except Exception as err:
            result["errors"].append(
                {"path": where, "message": logger.redact_secrets(f"{type(err).__name__}: {err}", secrets)}
            )
            return None

    plex = settings.get("plex")
    if isinstance(plex, dict) and plex.get("url") and plex.get("token"):
        sections = read("plex", lambda: PlexMediaServer(
            plex["url"], plex["token"], ssl_verify=ssl_verify, timeout=VALIDATION_REQUEST_TIMEOUT_SECONDS,
        ).server.library.sections())
        if sections is not None:
            result["plex"] = {"libraries": [{"name": s.title, "type": s.type} for s in sections]}
    else:
        result["errors"].append({"path": "plex", "message": "plex.url and plex.token are needed to list libraries"})

    tautulli = settings.get("tautulli")
    if tautulli:
        if isinstance(tautulli, dict) and tautulli.get("url") and tautulli.get("api_key"):
            users = read("tautulli", lambda: Tautulli(tautulli["url"], tautulli["api_key"], ssl_verify=ssl_verify).get_users())
            if users is not None:
                result["tautulli"] = {"users": users}
        else:
            result["errors"].append({"path": "tautulli", "message": "tautulli.url and tautulli.api_key are needed to list users"})

    for key in ARR:
        items = settings.get(key)
        if items is None:
            items = []
        elif not items and not isinstance(items, list):
            result["warnings"].append({"path": key, "message": f"{key} is empty, so no instances are configured"})
            items = []
        if not isinstance(items, list):
            result["errors"].append({"path": key, "message": f"{key} must be a list of instances"})
            continue
        for index, item in enumerate(items):
            where = f"{key}[{index}]"
            fields = [item.get(f) if isinstance(item, dict) else None for f in ("name", "url", "api_key")]
            if not all(isinstance(f, str) and f for f in fields):
                absent = [f for f, v in zip(("name", "url", "api_key"), fields) if not (isinstance(v, str) and v)]
                result["errors"].append({"path": where, "message": f"{where} is missing {', '.join(absent)}"})
                if isinstance(fields[0], str) and fields[0]:
                    # The name is configured, so a library that uses it is not wrong. Its tags and profiles stay unchecked.
                    result[key].append({"name": fields[0], "tags": None, "quality_profiles": None})
                continue
            entry = {"name": item["name"], "tags": None, "quality_profiles": None}
            fetched = read(where, lambda fields=fields, key=key: _arr_lists(_client(key)(*fields)))
            if fetched:
                entry["tags"], entry["quality_profiles"] = fetched
            result[key].append(entry)

    _check_references(settings, result)
    return result


def _arr_lists(instance):
    return (
        [t["label"] for t in instance.get_tags()],
        [p["name"] for p in instance.get_quality_profiles()],
    )


def _reference_list(reference, where, kind, values, have, fold):
    """Record each string in a configured list. A value that is not a list records nothing."""
    if not isinstance(values, list):
        return
    have_set = None if have is None else {item.lower() if fold else item for item in have}
    for position, value in enumerate(values):
        if not isinstance(value, str):
            continue
        probe = value.lower() if fold else value
        reference(f"{where}[{position}]", kind, value, None if have_set is None else probe in have_set)


def _check_references(settings, result):
    libraries = settings.get("libraries")
    if not isinstance(libraries, list):
        return

    # Plex looks a library up ignoring case and surrounding spaces, and so does the cleaner.
    plex_names = (
        {lib["name"].lower().strip() for lib in result["plex"]["libraries"]} if result["plex"] else None
    )
    arr = {key: {e["name"]: e for e in result[key]} for key in ARR}
    users = result["tautulli"]["users"] if result["tautulli"] else None
    # The cleaner passes the mapped value to Tautulli unchanged and Tautulli matches usernames, so compare exactly.
    user_names = None if users is None else {u["username"] for u in users if u.get("username")}

    def reference(where, kind, name, exists):
        entry = {"path": where, "kind": kind, "name": name, "exists": exists}
        result["referenced"].append(entry)
        if exists is False:
            result["missing"].append(entry)

    for index, library in enumerate(libraries):
        if not isinstance(library, dict):
            continue
        base = f"libraries[{index}]"
        if isinstance(library.get("name"), str):
            reference(f"{base}.name", "plex_library", library["name"], None if plex_names is None else library["name"].lower().strip() in plex_names)

        for key in ARR:
            instance = library.get(key)
            if isinstance(instance, str):
                reference(f"{base}.{key}", "arr_instance", instance, instance in arr[key])
            known = (arr[key].get(instance) if isinstance(instance, str) else None) or {"tags": None, "quality_profiles": None}
            for section_name in ("exclude", "include"):
                section = _dig(library, section_name, key)
                if not isinstance(section, dict):
                    continue
                fields = [("tags", f"{key}_tag", known["tags"], True)]
                if section_name == "exclude":
                    fields.append(("quality_profiles", f"{key}_quality_profile", known["quality_profiles"], False))
                for field, kind, have, fold in fields:
                    _reference_list(reference, f"{base}.{section_name}.{key}.{field}", kind, section.get(field), have, fold)

        # Startup renames the old 'overseerr' key to 'seerr', and 'seerr' wins when both are set.
        exclude = library.get("exclude")
        seerr_key = "seerr" if not isinstance(exclude, dict) or "seerr" in exclude else "overseerr"
        mapping = _dig(library, "exclude", seerr_key, "protect_unwatched_requesters", "user_mapping")
        if isinstance(mapping, dict):
            for seerr_user, tautulli_user in mapping.items():
                if isinstance(tautulli_user, str):
                    reference(
                        f"{base}.exclude.{seerr_key}.protect_unwatched_requesters.user_mapping.{seerr_user}",
                        "tautulli_user", tautulli_user,
                        None if user_names is None else tautulli_user in user_names,
                    )


def _print_text(result):
    for error in result["errors"]:
        print(f"ERROR {error['path']}: {error['message']}")
    for warning in result["warnings"]:
        print(f"WARNING {warning['path']}: {warning['message']}")
    if result["plex"]:
        print("Plex libraries:")
        for library in result["plex"]["libraries"]:
            print(f"  {library['name']} ({library['type']})")
    for key in ARR:
        for entry in result[key]:
            print(f"{key.capitalize()} '{entry['name']}':")
            print(f"  tags: {', '.join(entry['tags'] or []) or '-'}")
            print(f"  quality profiles: {', '.join(entry['quality_profiles'] or []) or '-'}")
    if result["tautulli"]:
        print("Tautulli users:")
        for user in result["tautulli"]["users"]:
            print(f"  {user['username']} ({user['friendly_name']})")
    if result["referenced"]:
        print("Names used in the config:")
        for ref in result["referenced"]:
            state = {True: "OK", False: "MISSING", None: "UNCHECKED"}[ref["exists"]]
            print(f"  {state} {ref['path']}: {ref['kind']} '{ref['name']}'")


def run_inventory(path, as_json=False):
    """Print the inventory and return the exit code: 1 when a service could not be read, else 0."""
    result = collect(path)
    if as_json:
        print(json.dumps(result, indent=2))
    else:
        _print_text(result)
    return 1 if result["errors"] else 0
