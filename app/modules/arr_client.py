"""Helpers for constructing pyarr 6 Radarr and Sonarr clients.

pyarr 6 takes host, port and TLS separately. Deleterr configs still store a
full URL, so this module parses that URL and keeps the same default ports
requests used: 80 for http and 443 for https when the URL omits a port.
"""

import base64
from urllib.parse import unquote, urlsplit

from pyarr import Radarr, Sonarr
from yarl import URL


def client_kwargs(url, api_key):
    """Turn a configured Arr URL into pyarr 6 constructor arguments."""
    parsed = urlsplit(url)
    if parsed.scheme and parsed.hostname:
        tls = parsed.scheme == "https"
        kwargs = {
            "host": parsed.hostname,
            "api_key": api_key,
            "port": parsed.port or (443 if tls else 80),
            "tls": tls,
            # urlsplit keeps percent-encoding and semicolon path segments.
            # Decode before pyarr/yarl encode the path again.
            "base_path": unquote(parsed.path).rstrip("/"),
        }
        if parsed.username is not None:
            user = unquote(parsed.username)
            password = unquote(parsed.password or "")
            token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
            kwargs["headers"] = {"Authorization": f"Basic {token}"}
        return kwargs
    return {"host": url, "api_key": api_key}


def _encoded_host(hostname):
    """yarl's encoded builder does not restore IPv6 brackets."""
    if ":" in hostname:
        return f"[{hostname}]"
    return hostname


def _preserve_configured_path(client, url):
    """Keep the configured path encoding on the pyarr base URL.

    pyarr builds the base URL with yarl, which turns a decoded slash back into
    `/`. Rebuild from the original path so `/arr%2Fserver` stays escaped.
    """
    parsed = urlsplit(url)
    if parsed.scheme and parsed.hostname:
        tls = parsed.scheme == "https"
        client.http_utils.base_url = URL.build(
            scheme=parsed.scheme,
            host=_encoded_host(parsed.hostname),
            port=parsed.port or (443 if tls else 80),
            path=parsed.path.rstrip("/"),
            encoded=True,
        )
    return client


def connect_radarr(url, api_key):
    return _preserve_configured_path(Radarr(**client_kwargs(url, api_key)), url)


def connect_sonarr(url, api_key):
    return _preserve_configured_path(Sonarr(**client_kwargs(url, api_key)), url)
