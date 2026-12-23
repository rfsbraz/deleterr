# encoding: utf-8

import os
import signal
import socket
import sys
import time

import requests
import yaml

from app import logger
from app.constants import (
    SETTINGS_PER_ACTION,
    SETTINGS_PER_INSTANCE,
    VALID_ACTION_MODES,
    VALID_SORT_FIELDS,
    VALID_SORT_ORDERS,
)
from app.modules.tautulli import Tautulli
from app.modules.radarr import DRadarr
from app.modules.sonarr import DSonarr
from app.modules.trakt import Trakt
from app.modules.seerr import Seerr
from app.schema import find_unknown_keys
from app.utils import normalize_path, validate_units

def env_constructor(loader, node):
    env_var = loader.construct_scalar(node)
    env_value = os.getenv(env_var)

    if env_value is None:
        message = f"Environment variable '{env_var}' is not set."
        logger.error(message)
        raise ValueError(message)

    return env_value


def hang_on_error(msg, record=True):
    """Log error and hang indefinitely to prevent restart loops."""
    logger.error(msg)
    logger.error("Container will stay idle. Fix the configuration and restart the container.")
    if record:
        try:
            from app.scheduler import record_startup_failure

            record_startup_failure(msg)
        except Exception:
            pass
    # Set up signal handler for graceful shutdown
    def shutdown_handler(signum, frame):
        logger.info("Received shutdown signal, exiting.")
        sys.exit(1)
    signal.signal(signal.SIGTERM, shutdown_handler)
    signal.signal(signal.SIGINT, shutdown_handler)
    # Sleep forever until manually stopped
    while True:
        time.sleep(3600)


# Transient connection errors are retried during validation so deleterr can
# self-heal when dependencies (Tautulli/Radarr/Sonarr/Plex/Seerr/Trakt) come up
# slightly after the deleterr container during stack boot.
TRANSIENT_ERROR_KEYWORDS = (
    "connection", "timeout", "timed out", "refused", "unreachable",
    "failed to resolve", "name or service not known", "temporary failure in name resolution",
    "bad gateway", "service unavailable", "gateway timeout",
)

# 5xx responses are retried: reverse proxies answer 502/503/504 while the
# backend is still starting, and the *arr apps can answer 500 during startup.
TRANSIENT_HTTP_STATUS_MIN = 500

# Per-request timeout for the direct Radarr/Sonarr checks, so a host that drops
# packets cannot block validation past the retry deadline.
VALIDATION_REQUEST_TIMEOUT_SECONDS = 30

# Config problems that look like connection errors but will never heal by waiting.
PERMANENT_REQUEST_ERRORS = (
    requests.exceptions.SSLError,
    requests.exceptions.MissingSchema,
    requests.exceptions.InvalidSchema,
    requests.exceptions.InvalidURL,
)


def is_transient_error_message(err_msg):
    """Best-effort detection of transient connection failures from a string."""
    if not err_msg:
        return False
    err_lower = err_msg.lower()
    return any(keyword in err_lower for keyword in TRANSIENT_ERROR_KEYWORDS)


def is_transient_exception(err):
    """True if err (or anything in its cause chain) is a connection problem that
    may go away on its own: refused, DNS failure, timeout or an HTTP 5xx."""
    seen = set()
    current = err
    message_match = False
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, PERMANENT_REQUEST_ERRORS):
            return False
        if isinstance(current, requests.exceptions.HTTPError):
            response = current.response
            if response is not None:
                return response.status_code >= TRANSIENT_HTTP_STATUS_MIN
        if isinstance(current, (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
            ConnectionError,
            TimeoutError,
            socket.gaierror,
        )):
            return True
        message_match = message_match or is_transient_error_message(str(current))
        current = current.__cause__ or current.__context__
    return message_match


def exit_for_restart(msg):
    """Log and exit non-zero so the container restart policy starts us again."""
    logger.error(msg)
    logger.error(
        "Exiting with status 1 so the container restart policy can start deleterr again."
    )
    sys.exit(1)


def load_config(config_file):
    try:
        full_path = os.path.abspath(config_file)

        with open(full_path, "r", encoding="utf8") as stream:
            logger.debug("Loading configuration from %s", full_path)
            return load_yaml(stream)

    except FileNotFoundError:
        hang_on_error(
            f"Configuration file {config_file} not found. Copy the example config and edit it to your needs."
        )
    except yaml.YAMLError as exc:
        hang_on_error(f"YAML parsing error: {exc}")

def load_yaml(stream):
    class CustomLoader(yaml.SafeLoader):
        pass

    CustomLoader.add_constructor('!env', env_constructor)

    return Config(yaml.load(stream, Loader=CustomLoader))

def test_radarr_connection(connection, config=None):
    name = connection["name"]
    url = connection["url"]
    try:
        response = requests.get(
            f"{url}/api",
            params={"apiKey": connection["api_key"]},
            headers={"Content-Type": "application/json"},
            timeout=VALIDATION_REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return True
    except requests.exceptions.ConnectionError as err:
        logger.error(
            f"Cannot reach Radarr '{name}' at {url}: {err}. "
            "Verify the URL is correct and Radarr is running."
        )
        if config is not None and is_transient_exception(err):
            config._last_failure_transient = True
        return False
    except requests.exceptions.Timeout as err:
        logger.error(
            f"Connection to Radarr '{name}' at {url} timed out: {err}. "
            "The server may be slow or overloaded."
        )
        if config is not None:
            config._last_failure_transient = True
        return False
    except requests.exceptions.HTTPError as err:
        status_code = err.response.status_code if err.response is not None else "unknown"
        if status_code == 401:
            logger.error(
                f"Radarr '{name}' authentication failed (HTTP 401): Invalid API key. "
                "Check your api_key configuration."
            )
        elif status_code == 403:
            logger.error(
                f"Radarr '{name}' access denied (HTTP 403): API key may lack permissions."
            )
        elif isinstance(status_code, int) and status_code >= 500:
            logger.error(
                f"Radarr '{name}' server error (HTTP {status_code}): {err}. "
                "Check Radarr logs for details."
            )
            # 5xx errors are typically transient (server overloaded, restarting, etc.)
            if config is not None:
                config._last_failure_transient = True
        else:
            logger.error(f"Radarr '{name}' returned HTTP {status_code}: {err}")
        return False
    except requests.exceptions.RequestException as err:
        logger.error(f"Failed to connect to Radarr '{name}' at {url}: {err}")
        if config is not None and is_transient_exception(err):
            config._last_failure_transient = True
        return False


def _list_of_strings(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _leaving_soon_label(rule):
    """The label a rule's Leaving Soon applies, or None when it applies none."""
    leaving_soon = rule.get("leaving_soon")
    if not isinstance(leaving_soon, dict):
        return None
    labels = leaving_soon.get("labels")
    if not isinstance(labels, dict):
        return None
    return labels.get("name", "leaving-soon")


class Config:
    # Retry policy for transient connection errors during validation. After a
    # host reboot the dependencies can take several minutes to come up, so keep
    # retrying with capped backoff for a long window. If they are still down
    # after that, exit non-zero and let the restart policy try again (#329).
    VALIDATION_BASE_DELAY_SECONDS = 5
    VALIDATION_MAX_DELAY_SECONDS = 300
    VALIDATION_MAX_WAIT_SECONDS = 30 * 60

    def __init__(self, config_file):
        self.settings = config_file
        self._last_failure_transient = False

    def validate(self):
        self._normalize_seerr_config()
        self.validate_known_keys()

        started = time.monotonic()
        attempt = 0
        while True:
            attempt += 1
            self._last_failure_transient = False
            if self.validate_config():
                if self.settings.get("dry_run"):
                    logger.info("Running in dry-run mode, no changes will be made.")
                return

            if not self._last_failure_transient:
                # Permanent error (auth, missing fields, invalid values).
                # Retrying will not help, so hang immediately.
                self.log_and_exit("Invalid configuration, exiting.")

            elapsed = time.monotonic() - started
            remaining = self.VALIDATION_MAX_WAIT_SECONDS - elapsed
            if remaining <= 0:
                break

            delay = min(
                self.VALIDATION_BASE_DELAY_SECONDS * (2 ** (attempt - 1)),
                self.VALIDATION_MAX_DELAY_SECONDS,
                remaining,
            )
            logger.warning(
                "Dependent services not reachable yet (attempt %d, waited %ds of %ds). "
                "Retrying in %ds...",
                attempt,
                elapsed,
                self.VALIDATION_MAX_WAIT_SECONDS,
                delay,
            )
            time.sleep(delay)

        exit_for_restart(
            f"Could not reach dependent services after {attempt} attempts over "
            f"{self.VALIDATION_MAX_WAIT_SECONDS // 60} minutes. "
            "Verify Tautulli/Plex/Radarr/Sonarr/Seerr/Trakt are running and reachable."
        )

    def _normalize_seerr_config(self):
        """Normalize 'overseerr' config keys to 'seerr' for backward compatibility."""
        # Top-level: overseerr → seerr
        if "overseerr" in self.settings and "seerr" not in self.settings:
            logger.info(
                "Config key 'overseerr' is deprecated, use 'seerr' instead. "
                "Overseerr configs will continue to work."
            )
            self.settings["seerr"] = self.settings.pop("overseerr")
        elif "overseerr" in self.settings and "seerr" in self.settings:
            logger.warning(
                "Both 'seerr' and 'overseerr' are configured at root level. "
                "Using 'seerr' and ignoring 'overseerr'."
            )
            del self.settings["overseerr"]

        # Library-level exclusions: exclude.overseerr → exclude.seerr
        for library in self.settings.get("libraries", []):
            exclude = library.get("exclude", {})
            if not exclude:
                continue
            if "overseerr" in exclude and "seerr" not in exclude:
                logger.info(
                    f"Library '{library.get('name')}': exclusion key 'overseerr' is deprecated, "
                    "use 'seerr' instead. Overseerr configs will continue to work."
                )
                exclude["seerr"] = exclude.pop("overseerr")
            elif "overseerr" in exclude and "seerr" in exclude:
                logger.warning(
                    f"Library '{library.get('name')}': both 'seerr' and 'overseerr' exclusions configured. "
                    "Using 'seerr' and ignoring 'overseerr'."
                )
                del exclude["overseerr"]


    def log_and_exit(self, msg):
        hang_on_error(msg)

    def validate_config(self):
        return (
                self.validate_trakt()
                and self.validate_sonarr_and_radarr_instances()
                and self.validate_watch_provider()
                and self.validate_seerr()
                and self.validate_notifications()
                and self.validate_libraries()
                and self.validate_move_root_folders()
        )

    def validate_known_keys(self):
        """Fail on keys the schema does not define, so a typo cannot silently disable a rule."""
        unknown = find_unknown_keys(self.settings)
        for key in unknown:
            logger.error(key.message())
        if unknown:
            self.log_and_exit("Invalid configuration: unknown keys, exiting.")

    def validate_trakt(self):
        if not self.settings.get("trakt"):
            return True
        try:
            t = Trakt(
                self.settings.get("trakt", {}).get("client_id"),
                self.settings.get("trakt", {}).get("client_secret"),
            )
            t.test_connection()
            return True
        except Exception as err:
            error_msg = str(err).lower()
            if "401" in error_msg or "unauthorized" in error_msg or "invalid" in error_msg:
                logger.error(
                    f"Trakt authentication failed: {err}. "
                    "Verify your client_id and client_secret are correct."
                )
            elif is_transient_exception(err):
                logger.error(
                    f"Cannot reach Trakt API: {err}. "
                    "Check your internet connection and firewall settings."
                )
                self._last_failure_transient = True
            else:
                logger.error(f"Trakt connection failed: {err}")
            return False

    def validate_notifications(self):
        """Validate notification configuration if present."""
        notification_config = self.settings.get("notifications")
        if not notification_config:
            return True

        # Validate min_deletions_to_notify is non-negative
        min_deletions = notification_config.get("min_deletions_to_notify", 0)
        if not isinstance(min_deletions, int) or min_deletions < 0:
            self.log_and_exit(
                "notifications.min_deletions_to_notify must be a non-negative integer"
            )

        # Validate webhook method if configured
        webhook_config = notification_config.get("webhook", {})
        if webhook_config:
            method = webhook_config.get("method", "POST")
            if method not in ["POST", "PUT"]:
                self.log_and_exit(
                    f"Invalid webhook method '{method}'. Supported values are POST and PUT."
                )

        # Log configured providers
        providers = []
        if notification_config.get("discord", {}).get("webhook_url"):
            providers.append("discord")
        if notification_config.get("slack", {}).get("webhook_url"):
            providers.append("slack")
        if notification_config.get("telegram", {}).get("bot_token") and notification_config.get("telegram", {}).get("chat_id"):
            providers.append("telegram")
        if notification_config.get("webhook", {}).get("url"):
            providers.append("webhook")

        if providers:
            logger.info(f"Notification providers configured: {', '.join(providers)}")
        elif notification_config.get("enabled", True):
            logger.warning("Notifications enabled but no providers configured")

        return True

    def validate_seerr(self):
        """Validate Seerr connection if configured."""
        seerr_config = self.settings.get("seerr")
        if not seerr_config:
            return True

        if not seerr_config.get("url"):
            logger.error("Seerr URL is required when seerr is configured.")
            return False

        if not seerr_config.get("api_key"):
            logger.error("Seerr API key is required when seerr is configured.")
            return False

        try:
            ssl_verify = self.settings.get("ssl_verify", False)
            seerr = Seerr(
                seerr_config.get("url"),
                seerr_config.get("api_key"),
                ssl_verify=ssl_verify,
            )
            if not seerr.test_connection():
                logger.error(
                    f"Failed to connect to Seerr at {seerr_config.get('url')}, check your configuration."
                )
                # Retry only connection problems and 5xx. Auth errors are permanent.
                if seerr.last_error_transient:
                    self._last_failure_transient = True
                return False
            return True
        except Exception as err:
            error_msg = str(err).lower()
            url = seerr_config.get('url')
            if "401" in error_msg or "403" in error_msg or "unauthorized" in error_msg:
                logger.error(
                    f"Seerr authentication failed at {url}: {err}. "
                    "Verify your API key is correct."
                )
            elif is_transient_exception(err):
                logger.error(
                    f"Cannot reach Seerr at {url}: {err}. "
                    "Check the URL and ensure Seerr is running."
                )
                self._last_failure_transient = True
            elif "ssl" in error_msg or "certificate" in error_msg:
                logger.error(
                    f"SSL error connecting to Seerr at {url}: {err}. "
                    "Try setting ssl_verify: false in your config if using self-signed certificates."
                )
            else:
                logger.error(f"Seerr connection failed at {url}: {err}")
            return False

    def validate_settings_for_instance(self, library):
        instance_type = "radarr" if "radarr" in library else "sonarr"
        for setting in library:
            if (
                    setting in SETTINGS_PER_INSTANCE
                    and instance_type not in SETTINGS_PER_INSTANCE[setting]
            ):
                self.log_and_exit(
                    f"'{setting}' can only be set for instances of type: {SETTINGS_PER_INSTANCE[setting]}"
                )

    def validate_sonarr_and_radarr_instances(self):
        sonarr_settings = self.settings.get("sonarr", [])
        radarr_settings = self.settings.get("radarr", [])

        # Check if sonarr_settings and radarr_settings are lists
        if not isinstance(sonarr_settings, list) or not isinstance(
                radarr_settings, list
        ):
            self.log_and_exit(
                "sonarr and radarr settings should be a list of dictionaries."
            )

        return all(
            self.test_api_connection(connection)
            for connection in sonarr_settings
        ) and all(
            test_radarr_connection(connection, config=self)
            for connection in radarr_settings
        )

    def test_api_connection(self, connection):
        name = connection['name']
        url = connection['url']
        try:
            response = requests.get(
                f"{url}/api",
                params={"apiKey": connection["api_key"]},
                headers={"Content-Type": "application/json"},
                timeout=VALIDATION_REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            return True
        except requests.exceptions.ConnectionError as err:
            logger.error(
                f"Cannot reach Sonarr instance '{name}' at {url}: {err}. "
                "Verify the URL is correct and Sonarr is running."
            )
            if is_transient_exception(err):
                self._last_failure_transient = True
            return False
        except requests.exceptions.Timeout as err:
            logger.error(
                f"Connection to Sonarr '{name}' at {url} timed out: {err}. "
                "The server may be slow or overloaded."
            )
            self._last_failure_transient = True
            return False
        except requests.exceptions.HTTPError as err:
            status_code = err.response.status_code if err.response is not None else "unknown"
            if status_code == 401:
                logger.error(
                    f"Sonarr '{name}' authentication failed (HTTP 401): Invalid API key. "
                    "Check your api_key configuration."
                )
            elif status_code == 403:
                logger.error(
                    f"Sonarr '{name}' access denied (HTTP 403): API key may lack permissions."
                )
            elif isinstance(status_code, int) and status_code >= 500:
                logger.error(
                    f"Sonarr '{name}' server error (HTTP {status_code}): {err}. "
                    "Check Sonarr logs for details."
                )
                # 5xx is typically transient (overloaded, restarting, etc.)
                self._last_failure_transient = True
            else:
                logger.error(f"Sonarr '{name}' returned HTTP {status_code}: {err}")
            return False
        except requests.exceptions.RequestException as err:
            logger.error(f"Failed to connect to Sonarr '{name}' at {url}: {err}")
            if is_transient_exception(err):
                self._last_failure_transient = True
            return False

    def validate_watch_provider(self):
        tautulli_config = self.settings.get("tautulli")
        if tautulli_config:
            return self._validate_tautulli_watch_provider()

        if self.settings.get("tracearr"):
            return self._validate_tracearr_watch_provider()

        return self._validate_plex_watch_provider()

    def _validate_tracearr_watch_provider(self):
        tracearr_config = self.settings.get("tracearr")
        try:
            from app.modules.tracearr import Tracearr

            ssl_verify = self.settings.get("ssl_verify", False)
            provider = Tracearr(
                tracearr_config["url"],
                tracearr_config["api_key"],
                ssl_verify=ssl_verify,
                server_name=tracearr_config.get("server_name"),
            )
            provider.test_connection()
            logger.info("Using Tracearr as watch data provider (no Tautulli configured)")
            return True
        except KeyError:
            logger.error(
                "Tracearr configuration is incomplete. "
                "Add a 'tracearr' section with 'url' and 'api_key' to your config."
            )
            return False
        except Exception as err:
            url = (tracearr_config or {}).get("url", "unknown")
            error_msg = str(err).lower()
            if "401" in error_msg or "403" in error_msg or "unauthorized" in error_msg:
                logger.error(
                    f"Tracearr authentication failed at {url}: {err}. "
                    "Verify your API key is an owner key from Settings > Data & API > API."
                )
            elif is_transient_exception(err):
                logger.error(
                    f"Cannot reach Tracearr at {url}: {err}. "
                    "Check the URL and ensure Tracearr 2.0 or later is running."
                )
                self._last_failure_transient = True
            else:
                logger.error(f"Tracearr connection failed at {url}: {err}")
            return False

    def _validate_plex_watch_provider(self):
        plex_config = self.settings.get("plex")
        if not plex_config:
            logger.error(
                "No watch data provider configured. "
                "Add a 'tautulli' section with 'url' and 'api_key', a 'tracearr' "
                "section with 'url' and 'api_key', or configure "
                "'plex' with 'url' and 'token' to use Plex directly."
            )
            return False

        try:
            from app.modules.plex_watch_provider import PlexWatchProvider

            ssl_verify = self.settings.get("ssl_verify", False)
            plex_provider = PlexWatchProvider(
                plex_config["url"], plex_config["token"], ssl_verify=ssl_verify
            )
            plex_provider.test_connection()
            logger.info("Using Plex as watch data provider (no Tautulli or Tracearr configured)")
            return True
        except Exception as err:
            url = plex_config.get("url", "unknown")
            error_msg = str(err).lower()
            if "401" in error_msg or "unauthorized" in error_msg:
                logger.error(
                    f"Plex authentication failed at {url}: {err}. "
                    "Verify your Plex token is correct."
                )
            elif is_transient_exception(err):
                logger.error(
                    f"Cannot reach Plex at {url}: {err}. "
                    "Check the URL and ensure Plex is running."
                )
                self._last_failure_transient = True
            else:
                logger.error(f"Plex connection failed at {url}: {err}")
            return False

    def _validate_tautulli_watch_provider(self):
        try:
            tautulli_config = self.settings.get("tautulli")
            if not tautulli_config:
                raise KeyError
            tautulli = Tautulli(tautulli_config["url"], tautulli_config["api_key"])
            tautulli.test_connection()
        except KeyError:
            logger.error(
                "Tautulli configuration not found. "
                "Add 'tautulli' section with 'url' and 'api_key' to your config."
            )
            return False
        except Exception as err:
            url = tautulli_config.get('url', 'unknown')
            error_msg = str(err).lower()
            if "401" in error_msg or "unauthorized" in error_msg or "invalid" in error_msg:
                logger.error(
                    f"Tautulli authentication failed at {url}: {err}. "
                    "Verify your API key is correct (Settings -> Web Interface -> API Key)."
                )
            elif is_transient_exception(err):
                logger.error(
                    f"Cannot reach Tautulli at {url}: {err}. "
                    "Check the URL and ensure Tautulli is running."
                )
                self._last_failure_transient = True
            else:
                logger.error(f"Tautulli connection failed at {url}: {err}")
            return False

        return True

    def validate_libraries(self):
        trakt_configured = self.settings.get("trakt") is not None
        libraries = self.settings.get("libraries", [])

        if not libraries:
            self.log_and_exit(
                "No libraries configured. Please check your configuration."
            )

        for library in libraries:
            self.validate_library_connections(library)
            self.validate_disk_size_threshold(library)
            self.validate_trakt_configuration(library, trakt_configured)
            self.validate_action_mode(library)
            self.validate_library_root_folder(library)
            self.validate_watch_status(library)
            self.validate_sort_configuration(library)
            self.validate_settings_for_instance(library)
            self.validate_justwatch_exclusions(library)
            self.validate_radarr_exclusions(library)
            self.validate_sonarr_exclusions(library)
            self.validate_inclusions(library)
            self.validate_quality_rules(library)
            self.validate_seerr_exclusions(library)
            self.validate_leaving_soon(library)

        self.validate_leaving_soon_state_keys()
        return True

    def validate_justwatch_exclusions(self, library):
        """Validate JustWatch exclusion configuration for a library."""
        jw_exclusions = library.get("exclude", {}).get("justwatch", {})
        if not jw_exclusions:
            return True

        # Check that available_on and not_available_on are mutually exclusive
        if jw_exclusions.get("available_on") and jw_exclusions.get("not_available_on"):
            self.log_and_exit(
                f"JustWatch exclusions in library '{library.get('name')}': "
                "'available_on' and 'not_available_on' are mutually exclusive. Use only one."
            )

        # Require country setting (from library config or global config)
        global_jw = self.settings.get("justwatch", {})
        library_country = jw_exclusions.get("country")
        global_country = global_jw.get("country")

        if not library_country and not global_country:
            self.log_and_exit(
                f"JustWatch exclusions in library '{library.get('name')}' require a 'country' setting. "
                "Set it either in the library's exclude.justwatch.country or globally in justwatch.country."
            )

        # Validate that providers is a list if provided
        for mode in ["available_on", "not_available_on"]:
            providers = jw_exclusions.get(mode)
            if providers is not None and not isinstance(providers, list):
                self.log_and_exit(
                    f"JustWatch exclusions in library '{library.get('name')}': "
                    f"'{mode}' must be a list of provider names."
                )

    def validate_library_connections(self, library):
        self.validate_connection(library, "sonarr")
        self.validate_connection(library, "radarr")

    def validate_connection(self, library, connection_name):
        if connection_name in library and not any(
                connection["name"] == library[connection_name]
                for connection in self.settings.get(connection_name, [])
        ):
            self.log_and_exit(
                f"{connection_name.capitalize()} '{library[connection_name]}' is not configured. Please check your configuration."
            )

    def validate_disk_size_threshold(self, library):
        for item in library.get("disk_size_threshold", []):
            path = item.get("path")
            threshold = item.get("threshold")

            try:
                validate_units(threshold)
            except ValueError as err:
                self.log_and_exit(
                    f"Invalid threshold '{threshold}' for path '{path}' in library '{library.get('name')}': {err}"
                )

    def validate_trakt_configuration(self, library, trakt_configured):
        if (
                (library.get("exclude", {}).get("trakt") or {}).get("lists")
                and not trakt_configured
        ):
            logger.warning(
                f"Library '{library['name']}' has Trakt list exclusions but there is no "
                "top-level trakt section. Lists that need the Trakt API will fail to fetch "
                "(user lists, watchlist, favorites, popular, trending), so this library "
                "will be skipped each run with nothing deleted. Lists deleterr can't read "
                "(anticipated, boxoffice and the daily/weekly/monthly/yearly lists) are "
                "ignored and do not stop deletion. Add a trakt section with client_id and "
                "client_secret to use the lists."
            )

    def validate_action_mode(self, library):
        if library["action_mode"] not in VALID_ACTION_MODES:
            self.log_and_exit(
                f"Invalid action_mode '{library['action_mode']}' in library '{library['name']}', "
                f"it should be one of: {', '.join(repr(mode) for mode in VALID_ACTION_MODES)}."
            )

        # Validate settings per action
        for setting in library:
            # A setting that is off does nothing, so it may stay in the config.
            if library[setting] and setting in SETTINGS_PER_ACTION and library[
                "action_mode"
            ] not in SETTINGS_PER_ACTION.get(setting, []):
                self.log_and_exit(
                    f"'{setting}' can only be set when action_mode is "
                    f"{' or '.join(repr(mode) for mode in SETTINGS_PER_ACTION[setting])}, "
                    f"not '{library['action_mode']}', for library '{library['name']}'."
                )

        if library["action_mode"] == "move":
            move = library.get("move")
            root = move.get("root_folder") if isinstance(move, dict) else None
            if not isinstance(root, str) or not root.strip():
                self.log_and_exit(
                    f"Library '{library['name']}': action_mode 'move' requires move.root_folder."
                )

    def validate_library_root_folder(self, library):
        """Reject an explicit library root_folder that cannot limit the rule."""
        if "root_folder" not in library:
            return
        root = library.get("root_folder")
        if not isinstance(root, str) or not root.strip():
            self.log_and_exit(
                f"Library '{library.get('name')}': root_folder must be a non-empty path."
            )

    def validate_move_root_folders(self):
        """Each move library's root folder must already exist on its Radarr or Sonarr instance."""
        for library in self.settings.get("libraries", []):
            if library.get("action_mode") != "move":
                continue
            root = ((library.get("move") or {}).get("root_folder") or "").strip()
            instance_name = library.get("radarr") or library.get("sonarr")
            connections = self.settings.get("radarr" if library.get("radarr") else "sonarr", [])
            connection = next((item for item in connections if item.get("name") == instance_name), None)
            if connection is None:
                continue
            client = (
                DRadarr(connection["name"], connection["url"], connection["api_key"])
                if library.get("radarr")
                else DSonarr(connection["name"], connection["url"], connection["api_key"])
            )
            try:
                folders = client.get_root_folder() or []
            except Exception as err:
                logger.error(
                    f"Could not read root folders from '{instance_name}' to check "
                    f"move.root_folder '{root}' for library '{library['name']}': {err}"
                )
                if is_transient_exception(err):
                    self._last_failure_transient = True
                return False
            known = {
                normalize_path(folder.get("path"))
                for folder in folders
                if isinstance(folder, dict) and folder.get("path")
            }
            if normalize_path(root) not in known:
                listed = ", ".join(sorted(known)) or "none"
                self.log_and_exit(
                    f"Library '{library['name']}': move.root_folder '{root}' does not exist "
                    f"in '{instance_name}'. Existing root folders: {listed}."
                )
        return True

    def validate_watch_status(self, library):
        if "watch_status" in library and library["watch_status"] not in [
            "watched",
            "unwatched",
        ]:
            self.log_and_exit(
                f"Invalid watch_status '{library.get('watch_status')}' in library '{library.get('name')}', it must be either 'watched', 'unwatched', or not set."
            )

        if (
                "watch_status" in library
                and "apply_last_watch_threshold_to_collections" in library
        ):
            self.log_and_exit(
                f"'apply_last_watch_threshold_to_collections' cannot be used when 'watch_status' is set in "
                f"library '{library.get('name')}'. This would mean entire collections would be deleted when a "
                f"single item in the collection meets the watch_status criteria."
            )

    def validate_sort_configuration(self, library):
        if sort_config := library.get("sort", {}):
            sort_field = sort_config.get("field")
            sort_order = sort_config.get("order")

            # Support comma-separated fields for multi-level sorting
            if sort_field:
                fields = [f.strip() for f in sort_field.split(",")]
                for field in fields:
                    if field not in VALID_SORT_FIELDS:
                        self.log_and_exit(
                            f"Invalid sort field '{field}' in library '{library['name']}', supported values are {VALID_SORT_FIELDS}."
                        )

            # Support comma-separated orders for multi-level sorting
            if sort_order:
                orders = [o.strip() for o in sort_order.split(",")]
                for order in orders:
                    if order not in VALID_SORT_ORDERS:
                        self.log_and_exit(
                            f"Invalid sort order '{order}' in library '{library['name']}', supported values are {VALID_SORT_ORDERS}."
                        )

    def validate_radarr_exclusions(self, library):
        exclude = library.get("exclude", {})

        # If exclude is not set, no need to validate
        if not exclude:
            return True

        radar_exclusions = exclude.get("radarr", {})
        if not radar_exclusions:
            return True

        if not library.get("radarr"):
            self.log_and_exit(
                f"Radarr exclusions set for library '{library['name']}' but no radarr instance is set."
            )

        radarr_settings = self.settings.get("radarr", [])
        # Warn if tags do not exist in radarr
        if "tags" in radar_exclusions:
            for connection in radarr_settings:
                radarr_instance = DRadarr(connection["name"], connection["url"], connection["api_key"])
                tags = radarr_instance.get_tags()
                for tag in radar_exclusions["tags"]:
                    if tag not in [t["label"] for t in tags]:
                        logger.warning(
                            f"Radarr tag '{tag}' does not exist in instance '{connection['name']}'"
                        )

        # Warn if quality profiles do not exist in radarr
        if "quality_profiles" in radar_exclusions:
            for connection in radarr_settings:
                radarr_instance = DRadarr(connection["name"], connection["url"], connection["api_key"])
                profiles = radarr_instance.get_quality_profiles()
                for profile in radar_exclusions["quality_profiles"]:
                    if profile not in [p["name"] for p in profiles]:
                        logger.warning(
                            f"Radarr profile '{profile}' does not exist in instance '{connection['name']}'"
                        )

        return True

    def validate_sonarr_exclusions(self, library):
        exclude = library.get("exclude", {})

        # If exclude is not set, no need to validate
        if not exclude:
            return True

        sonarr_exclusions = exclude.get("sonarr", {})
        if not sonarr_exclusions:
            return True

        if not library.get("sonarr"):
            self.log_and_exit(
                f"Sonarr exclusions set for library '{library['name']}' but no sonarr instance is set."
            )

        # Validate status values
        valid_statuses = ["continuing", "ended", "upcoming", "deleted"]
        if "status" in sonarr_exclusions:
            for status in sonarr_exclusions["status"]:
                if status.lower() not in valid_statuses:
                    self.log_and_exit(
                        f"Invalid Sonarr status '{status}' in library '{library['name']}'. Supported values are {valid_statuses}."
                    )

        sonarr_settings = self.settings.get("sonarr", [])
        # Warn if tags do not exist in sonarr
        if "tags" in sonarr_exclusions:
            for connection in sonarr_settings:
                sonarr_instance = DSonarr(connection["name"], connection["url"], connection["api_key"])
                tags = sonarr_instance.get_tags()
                for tag in sonarr_exclusions["tags"]:
                    if tag.lower() not in [t["label"].lower() for t in tags]:
                        logger.warning(
                            f"Sonarr tag '{tag}' does not exist in instance '{connection['name']}'"
                        )

        # Warn if quality profiles do not exist in sonarr
        if "quality_profiles" in sonarr_exclusions:
            for connection in sonarr_settings:
                sonarr_instance = DSonarr(connection["name"], connection["url"], connection["api_key"])
                profiles = sonarr_instance.get_quality_profiles()
                for profile in sonarr_exclusions["quality_profiles"]:
                    if profile not in [p["name"] for p in profiles]:
                        logger.warning(
                            f"Sonarr profile '{profile}' does not exist in instance '{connection['name']}'"
                        )

        return True

    def validate_inclusions(self, library):
        include = library.get("include")
        if include is None:
            return True
        name = library.get("name")
        if not isinstance(include, dict):
            self.log_and_exit(
                f"include in library '{name}' must be a mapping of rules, or left out"
            )

        labels = include.get("plex_labels")
        if labels is not None and not _list_of_strings(labels):
            self.log_and_exit(
                f"include.plex_labels in library '{name}' must be a list of labels"
            )

        for instance in ("radarr", "sonarr"):
            section = include.get(instance)
            if section is None:
                continue
            if not isinstance(section, dict):
                self.log_and_exit(
                    f"include.{instance} in library '{name}' must be a mapping"
                )
            if section and not library.get(instance):
                self.log_and_exit(
                    f"{instance.capitalize()} inclusions set for library '{name}' "
                    f"but no {instance} instance is set."
                )
            tags = section.get("tags")
            if tags is not None and not _list_of_strings(tags):
                self.log_and_exit(
                    f"include.{instance}.tags in library '{name}' must be a list of tags"
                )

        if _list_of_strings(labels):
            self._reject_leaving_soon_labels(library, labels)
        return True

    def validate_quality_rules(self, library):
        """Validate library quality limits and exclude.quality."""
        name = library.get("name")
        exclude = library.get("exclude")
        exclude_quality = exclude.get("quality") if isinstance(exclude, dict) else None
        self._validate_quality_block(library.get("quality"), f"quality in library '{name}'")
        self._validate_quality_block(exclude_quality, f"exclude.quality in library '{name}'")
        return True

    def _validate_quality_block(self, rules, label):
        if rules is None:
            return
        if not isinstance(rules, dict):
            self.log_and_exit(f"{label} must be a mapping of rules, or left out")

        for field in ("resolutions", "video_codecs"):
            value = rules.get(field)
            if value is not None and not _list_of_strings(value):
                self.log_and_exit(f"{label}.{field} must be a list of names")

        min_bitrate = rules.get("min_bitrate")
        max_bitrate = rules.get("max_bitrate")
        for field, value in (("min_bitrate", min_bitrate), ("max_bitrate", max_bitrate)):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                self.log_and_exit(f"{label}.{field} must be a whole number of kbps, 0 or more")

        if (
            isinstance(min_bitrate, int)
            and isinstance(max_bitrate, int)
            and not isinstance(min_bitrate, bool)
            and not isinstance(max_bitrate, bool)
            and min_bitrate > max_bitrate
        ):
            self.log_and_exit(f"{label}: min_bitrate cannot be greater than max_bitrate")

    def _reject_leaving_soon_labels(self, library, labels):
        """A force-delete label must not be a Leaving Soon label of this Plex library.

        Any rule for the library counts. A sibling tags the same Plex titles, so
        including its label would delete them during the sibling's warning period.
        """
        wanted = {label.lower() for label in labels}
        own_name = library.get("name")
        own_key = own_name.lower().strip() if isinstance(own_name, str) else None
        for rule in self.settings.get("libraries") or []:
            if not isinstance(rule, dict) or own_key is None:
                continue
            rule_name = rule.get("name")
            if not isinstance(rule_name, str) or rule_name.lower().strip() != own_key:
                continue
            configured = _leaving_soon_label(rule)
            if configured is None or str(configured).lower() not in wanted:
                continue
            if rule is library:
                self.log_and_exit(
                    f"include.plex_labels in library '{own_name}' lists '{configured}', "
                    "the label Leaving Soon puts on the titles it tags. Every tagged title would be "
                    "force-included and could not be saved by watching it. Use a different label."
                )
            other = rule.get("id") or rule_name
            self.log_and_exit(
                f"include.plex_labels in library '{own_name}' lists '{configured}', "
                f"the label Leaving Soon on the '{other}' rule puts on the titles it tags "
                "in this Plex library. Those titles would be force-included before their "
                "warning period ends. Use a different label."
            )

        from app.media_cleaner import is_days_left_label

        countdown_labels = [
            label for label in labels
            if is_days_left_label(str(label).lower())
        ]
        if not countdown_labels:
            return
        for rule in self.settings.get("libraries") or []:
            if not isinstance(rule, dict) or own_key is None:
                continue
            rule_name = rule.get("name")
            if not isinstance(rule_name, str) or rule_name.lower().strip() != own_key:
                continue
            leaving_soon = rule.get("leaving_soon")
            labels_config = leaving_soon.get("labels") if isinstance(leaving_soon, dict) else None
            if not isinstance(labels_config, dict) or not labels_config.get("days_left"):
                continue
            if not labels_config.get("name", "leaving-soon"):
                continue
            listed = countdown_labels[0]
            self.log_and_exit(
                f"include.plex_labels in library '{own_name}' lists '{listed}', "
                "a leaving-<N>d countdown label written while leaving_soon.labels.days_left "
                "is enabled for this Plex library. Tagged titles would be force-included "
                "and could not be saved by watching them. Use a different label."
            )

    def validate_leaving_soon(self, library):
        """Validate leaving_soon configuration for a library."""
        leaving_soon = library.get("leaving_soon")
        if not leaving_soon:
            return True

        duration = leaving_soon.get("duration")
        if duration:
            from app.media_cleaner import parse_leaving_soon_duration

            try:
                parse_leaving_soon_duration(duration)
            except ValueError as e:
                self.log_and_exit(
                    f"Invalid leaving_soon duration '{duration}' in library "
                    f"'{library.get('name')}': {e}"
                )

        labels = leaving_soon.get("labels")
        if isinstance(labels, dict) and labels.get("days_left") and not labels.get("name", "leaving-soon"):
            self.log_and_exit(
                f"leaving_soon.labels.days_left in library '{library.get('name')}' "
                "requires leaving_soon.labels.name"
            )

        if isinstance(labels, dict) and labels.get("days_left"):
            from app.media_cleaner import is_days_left_label

            label_name = labels.get("name", "leaving-soon")
            if label_name and is_days_left_label(str(label_name).lower()):
                self.log_and_exit(
                    f"leaving_soon.labels.name '{label_name}' in library "
                    f"'{library.get('name')}' cannot be a leaving-<N>d countdown label "
                    "when leaving_soon.labels.days_left is enabled"
                )

        return True

    def validate_leaving_soon_state_keys(self):
        """Reject colliding Leaving Soon state keys across library rules."""
        from app.state import (
            StateManager,
            find_ambiguous_leaving_soon_migrations,
            find_leaving_soon_state_key_collisions,
        )

        libraries = self.settings.get("libraries", [])
        from app.media_cleaner import archive_delete_library

        expanded = list(libraries)
        for library in libraries:
            if not isinstance(library, dict):
                continue
            archive = archive_delete_library(library)
            if archive is not None and archive.get("leaving_soon"):
                expanded.append(archive)
        errors = find_leaving_soon_state_key_collisions(expanded)
        if errors:
            self.log_and_exit(errors[0])
        state = StateManager().load().get("leaving_soon", {})
        errors = find_ambiguous_leaving_soon_migrations(libraries, state)
        if errors:
            self.log_and_exit(errors[0])
        return True

    def validate_seerr_exclusions(self, library):
        """Validate Seerr exclusion configuration for a library."""
        seerr_exclusions = library.get("exclude", {}).get("seerr", {})
        if not seerr_exclusions:
            return True

        # Require global Seerr config if exclusions are used
        if not self.settings.get("seerr"):
            self.log_and_exit(
                f"Seerr exclusions in library '{library.get('name')}' require a global 'seerr' configuration. "
                "Add seerr.url and seerr.api_key to your config."
            )

        # Validate mode
        valid_modes = ["exclude", "include_only"]
        mode = seerr_exclusions.get("mode", "exclude")
        if mode not in valid_modes:
            self.log_and_exit(
                f"Invalid Seerr exclusion mode '{mode}' in library '{library.get('name')}'. "
                f"Supported values are {valid_modes}."
            )

        # Validate users list format
        users = seerr_exclusions.get("users")
        if users is not None and not isinstance(users, list):
            self.log_and_exit(
                f"Seerr exclusions in library '{library.get('name')}': "
                "'users' must be a list of usernames or emails."
            )

        # Validate request_status list format
        request_status = seerr_exclusions.get("request_status")
        if request_status is not None:
            if not isinstance(request_status, list):
                self.log_and_exit(
                    f"Seerr exclusions in library '{library.get('name')}': "
                    "'request_status' must be a list of status values."
                )
            valid_statuses = ["pending", "approved", "declined"]
            for status in request_status:
                if status.lower() not in valid_statuses:
                    self.log_and_exit(
                        f"Invalid Seerr request_status '{status}' in library '{library.get('name')}'. "
                        f"Supported values are {valid_statuses}."
                    )

        # Validate min_request_age_days format
        min_request_age_days = seerr_exclusions.get("min_request_age_days")
        if min_request_age_days is not None:
            if not isinstance(min_request_age_days, int) or min_request_age_days < 0:
                self.log_and_exit(
                    f"Seerr exclusions in library '{library.get('name')}': "
                    "'min_request_age_days' must be a non-negative integer."
                )

        # Validate protect_unwatched_requesters
        protect_config = seerr_exclusions.get("protect_unwatched_requesters", {})
        if protect_config:
            protect_min_age = protect_config.get("min_request_age_days")
            if protect_min_age is not None:
                if not isinstance(protect_min_age, int) or protect_min_age < 0:
                    self.log_and_exit(
                        f"Seerr exclusions in library '{library.get('name')}': "
                        "'protect_unwatched_requesters.min_request_age_days' must be a non-negative integer."
                    )

            protect_max_days = protect_config.get("max_protection_days")
            if protect_max_days is not None:
                if not isinstance(protect_max_days, int) or protect_max_days < 0:
                    self.log_and_exit(
                        f"Seerr exclusions in library '{library.get('name')}': "
                        "'protect_unwatched_requesters.max_protection_days' must be a non-negative integer."
                    )

            if (protect_min_age is not None and protect_max_days is not None
                    and protect_min_age >= protect_max_days):
                self.log_and_exit(
                    f"Overseerr exclusions in library '{library.get('name')}': "
                    "'protect_unwatched_requesters.min_request_age_days' must be less than 'max_protection_days'."
                )

            protect_mapping = protect_config.get("user_mapping")
            if protect_mapping is not None and not isinstance(protect_mapping, dict):
                self.log_and_exit(
                    f"Overseerr exclusions in library '{library.get('name')}': "
                    "'protect_unwatched_requesters.user_mapping' must be a dictionary."
                )

        return True
