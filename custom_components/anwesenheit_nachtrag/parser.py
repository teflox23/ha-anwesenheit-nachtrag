"""Parse FRITZ!Box WLAN log rows into per-MAC connect and disconnect events."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
from typing import Literal
from xml.etree import ElementTree

Kind = Literal["connect", "disconnect"]

_MAC = re.compile(r"\b([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})\b")
_MAC_EXACT = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")
_COLLAPSED = re.compile(
    r"\[\s*\d+\s+(?:meldungen|meldung|messages|message)\s+(?:seit|since)\s+"
    r"(\d{1,2}\.\d{1,2}\.\d{2,4})\s+(\d{1,2}:\d{2}(?::\d{2})?)\s*\]",
    re.IGNORECASE,
)
_PLAIN_LINE = re.compile(
    r"^(?P<date>\d{2}\.\d{2}\.\d{2,4})\s+(?P<time>\d{2}:\d{2}:\d{2})\s+(?P<msg>.*)$"
)
_TIME_FORMATS = (
    "%d.%m.%y %H:%M:%S",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%y %H:%M",
    "%d.%m.%Y %H:%M",
)

# Band steering ("umgemeldet") is not presence. Check it before the
# register/deregister words, because "reregistered" contains "registered".
_STEER = ("umgemeldet", "reregistered", "re-registered", "switched from", "switched to")
_DISCONNECT = ("abgemeldet", "disconnected", "deregistered", "logged off")
_CONNECT = ("angemeldet", "connected", "registered", "logged on")


@dataclass(frozen=True)
class MacEvent:
    """One WLAN association change for a single MAC address."""

    mac: str
    kind: Kind
    at: datetime
    seq: int = 0


def normalize_mac(value: str) -> str | None:
    """Return a lowercase colon-separated MAC, or None when it is not one."""
    text = value.strip().lower().replace("-", ":")
    if re.fullmatch(r"[0-9a-f]{12}", text):
        text = ":".join(text[i : i + 2] for i in range(0, 12, 2))
    if _MAC_EXACT.fullmatch(text):
        return text
    return None


def parse_mac_list(raw: str) -> tuple[list[str], bool]:
    """Split a user-entered MAC list.

    Returns the normalized addresses and whether any token was not a MAC.
    """
    if not raw or not raw.strip():
        return [], False
    macs: list[str] = []
    invalid = False
    for part in re.split(r"[\s,;]+", raw.strip()):
        if not part:
            continue
        mac = normalize_mac(part)
        if mac is None:
            invalid = True
            continue
        if mac not in macs:
            macs.append(mac)
    return macs, invalid


def parse_box_local(date_text: str, time_text: str, tz: datetime.tzinfo) -> datetime | None:
    """Interpret a FRITZ!Box local date and time in the Home Assistant zone."""
    stamp = f"{date_text.strip()} {time_text.strip()}"
    for fmt in _TIME_FORMATS:
        try:
            naive = datetime.strptime(stamp, fmt)
        except ValueError:
            continue
        return naive.replace(tzinfo=tz)
    return None


def classify_message(message: str) -> Kind | None:
    """Classify a WLAN log message. Band steering returns None."""
    text = message.casefold()
    if any(marker in text for marker in _STEER):
        return None
    if any(marker in text for marker in _DISCONNECT):
        return "disconnect"
    if any(marker in text for marker in _CONNECT):
        return "connect"
    return None


def _local_tag(tag: str) -> str:
    """Return the local tag name, without a namespace and in lower case.

    fritzconnection matches the child name ``Event`` exactly. Some boxes
    emit ``event``. Both are the same element.
    """
    return tag.rsplit("}", 1)[-1].casefold()


def _mapped(element: ElementTree.Element) -> dict[str, str]:
    fields = {
        _local_tag(key): value
        for key, value in element.attrib.items()
        if value
    }
    for child in list(element):
        name = _local_tag(child.tag)
        text = "".join(child.itertext()).strip()
        if text and name not in fields:
            fields[name] = text
    return fields


def parse_device_log_xml(payload: str) -> list[dict[str, str]]:
    """Parse the devicelog.lua XML (child elements or attributes)."""
    root = ElementTree.fromstring(payload)
    rows: list[dict[str, str]] = []
    for event in root.iter():
        if _local_tag(event.tag) != "event":
            continue
        fields = _mapped(event)
        row = {
            "id": fields.get("id", ""),
            "group": fields.get("group", ""),
            "date": fields.get("date", ""),
            "time": fields.get("time", ""),
            "msg": fields.get("msg", ""),
        }
        if row["date"] or row["msg"]:
            rows.append(row)
    return rows


def describe_device_log_xml(payload: str) -> tuple[str, list[str]]:
    """Return the root tag and the first child tag names, never the text."""
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError:
        return "", []
    children = [_local_tag(child.tag) for child in list(root)[:8]]
    return _local_tag(root.tag), children


def row_timestamps(rows: list[dict[str, str]], tz: datetime.tzinfo) -> list[datetime]:
    """Timestamps of every parsed row, used to see whether the log spans a gap."""
    stamps: list[datetime] = []
    for row in rows:
        stamp = parse_box_local(row.get("date") or "", row.get("time") or "", tz)
        if stamp is not None:
            stamps.append(stamp)
    return stamps


def parse_plain_device_log(payload: str) -> list[dict[str, str]]:
    """Parse the plain-text DeviceInfo GetDeviceLog body."""
    rows: list[dict[str, str]] = []
    for line in payload.splitlines():
        match = _PLAIN_LINE.match(line.strip())
        if match is None:
            continue
        rows.append(
            {
                "id": "",
                "group": "",
                "date": match.group("date"),
                "time": match.group("time"),
                "msg": match.group("msg").strip(),
            }
        )
    return rows


def _macs_in(message: str) -> list[str]:
    found: list[str] = []
    for match in _MAC.finditer(message):
        mac = normalize_mac(match.group(1))
        if mac and mac not in found:
            found.append(mac)
    return found


def _row_stamp(row: dict[str, str], tz: datetime.tzinfo) -> datetime | None:
    return parse_box_local(row.get("date") or "", row.get("time") or "", tz)


def rows_oldest_first(
    rows: list[dict[str, str]], tz: datetime.tzinfo
) -> list[dict[str, str]]:
    """Return log rows in chronological order.

    FRITZ!Box logs list the newest row first, including a same-second
    disconnect and connect. Reversing keeps that pair in the order it
    happened. Oldest-first sources stay unchanged. When every timestamp is
    equal, the FRITZ!Box newest-first order is assumed.
    """
    stamps = [stamp for row in rows if (stamp := _row_stamp(row, tz)) is not None]
    newest_first = True
    if len(stamps) >= 2:
        if stamps[0] != stamps[-1]:
            newest_first = stamps[0] > stamps[-1]
        else:
            for previous, current in zip(stamps, stamps[1:], strict=False):
                if current < previous:
                    newest_first = True
                    break
                if current > previous:
                    newest_first = False
                    break
    if newest_first:
        return list(reversed(rows))
    return list(rows)


def parse_rows(rows: list[dict[str, str]], tz: datetime.tzinfo) -> list[MacEvent]:
    """Turn log rows into events in chronological order.

    A collapsed suffix such as ``[3 Meldungen seit 10.12.26 07:55:00]`` is the
    same kind of event repeated since that time, so an extra event is recorded
    at the suffix timestamp. ``seq`` records that chronological order so a
    later sort by timestamp alone cannot swap a same-second pair.
    """
    events: list[MacEvent] = []
    seq = 0
    for row in rows_oldest_first(rows, tz):
        message = row.get("msg") or ""
        at = _row_stamp(row, tz)
        if at is None:
            continue
        suffix = _COLLAPSED.search(message)
        cleaned = _COLLAPSED.sub("", message)
        kind = classify_message(cleaned)
        if kind is None:
            continue
        since = None
        if suffix is not None:
            since = parse_box_local(suffix.group(1), suffix.group(2), tz)
        for mac in _macs_in(cleaned):
            if since is not None and since < at:
                events.append(MacEvent(mac, kind, since, seq))
                seq += 1
            events.append(MacEvent(mac, kind, at, seq))
            seq += 1
    return events
