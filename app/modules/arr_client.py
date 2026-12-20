"""Helpers for constructing pyarr 6 Radarr and Sonarr clients.

pyarr 6 takes host, port and TLS separately. Deleterr configs still store a
full URL, so this module parses that URL and keeps the same default ports
requests used: 80 for http and 443 for https when the URL omits a port.
"""

from urllib.parse import urlparse

from pyarr import Radarr, Sonarr


def client_kwargs(url, api_key):
    """Turn a configured Arr URL into pyarr 6 constructor arguments."""
    parsed = urlparse(url)
    if parsed.scheme and parsed.hostname:
        tls = parsed.scheme == "https"
        return {
            "host": parsed.hostname,
            "api_key": api_key,
            "port": parsed.port or (443 if tls else 80),
            "tls": tls,
            "base_path": parsed.path.rstrip("/"),
        }
    return {"host": url, "api_key": api_key}


def connect_radarr(url, api_key):
    return Radarr(**client_kwargs(url, api_key))


def connect_sonarr(url, api_key):
    return Sonarr(**client_kwargs(url, api_key))
