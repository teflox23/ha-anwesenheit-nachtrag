"""Blocking TR-064 access to the FRITZ!Box WLAN event log.

The device-log URL carries a session id. It is never logged.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging

from .const import AUTH_BACKOFF, CONNECT_BACKOFF_SECONDS
from .parser import describe_device_log_xml, parse_device_log_xml, parse_plain_device_log

_LOGGER = logging.getLogger(__name__)

_AUTH_ERROR_NAMES = frozenset({"FritzAuthorizationError", "FritzSecurityError"})


class FritzLoginRejected(Exception):
    """The box rejected the username or password, or the user lacks rights."""


class FritzUnreachable(Exception):
    """The box could not be asked for its log."""


class AttemptGate:
    """Stop repeated login attempts from locking the FRITZ!Box user out."""

    def __init__(self) -> None:
        """Start with no backoff."""
        self._fail_streak = 0
        self.next_at: datetime | None = None

    def allow(self, now: datetime) -> bool:
        """Return whether a new login attempt may be made."""
        return self.next_at is None or now >= self.next_at

    def note_auth_failure(self, now: datetime) -> datetime:
        """Block further attempts after a rejected login."""
        self.next_at = now + AUTH_BACKOFF
        return self.next_at

    def note_connection_failure(self, now: datetime) -> datetime:
        """Grow the wait after a connection failure. The wait is capped at an hour."""
        index = min(self._fail_streak, len(CONNECT_BACKOFF_SECONDS) - 1)
        self._fail_streak += 1
        self.next_at = now + timedelta(seconds=CONNECT_BACKOFF_SECONDS[index])
        return self.next_at

    def note_success(self) -> None:
        """Clear the backoff after a successful fetch."""
        self._fail_streak = 0
        self.next_at = None


def is_auth_error(err: BaseException) -> bool:
    """Return whether this failure is a rejected login rather than a dead link."""
    if type(err).__name__ in _AUTH_ERROR_NAMES:
        return True
    response = getattr(err, "response", None)
    return getattr(response, "status_code", None) in {401, 403}


def device_log_url(address: str, port: int, path: str) -> str:
    """Join the TR-064 host with NewDeviceLogPath and request the WLAN filter.

    ``address`` is FritzConnection.address, which already includes the scheme.
    """
    if "filter=" not in path:
        separator = "&" if "?" in path else "?"
        path = f"{path}{separator}filter=wlan"
    if path.startswith(("http://", "https://")):
        return path
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{address.rstrip('/')}:{port}{path}"


def _connect(host: str, username: str, password: str):
    """Open one TR-064 session. The caller closes it."""
    from fritzconnection import FritzConnection

    return FritzConnection(
        address=host,
        user=username,
        password=password,
        timeout=60,
        use_tls=False,
        use_cache=False,
        pool_connections=1,
        pool_maxsize=1,
        redact_debug_log=True,
    )


def _close(connection) -> None:
    session = getattr(connection, "session", None)
    close = getattr(session, "close", None)
    if close is not None:
        close()


def _fetch_via_log_path(connection) -> list[dict[str, str]]:
    """Prefer DeviceInfo1.X_AVM-DE_GetDeviceLogPath and GET that URL."""
    result = connection.call_action("DeviceInfo1", "X_AVM-DE_GetDeviceLogPath")
    path = result["NewDeviceLogPath"]
    url = device_log_url(connection.address, connection.port, path)
    response = connection.session.get(url, timeout=getattr(connection, "timeout", 60))
    try:
        status = getattr(response, "status_code", 200)
        if status in {401, 403}:
            error = OSError(f"http {status}")
            error.response = response  # type: ignore[attr-defined]
            raise error
        if status >= 400:
            raise FritzUnreachable("device log http error")
        content_type = ""
        headers = getattr(response, "headers", None) or {}
        content_type = headers.get("Content-Type", "")
        if "html" in content_type.lower():
            raise FritzUnreachable("device log path returned html")
        text = response.text or ""
        try:
            rows = parse_device_log_xml(text)
        except Exception as err:
            if type(err).__name__ != "ParseError":
                raise
            rows = []
        root_tag, children = describe_device_log_xml(text)
        _LOGGER.debug(
            "device log path bytes=%s root=%s children=%s rows=%s",
            len(text),
            root_tag,
            ",".join(children),
            len(rows),
        )
        return rows
    finally:
        close = getattr(response, "close", None)
        if close is not None:
            close()


def _fetch_via_status(connection) -> list[dict[str, str]]:
    """Fall back to FritzStatus.get_avm_device_log."""
    from fritzconnection.lib.fritzstatus import FritzStatus

    device_log = FritzStatus(connection).get_avm_device_log(filter="wlan")
    return [
        {
            "id": event.id or "",
            "group": event.group or "",
            "date": event.date or "",
            "time": event.time or "",
            "msg": event.msg or "",
        }
        for event in device_log
    ]


def _fetch_plain(connection) -> list[dict[str, str]]:
    """Fall back to DeviceInfo1.GetDeviceLog plain text."""
    result = connection.call_action("DeviceInfo1", "GetDeviceLog")
    return parse_plain_device_log(result.get("NewDeviceLog") or "")


def read_wlan_log(connection) -> list[dict[str, str]]:
    """Read WLAN rows, trying the XML path, then the library, then plain text.

    An empty result is not success: the next reader is tried. An authentication
    error is not retried. If every reader is empty, return no rows.
    """
    readers = (_fetch_via_log_path, _fetch_via_status, _fetch_plain)
    last_error: Exception | None = None
    saw_empty = False
    for reader in readers:
        try:
            rows = reader(connection)
        except Exception as err:
            if is_auth_error(err):
                raise
            last_error = err
            _LOGGER.debug(
                "wlan log reader %s failed (%s)", reader.__name__, type(err).__name__
            )
            continue
        if rows:
            return rows
        saw_empty = True
        _LOGGER.debug("wlan log reader %s returned no rows", reader.__name__)
    if last_error is not None and not saw_empty:
        raise FritzUnreachable("device log unavailable") from last_error
    return []


def verify_login(host: str, username: str, password: str) -> None:
    """Check the TR-064 login once. Used by the config flow."""
    connection = None
    try:
        connection = _connect(host, username, password)
        connection.call_action("DeviceInfo1", "GetInfo")
    except Exception as err:
        if is_auth_error(err):
            raise FritzLoginRejected("login rejected") from err
        raise FritzUnreachable("unreachable") from err
    finally:
        if connection is not None:
            _close(connection)


def fetch_log_and_uptime(host: str, username: str, password: str) -> tuple[list[dict[str, str]], int]:
    """Return WLAN log rows and DeviceInfo NewUpTime. Blocking."""
    connection = None
    try:
        connection = _connect(host, username, password)
        info = connection.call_action("DeviceInfo1", "GetInfo")
        uptime = int(info.get("NewUpTime") or 0)
        return read_wlan_log(connection), uptime
    except Exception as err:
        if isinstance(err, (FritzLoginRejected, FritzUnreachable)):
            raise
        if is_auth_error(err):
            raise FritzLoginRejected("login rejected") from err
        raise FritzUnreachable("unreachable") from err
    finally:
        if connection is not None:
            _close(connection)
