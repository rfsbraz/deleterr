import importlib.metadata

from pyarr import Radarr, Sonarr

from app.modules.arr_client import client_kwargs, connect_radarr, connect_sonarr


def test_pyarr_is_the_python_312_compatible_release():
    assert importlib.metadata.version("pyarr") == "6.9.0"


def test_http_url_keeps_the_configured_port():
    assert client_kwargs("http://localhost:7878", "KEY") == {
        "host": "localhost",
        "api_key": "KEY",
        "port": 7878,
        "tls": False,
        "base_path": "",
    }


def test_https_url_without_a_port_uses_443():
    assert client_kwargs("https://radarr.example.com/radarr/", "KEY") == {
        "host": "radarr.example.com",
        "api_key": "KEY",
        "port": 443,
        "tls": True,
        "base_path": "/radarr",
    }


def test_http_url_without_a_port_uses_80():
    assert client_kwargs("http://sonarr.local", "KEY")["port"] == 80
    assert client_kwargs("http://sonarr.local", "KEY")["tls"] is False


def test_connect_helpers_build_pyarr_clients():
    radarr = connect_radarr("http://localhost:7878", "KEY")
    sonarr = connect_sonarr("http://localhost:8989", "KEY")

    assert isinstance(radarr, Radarr)
    assert isinstance(sonarr, Sonarr)
    assert str(radarr.http_utils.base_url) == "http://localhost:7878"
    assert str(sonarr.http_utils.base_url) == "http://localhost:8989"
