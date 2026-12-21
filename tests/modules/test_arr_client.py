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


def test_encoded_base_path_is_not_encoded_twice():
    kwargs = client_kwargs("https://radarr.example.com/arr%20server", "KEY")
    radarr = connect_radarr("https://radarr.example.com/arr%20server", "KEY")

    assert kwargs["base_path"] == "/arr server"
    assert str(radarr.http_utils.base_url) == "https://radarr.example.com/arr%20server"


def test_encoded_slash_in_base_path_is_preserved():
    radarr = connect_radarr("https://radarr.example.com/arr%2Fserver", "KEY")

    assert str(radarr.http_utils.base_url) == "https://radarr.example.com/arr%2Fserver"
    assert radarr.http_utils.base_url.raw_path == "/arr%2Fserver"


def test_semicolon_base_path_is_preserved():
    kwargs = client_kwargs("https://arr.example/arr;tenant", "KEY")
    radarr = connect_radarr("https://arr.example/arr;tenant", "KEY")

    assert kwargs["base_path"] == "/arr;tenant"
    assert str(radarr.http_utils.base_url) == "https://arr.example/arr;tenant"


def test_url_credentials_become_a_basic_auth_header():
    kwargs = client_kwargs("https://user:p%40ss@arr.example.com/radarr", "KEY")
    radarr = connect_radarr("https://user:p%40ss@arr.example.com/radarr", "KEY")

    assert kwargs["host"] == "arr.example.com"
    assert kwargs["headers"]["Authorization"] == "Basic dXNlcjpwQHNz"
    assert radarr.http_utils.headers["Authorization"] == "Basic dXNlcjpwQHNz"
    assert str(radarr.http_utils.base_url) == "https://arr.example.com/radarr"


def test_ipv6_urls_keep_brackets_for_both_helpers():
    radarr = connect_radarr("http://[::1]:7878/radarr", "KEY")
    sonarr = connect_sonarr("http://[::1]:8989/sonarr", "KEY")

    assert str(radarr.http_utils.base_url) == "http://[::1]:7878/radarr"
    assert str(sonarr.http_utils.base_url) == "http://[::1]:8989/sonarr"


def test_ipv6_url_keeps_an_encoded_base_path():
    radarr = connect_radarr("http://[::1]:7878/arr%2Fserver", "KEY")
    sonarr = connect_sonarr("https://[2001:db8::1]/arr%2Fserver", "KEY")

    assert str(radarr.http_utils.base_url) == "http://[::1]:7878/arr%2Fserver"
    assert str(sonarr.http_utils.base_url) == "https://[2001:db8::1]/arr%2Fserver"


def test_pyarr_clients_expose_health_on_system():
    radarr = connect_radarr("http://localhost:7878", "KEY")
    sonarr = connect_sonarr("http://localhost:8989", "KEY")

    assert not hasattr(radarr, "get_health")
    assert not hasattr(sonarr, "get_health")
    assert hasattr(radarr.system, "get_health")
    assert hasattr(sonarr.system, "get_health")
