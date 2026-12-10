"""WLAN log message parsing."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from custom_components.anwesenheit_nachtrag.parser import (
    classify_message,
    parse_box_local,
    parse_device_log_xml,
    parse_mac_list,
    parse_plain_device_log,
    parse_rows,
)

MAC_A = "02:00:00:00:00:01"
MAC_B = "02:00:00:00:00:02"
UTC = timezone.utc


def _row(time: str, msg: str, date: str = "10.12.26") -> dict[str, str]:
    return {"id": "1", "group": "wlan", "date": date, "time": time, "msg": msg}


def test_german_and_english_connect_and_disconnect() -> None:
    """Both languages classify the association phrases."""
    assert classify_message("WLAN-Gerät angemeldet. MAC-Adresse: ...") == "connect"
    assert classify_message("WLAN-Gerät wurde abgemeldet.") == "disconnect"
    assert classify_message("WLAN-Gerät hat sich abgemeldet.") == "disconnect"
    assert classify_message("WLAN device registered. MAC address: ...") == "connect"
    assert classify_message("WLAN device deregistered. MAC address: ...") == "disconnect"
    assert classify_message("WLAN device disconnected.") == "disconnect"
    assert classify_message("WLAN station registered.") == "connect"
    assert classify_message("WLAN station deregistered.") == "disconnect"


def test_band_steering_is_ignored() -> None:
    """A band change is not a connect or a disconnect."""
    assert classify_message("WLAN-Gerät umgemeldet von 2,4 GHz auf 5 GHz.") is None
    assert (
        classify_message("WLAN device reregistered from 2.4 GHz to 5 GHz.") is None
    )
    events = parse_rows(
        [
            _row(
                "09:00:00",
                f"WLAN-Gerät umgemeldet. MAC-Adresse: {MAC_A}.",
            )
        ],
        UTC,
    )
    assert events == []


def test_collapsed_suffix_adds_the_earlier_event() -> None:
    """The collapsed suffix is the same event since the given local time."""
    events = parse_rows(
        [
            _row(
                "08:05:00",
                f"WLAN-Gerät angemeldet. MAC-Adresse: {MAC_A}. [3 Meldungen seit 10.12.26 07:55:00]",
            ),
            _row(
                "09:00:00",
                f"WLAN device deregistered. MAC address: {MAC_B}. [2 messages since 10.12.26 08:40:00]",
            ),
        ],
        UTC,
    )
    assert [(event.mac, event.kind, event.at.hour, event.at.minute) for event in events] == [
        (MAC_A, "connect", 7, 55),
        (MAC_A, "connect", 8, 5),
        (MAC_B, "disconnect", 8, 40),
        (MAC_B, "disconnect", 9, 0),
    ]


def test_singular_collapsed_suffix_and_xml_children() -> None:
    """XML child elements and a singular collapsed suffix still parse."""
    payload = f"""<?xml version="1.0" encoding="utf-8"?>
    <devicelog>
      <event>
        <id>7</id>
        <group>wlan</group>
        <date>10.12.26</date>
        <time>11:00:00</time>
        <msg>WLAN-Gerät hat sich abgemeldet. MAC-Adresse: {MAC_A}. [1 Meldung seit 10.12.26 10:30:00]</msg>
      </event>
    </devicelog>
    """
    rows = parse_device_log_xml(payload)
    assert rows[0]["group"] == "wlan"
    events = parse_rows(rows, UTC)
    assert [event.at.minute for event in events] == [30, 0]
    assert {event.kind for event in events} == {"disconnect"}


def test_attribute_xml_and_plain_text() -> None:
    """Attribute-style events and the plain GetDeviceLog fallback parse."""
    xml = (
        f'<devicelog><event id="1" group="wlan" date="10.12.26" time="06:00:00" '
        f'msg="WLAN device registered. MAC address: {MAC_A}." /></devicelog>'
    )
    assert parse_device_log_xml(xml)[0]["msg"].startswith("WLAN device registered")
    plain = parse_plain_device_log(
        f"10.12.26 06:05:00 WLAN device deregistered. MAC address: {MAC_A}.\nnoise\n"
    )
    events = parse_rows(plain, UTC)
    assert events[0].kind == "disconnect"
    assert events[0].mac == MAC_A


def test_box_time_uses_the_home_assistant_zone() -> None:
    """The box clock is attached to the HA zone, not converted from UTC."""
    zone = ZoneInfo("Etc/GMT-1")
    stamp = parse_box_local("10.12.26", "08:00:00", zone)
    assert stamp == datetime(2026, 12, 10, 8, 0, tzinfo=zone)
    assert stamp.utcoffset() == timedelta(hours=1)


def test_mac_list_normalizes_and_rejects() -> None:
    """Extra MAC input accepts colons, hyphens, and bare hex."""
    macs, invalid = parse_mac_list(f"{MAC_A}, 02-00-00-00-00-02 020000000001")
    assert invalid is False
    assert macs == [MAC_A, MAC_B]
    _macs, invalid = parse_mac_list("not-a-mac")
    assert invalid is True
