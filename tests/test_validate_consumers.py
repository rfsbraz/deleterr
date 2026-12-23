"""Proof for the --validate classification (#431). Each case runs the real consumer of a setting.

KNOWN_BREAKS lists the wrong-typed values that make a consumer fail, so --validate reports them as errors.
Every entry needs a repro here. The values that look odd but work are proven fine, so --validate says nothing
about them or only warns.
"""

import socket
import socketserver
import threading
import time
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests

from app import validate
from app.deleterr import Deleterr
from app.media_cleaner import (
    MediaCleaner,
    check_excluded_radarr_fields,
    check_excluded_release_years,
    check_excluded_sonarr_fields,
)
from app.modules.mdblist import Mdblist, MdblistError
from app.modules.notifications.manager import NotificationManager
from app.modules.notifications.models import DeletedItem, RunResult
from app.modules.notifications.providers.email import EmailProvider
from app.modules.notifications.providers.webhook import WebhookProvider
from app.modules.plex import PlexMediaServer
from app.modules.trakt import Trakt

LEAVING_SOON = {"collection": {"name": "Leaving Soon"}}


def shows(count=3):
    return [{"title": f"Show{i}", "statistics": {"sizeOnDisk": 5}} for i in range(count)]


def cleaner_that_rejects_with_false():
    """Later code paths hand the rejection to a report helper. Pin it, so a title that is skipped is False."""
    cleaner = MagicMock()
    cleaner._rejected.return_value = False
    return cleaner


def watched(value):
    activity = {"plex://m/1": {"last_watched": datetime.now() - timedelta(days=10), "title": "T", "year": 2000}}
    item = MagicMock(guid="plex://m/1", ratingKey=1)
    return MediaCleaner.check_watched_status(cleaner_that_rejects_with_false(), {}, activity, {"title": "T"}, item, value)


def added(value):
    item = MagicMock(addedAt=datetime.now() - timedelta(days=10))
    return MediaCleaner.check_added_date(cleaner_that_rejects_with_false(), {"title": "T"}, item, value)


def process_shows(settings=None, **kwargs):
    """The normal flow: three shows, one action allowed."""
    cleaner = MagicMock()
    cleaner.config.settings = settings or {}
    cleaner.process_library_rules.return_value = shows()
    cleaner.process_show.return_value = 5
    cleaner._reconcile_pending_moves.return_value = (0, [])
    cleaner._plan_recovered.return_value = (0, [])
    args = dict(library={}, max_actions_per_run=1, preview_next=0)
    args.update(kwargs)
    real_sleep = time.sleep
    with patch("app.media_cleaner.time.sleep", side_effect=lambda s: real_sleep(0 if isinstance(s, (int, float)) else s)):
        saved, deleted, preview = MediaCleaner.process_shows(
            cleaner, args["library"], MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(),
            args["max_actions_per_run"], args["preview_next"],
        )
    return saved, len(deleted), len(preview)


def death_row_preview(library):
    """The Leaving Soon flow: how many titles get tagged."""
    run = Deleterr.__new__(Deleterr)
    run.config = MagicMock(settings={"dry_run": True})
    run.report = None
    run.media_server = MagicMock()
    run.media_server.get_collection.return_value = None
    run.media_server.get_items_with_label.return_value = []
    run.media_server.find_item.side_effect = lambda *a, **k: MagicMock(ratingKey=k.get("title"))
    run.state_manager = MagicMock()
    candidates = [{"id": i, "title": f"Film{i}", "tmdbId": i, "year": 2000} for i in range(1, 5)]
    library = {"name": "Films", "action_mode": "delete", **library}
    with patch.object(Deleterr, "_get_deletion_candidates", return_value=candidates), \
            patch.object(Deleterr, "_get_universe_ids", return_value={"scanned": 4}):
        return len(Deleterr._process_death_row(run, library, MagicMock(), "movie")[2])


def release_years(value):
    return check_excluded_release_years({"title": "T"}, MagicMock(year=2000), {"release_years": value})


def mdblist(value):
    response = MagicMock(headers={})
    response.json.return_value = {"movies": [{"id": i} for i in range(10)]}
    with patch("app.modules.mdblist.requests.get", return_value=response):
        return len(Mdblist("key").get_all_items_for_url("movie", {"lists": ["https://mdblist.com/lists/u/l"], "max_items_per_list": value}))


def webhook(value, section=None):
    """Delivery fails the same way for every value here (nothing listens), unless the timeout itself is rejected."""
    config = {"url": "http://127.0.0.1:9/hook", "timeout": value}
    provider = WebhookProvider(config)
    if section:
        provider = NotificationManager(MagicMock(settings={"notifications": {"leaving_soon": {"webhook": config}}})).leaving_soon_providers[0]
    result = RunResult(is_dry_run=True)
    result.add_deleted(DeletedItem("Movie", 2020, "movie", 1, "Movies", "Radarr"))
    return provider.send(result)


def smtp_port(shape):
    """A local server stands in for the mail server. The port is a number, or the same digits with a trailing space."""
    with socketserver.TCPServer(("127.0.0.1", 0), _Smtp) as server:
        number = server.server_address[1]
        threading.Thread(target=server.handle_request, daemon=True).start()
        provider = EmailProvider({
            "smtp_server": "127.0.0.1", "smtp_port": {"number": number, "padded": f"{number} "}[shape],
            "use_tls": False, "use_ssl": False, "from_address": "a@example.com", "to_addresses": ["b@example.com"],
        })
        try:
            connection = provider._create_smtp_connection()
        except socket.gaierror as err:
            raise ConnectionError(f"the port could not be resolved: {err}") from err
        connection.close()
        return "connected"


def monitored(kind, value):
    item = {"title": "T", "monitored": True}
    exclude = {kind: {"monitored": value}}
    check = check_excluded_radarr_fields if kind == "radarr" else check_excluded_sonarr_fields
    return check(item, MagicMock(), exclude, MagicMock())


def ssl_verify(value):
    plex_session = {}
    with patch("app.modules.plex.PlexServer", side_effect=lambda url, token, session, timeout: plex_session.update(session=session)):
        PlexMediaServer("https://127.0.0.1:9", "token", ssl_verify=value)
    try:
        plex_session["session"].get("https://127.0.0.1:9/", timeout=1)
    except requests.exceptions.ConnectionError as err:
        return "connection refused" if "invalid path" not in str(err) else str(err)
    except OSError as err:
        return str(err)


# (field, kind) -> (consumer, a value that works, a value of that kind). The consumer raises or returns something else for the bad value.
BREAKS = {
    ("last_watched_threshold", "text"): (watched, 30, "30"),
    ("added_at_threshold", "text"): (added, 30, "30"),
    ("max_actions_per_run", "text"): (lambda v: process_shows(max_actions_per_run=v), 1, "5"),
    ("max_actions_per_run", "float"): (lambda v: death_row_preview({"leaving_soon": LEAVING_SOON, "max_actions_per_run": v}), 2, 2.0),
    ("preview_next", "text"): (lambda v: process_shows(preview_next=v), 2, "5"),
    ("preview_next", "float"): (lambda v: death_row_preview({"leaving_soon": LEAVING_SOON, "preview_next": v}), 2, 2.0),
    ("batch_size", "text"): (lambda v: death_row_preview({"leaving_soon": {**LEAVING_SOON, "batch_size": v}}), 2, "2"),
    ("batch_size", "float"): (lambda v: death_row_preview({"leaving_soon": {**LEAVING_SOON, "batch_size": v}}), 2, 2.0),
    ("release_years", "text"): (release_years, 5, "5"),
    ("mdblist.max_items_per_list", "text"): (mdblist, 5, "5"),
    ("mdblist.max_items_per_list", "float"): (mdblist, 5, 5.0),
    ("webhook.timeout", "text"): (webhook, 30, "30"),
    ("radarr.monitored", "text"): (lambda v: monitored("radarr", v), True, "true"),
    ("sonarr.monitored", "text"): (lambda v: monitored("sonarr", v), True, "true"),
    ("ssl_verify", "text"): (ssl_verify, True, "false"),
    ("action_delay", "text"): (lambda v: process_shows({"action_delay": v}), 1, "1"),
    ("email.smtp_port", "text"): (smtp_port, "number", "padded"),
}


def outcome(consumer, value):
    try:
        return consumer(value)
    except Exception as err:
        return type(err).__name__


def test_known_breaks_are_exactly_the_entries_with_a_repro():
    assert {(b.field, b.kind) for b in validate.KNOWN_BREAKS} == set(BREAKS)


@pytest.mark.parametrize("key", sorted(BREAKS), ids=lambda k: f"{k[0]}-{k[1]}")
def test_every_known_break_fails_in_its_real_consumer_and_the_right_value_does_not(key):
    consumer, good, bad = BREAKS[key]

    right = outcome(consumer, good)
    wrong = outcome(consumer, bad)

    assert not str(right).endswith("Error"), (key, right)
    assert wrong != right, (key, wrong, right)
    # A break is a raised error, except where the consumer quietly does the wrong thing.
    quiet = {("radarr.monitored", "text"), ("sonarr.monitored", "text"), ("ssl_verify", "text")}
    if key not in quiet:
        assert str(wrong).endswith("Error"), (key, wrong)


def test_a_text_monitored_value_protects_nothing():
    assert monitored("radarr", True) is False  # a monitored title is excluded
    assert monitored("radarr", "true") is True  # the string never equals True, so it is not
    assert monitored("sonarr", "false") is True


def test_a_truthy_text_ssl_verify_makes_every_https_call_fail_with_an_invalid_ca_path():
    assert "invalid path" in ssl_verify("false")


def test_a_text_webhook_timeout_raises_before_anything_is_sent_for_the_leaving_soon_webhook_too():
    assert webhook(30) is False
    with pytest.raises(ValueError):
        webhook("30")
    with pytest.raises(ValueError):
        webhook("30", section="leaving_soon")


# Floats that work. They are classified by what the consumer does, not by the type.
FLOATS_THAT_WORK = {
    "last_watched_threshold": (watched, 30, 30.0),
    "added_at_threshold": (added, 30, 30.0),
    "max_actions_per_run": (lambda v: process_shows(max_actions_per_run=v), 1, 1.0),
    "preview_next": (lambda v: process_shows(preview_next=v), 2, 2.0),
    "release_years": (release_years, 5, 5.0),
    "action_delay": (lambda v: process_shows({"action_delay": v}), 1, 1.0),
    "webhook.timeout": (webhook, 30, 30.0),
    "batch_size with keep_collections_together": (
        lambda v: death_row_preview({"keep_collections_together": True, "leaving_soon": {**LEAVING_SOON, "batch_size": v}}), 2, 2.0),
}


@pytest.mark.parametrize("name", sorted(FLOATS_THAT_WORK))
def test_a_float_with_a_whole_value_works_like_the_int_in_these_consumers(name):
    consumer, good, as_float = FLOATS_THAT_WORK[name]

    assert consumer(as_float) == consumer(good)


def test_the_float_breaks_are_slice_bounds_and_only_there():
    # preview_next and batch_size are cut with new_candidates[:value] unless keep_collections_together groups them.
    assert death_row_preview({"leaving_soon": {**LEAVING_SOON, "batch_size": 2}}) == 2
    with pytest.raises(TypeError):
        death_row_preview({"leaving_soon": {**LEAVING_SOON, "batch_size": 2.0}})
    # max_actions_per_run is only that slice bound when neither batch_size nor preview_next is set.
    assert death_row_preview({"leaving_soon": {**LEAVING_SOON, "batch_size": 2}, "max_actions_per_run": 5.0}) == 2
    assert death_row_preview({"leaving_soon": LEAVING_SOON, "preview_next": 2, "max_actions_per_run": 5.0}) == 2


# Values that need no finding at all.
class _Smtp(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(b"220 ready\r\n")
        self.request.recv(100)


def test_a_numeric_text_smtp_port_connects_like_the_number():
    with socketserver.TCPServer(("127.0.0.1", 0), _Smtp) as server:
        port = server.server_address[1]
        threading.Thread(target=server.handle_request, daemon=True).start()
        provider = EmailProvider({
            "smtp_server": "127.0.0.1", "smtp_port": str(port), "use_tls": False, "use_ssl": False,
            "from_address": "a@example.com", "to_addresses": ["b@example.com"],
        })
        connection = provider._create_smtp_connection()
        assert connection.sock.getpeername()[1] == port
        connection.close()


def test_a_numeric_text_trakt_max_items_per_list_builds_the_same_request():
    sent = []
    with patch("app.modules.trakt.requests.get", side_effect=lambda url, **kw: sent.append(kw["params"]) or MagicMock(json=lambda: [])):
        trakt = Trakt.__new__(Trakt)
        trakt._trakt_id = "id"
        trakt._fetch_favorites_items("movie", "someone", "100")
        trakt._fetch_favorites_items("movie", "someone", 100)

    urls = [requests.Request("GET", "https://api.trakt.tv/x", params=p).prepare().url for p in sent]
    assert urls[0] == urls[1]
