"""TR-064 log fetch, without contacting a device."""

from datetime import datetime, timedelta, timezone

from custom_components.anwesenheit_nachtrag.fritz_client import (
    AttemptGate,
    device_log_url,
    is_auth_error,
    read_wlan_log,
)

MAC_A = "02:00:00:00:00:01"
UTC = timezone.utc
XML = f"""<?xml version="1.0"?>
<devicelog>
  <event>
    <id>1</id>
    <group>wlan</group>
    <date>01.01.20</date>
    <time>09:00:00</time>
    <msg>WLAN-Gerät angemeldet. MAC-Adresse: {MAC_A}.</msg>
  </event>
</devicelog>
"""


class _Response:
    def __init__(self, text: str, status: int = 200) -> None:
        self.text = text
        self.status_code = status
        self.headers = {"Content-Type": "text/xml"}
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _Session:
    def __init__(self, text: str) -> None:
        self.text = text
        self.urls: list[str] = []

    def get(self, url: str, timeout: float | None = None) -> _Response:
        self.urls.append(url)
        return _Response(self.text)


class _Connection:
    def __init__(self, session: _Session | None = None) -> None:
        self.address = "http://fritz.box"
        self.port = 49000
        self.timeout = 5
        self.session = session
        self.actions: list[str] = []

    def call_action(self, service: str, action: str, **kwargs: object) -> dict[str, str]:
        self.actions.append(action)
        if action == "X_AVM-DE_GetDeviceLogPath":
            return {"NewDeviceLogPath": "/devicelog.lua?sid=example"}
        if action == "GetDeviceLog":
            return {
                "NewDeviceLog": f"01.01.20 09:10:00 WLAN device deregistered. MAC address: {MAC_A}."
            }
        raise AssertionError(action)


def test_prefers_device_log_path_with_wlan_filter() -> None:
    """The XML path is fetched directly and the fallback is not used."""
    session = _Session(XML)
    connection = _Connection(session)
    rows = read_wlan_log(connection)
    assert rows[0]["group"] == "wlan"
    assert rows[0]["msg"].startswith("WLAN-Gerät angemeldet")
    assert connection.actions == ["X_AVM-DE_GetDeviceLogPath"]
    assert session.urls == [
        "http://fritz.box:49000/devicelog.lua?sid=example&filter=wlan"
    ]


def test_empty_log_path_falls_back_and_debug_omits_the_body(caplog) -> None:
    """Zero parsed rows are not a successful fetch, and the debug line has no body."""
    import logging

    mac = MAC_A
    session = _Session("<DeviceLog></DeviceLog>")
    connection = _Connection(session)

    def actions(service: str, action: str, **kwargs: object) -> dict[str, str]:
        connection.actions.append(action)
        if action == "X_AVM-DE_GetDeviceLogPath":
            return {"NewDeviceLogPath": "/devicelog.lua?sid=example"}
        if action == "GetDeviceLog":
            return {
                "NewDeviceLog": f"01.01.20 09:10:00 WLAN device registered. MAC address: {mac}."
            }
        raise RuntimeError("missing")

    connection.call_action = actions  # type: ignore[method-assign]
    caplog.set_level(logging.DEBUG)
    rows = read_wlan_log(connection)
    assert rows[0]["msg"].startswith("WLAN device registered")
    assert connection.actions[-1] == "GetDeviceLog"
    debug = "\n".join(record.message for record in caplog.records)
    assert "bytes=" in debug
    assert "root=devicelog" in debug
    assert mac not in debug
    assert "WLAN device" not in debug


def test_capitalized_event_is_not_treated_as_empty() -> None:
    """An Event element is a successful log-path read."""
    xml = f"""<DeviceLog><Event>
      <Id>1</Id><Group>wlan</Group><Date>01.01.20</Date><Time>09:00:00</Time>
      <Msg>WLAN-Gerät angemeldet. MAC-Adresse: {MAC_A}.</Msg>
    </Event></DeviceLog>"""
    session = _Session(xml)
    connection = _Connection(session)
    rows = read_wlan_log(connection)
    assert rows[0]["group"] == "wlan"
    assert connection.actions == ["X_AVM-DE_GetDeviceLogPath"]


def test_plain_log_fallback_records_the_action() -> None:
    """GetDeviceLog is called only after the XML readers fail."""
    connection = _Connection()

    def missing(service: str, action: str, **kwargs: object) -> dict[str, str]:
        connection.actions.append(action)
        if action == "GetDeviceLog":
            return {
                "NewDeviceLog": (
                    f"01.01.20 09:10:00 WLAN device deregistered. MAC address: {MAC_A}."
                )
            }
        raise RuntimeError("missing")

    connection.call_action = missing  # type: ignore[method-assign]
    rows = read_wlan_log(connection)
    assert rows[0]["msg"].startswith("WLAN device deregistered")
    assert connection.actions[-1] == "GetDeviceLog"
    assert connection.actions[0] == "X_AVM-DE_GetDeviceLogPath"


def test_auth_failure_is_not_retried_through_fallbacks() -> None:
    """A rejected login must not issue another log request."""

    class FritzAuthorizationError(Exception):
        pass

    class Rejected(_Connection):
        def call_action(self, service: str, action: str, **kwargs: object) -> dict[str, str]:
            self.actions.append(action)
            raise FritzAuthorizationError("rejected")

    connection = Rejected()
    try:
        read_wlan_log(connection)
    except FritzAuthorizationError:
        pass
    else:
        raise AssertionError("auth error was swallowed")
    assert connection.actions == ["X_AVM-DE_GetDeviceLogPath"]


def test_auth_detection_and_backoff() -> None:
    """Login failures wait, and connection failures wait longer each time."""

    class FritzSecurityError(Exception):
        pass

    assert is_auth_error(FritzSecurityError("no"))
    denied = OSError("http 401")
    denied.response = _Response("", status=401)  # type: ignore[attr-defined]
    assert is_auth_error(denied)
    assert not is_auth_error(TimeoutError("down"))

    now = datetime(2026, 12, 10, tzinfo=UTC)
    gate = AttemptGate()
    gate.note_auth_failure(now)
    assert gate.allow(now + timedelta(minutes=14)) is False
    assert gate.allow(now + timedelta(minutes=15)) is True

    gate = AttemptGate()
    assert gate.note_connection_failure(now) == now + timedelta(seconds=60)
    assert gate.note_connection_failure(now) == now + timedelta(seconds=300)
    gate.note_success()
    assert gate.allow(now) is True


def test_device_log_url_adds_the_filter_once() -> None:
    """filter=wlan is appended, and an absolute URL is left in place."""
    assert (
        device_log_url("http://fritz.box", 49000, "/devicelog.lua?sid=example")
        == "http://fritz.box:49000/devicelog.lua?sid=example&filter=wlan"
    )
    assert (
        device_log_url("http://fritz.box", 49000, "http://fritz.box:49000/devicelog.lua?filter=wlan")
        == "http://fritz.box:49000/devicelog.lua?filter=wlan"
    )
