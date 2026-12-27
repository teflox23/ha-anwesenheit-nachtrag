"""Suggest a rotated private MAC and apply it only after a yes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import re
from typing import Any

from homeassistant.const import STATE_NOT_HOME, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import (
    CONF_DEVICE_TRACKERS,
    CONF_EXTRA_MACS,
    CONF_NOTIFY_TARGET,
    CONF_PERSON,
    CONF_PERSONS,
    CONF_ROTATION_UNSEEN,
    CONF_ROTATION_WINDOW,
    DEFAULT_ROTATION_UNSEEN,
    DEFAULT_ROTATION_WINDOW,
    EVENT_MOBILE_APP_NOTIFICATION_ACTION,
    EVENT_ROTATION,
)
from .devices import person_mac_map
from .parser import normalize_mac

_LOGGER = logging.getLogger(__name__)

_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_HEX32 = re.compile(r"^[0-9a-fA-F]{32}$")
# FRITZ!Box names an unnamed client after its MAC, for example PC-02-00-00-00-00-02.
_PC_MAC = re.compile(
    r"^PC-(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$|^PC-[0-9A-Fa-f]{12}$",
    re.IGNORECASE,
)
_PRIVATE_NIBBLE = frozenset("26ae")
_ABSENT_SKIP = frozenset({STATE_UNAVAILABLE, STATE_UNKNOWN})


@dataclass(frozen=True)
class NewDevice:
    """A FRITZ!Box tracker that might be a rotated address."""

    mac: str
    hostname: str
    first_seen: datetime


def is_private_mac(mac: str) -> bool:
    """Return whether the second hex digit is a local unicast address."""
    text = normalize_mac(mac)
    if text is None:
        return False
    return text[1] in _PRIVATE_NIBBLE


def is_uuid_hostname(hostname: str) -> bool:
    """Return whether the name is empty or looks like a UUID."""
    text = (hostname or "").strip()
    if not text:
        return True
    return _UUID.fullmatch(text) is not None or _HEX32.fullmatch(text) is not None


def is_pc_mac_hostname(hostname: str) -> bool:
    """Return whether the FRITZ!Box name is PC- followed by a MAC."""
    return _PC_MAC.fullmatch((hostname or "").strip()) is not None


def is_rotation_hostname(hostname: str) -> bool:
    """Return whether the name is generic enough for a rotated phone."""
    return is_uuid_hostname(hostname) or is_pc_mac_hostname(hostname)


def find_rotation_candidate(
    *,
    person_macs: set[str],
    mapped_macs: set[str],
    ignored_macs: set[str],
    absent_since: datetime | None,
    devices: list[NewDevice],
    now: datetime,
    appear_window: timedelta,
    unseen_for: timedelta,
) -> str | None:
    """Return one new MAC for an absent person, or None.

    The new address must be locally administered, have a UUID-like, empty, or
    PC-MAC name, and not already be mapped or ignored. It qualifies when it
    shows up within ``appear_window`` of the person going away, or the person
    has been unseen for longer than ``unseen_for`` and the device appeared
    after that.
    """
    if absent_since is None or not person_macs:
        return None
    best: tuple[datetime, str] | None = None
    long_gone = now - absent_since > unseen_for
    for device in devices:
        if device.mac in person_macs or device.mac in mapped_macs or device.mac in ignored_macs:
            continue
        if not is_private_mac(device.mac) or not is_rotation_hostname(device.hostname):
            continue
        gap = abs(device.first_seen - absent_since)
        close = gap <= appear_window
        during_absence = long_gone and device.first_seen >= absent_since
        if not close and not during_absence:
            continue
        if best is None or device.first_seen > best[0]:
            best = (device.first_seen, device.mac)
    return None if best is None else best[1]


class RotationWatch:
    """Ask once per person before adopting a new MAC."""

    def __init__(self, coordinator: Any) -> None:
        """Attach to a coordinator. The listener starts later."""
        self.coordinator = coordinator
        self._unsub: Any = None

    @callback
    def async_start(self) -> None:
        """Listen for the phone's yes or no."""
        if self._unsub is None:
            self._unsub = self.coordinator.hass.bus.async_listen(
                EVENT_MOBILE_APP_NOTIFICATION_ACTION, self._on_action
            )

    @callback
    def async_stop(self) -> None:
        """Drop the action listener."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _options(self) -> dict[str, Any]:
        return dict(self.coordinator.entry.options)

    def _minutes(self, key: str, default: int) -> int:
        try:
            return max(int(self._options().get(key, default)), 0)
        except (TypeError, ValueError):
            return default

    async def async_scan(self) -> None:
        """Look for one candidate per person and ask if none is open."""
        hass: HomeAssistant = self.coordinator.hass
        stored = self.coordinator._stored
        ignored = {normalize_mac(mac) for mac in stored.get("ignored_macs", [])}
        ignored.discard(None)
        open_questions: dict[str, Any] = stored.setdefault("open_questions", {})
        persons = self._options().get(CONF_PERSONS, [])
        mapped = person_mac_map(hass, self._options())
        all_mapped = set().union(*mapped.values()) if mapped else set()
        devices = _fritz_devices(hass)
        window = timedelta(minutes=self._minutes(CONF_ROTATION_WINDOW, DEFAULT_ROTATION_WINDOW))
        unseen = timedelta(hours=self._minutes(CONF_ROTATION_UNSEEN, DEFAULT_ROTATION_UNSEEN))
        from homeassistant.util import dt as dt_util

        now = dt_util.utcnow()
        for item in persons:
            person = item.get(CONF_PERSON)
            if not person or person in open_questions:
                continue
            person_macs = mapped.get(person, set())
            absent_since = _absent_since(hass, list(item.get(CONF_DEVICE_TRACKERS, [])))
            mac = find_rotation_candidate(
                person_macs=set(person_macs),
                mapped_macs=all_mapped,
                ignored_macs={mac for mac in ignored if mac},
                absent_since=absent_since,
                devices=devices,
                now=now,
                appear_window=window,
                unseen_for=unseen,
            )
            if mac is None:
                continue
            entity_id = _entity_for_mac(hass, mac)
            await self._ask(person, mac, entity_id)

    async def _ask(self, person: str, mac: str, entity_id: str | None) -> None:
        hass: HomeAssistant = self.coordinator.hass
        stored = self.coordinator._stored
        seq = int(stored.get("question_seq", 0)) + 1
        stored["question_seq"] = seq
        yes_action = f"anwesenheit_nachtrag_{seq}_yes"
        no_action = f"anwesenheit_nachtrag_{seq}_no"
        stored.setdefault("open_questions", {})[person] = {
            "mac": mac,
            "entity_id": entity_id,
            "yes_action": yes_action,
            "no_action": no_action,
        }
        await self._save()
        name = _person_name(hass, person)
        message = f"{name}: neues WLAN-Gerät. Zuordnen?"
        hass.bus.async_fire(
            EVENT_ROTATION,
            {"person": person, "yes_action": yes_action, "no_action": no_action},
        )
        target = (self._options().get(CONF_NOTIFY_TARGET) or "").strip()
        if not target:
            _persistent(hass, person, message)
            return
        domain, _, service = target.partition(".")
        try:
            await hass.services.async_call(
                domain or "notify",
                service or target,
                {
                    "title": "WLAN-Gerät",
                    "message": message,
                    "data": {
                        "actions": [
                            {"action": yes_action, "title": f"Ja, ist {name}"},
                            {"action": no_action, "title": "Nein"},
                        ]
                    },
                },
                blocking=False,
            )
        except Exception as err:  # noqa: BLE001 - fall back to a visible notice
            _LOGGER.debug("notify failed (%s)", type(err).__name__)
            _persistent(hass, person, message)

    async def _on_action(self, event: Event) -> None:
        action = event.data.get("action")
        if not isinstance(action, str):
            return
        questions: dict[str, Any] = self.coordinator._stored.get("open_questions", {})
        for person, question in list(questions.items()):
            if action == question.get("yes_action"):
                await self._accept(person, question)
                return
            if action == question.get("no_action"):
                await self._reject(person, question)
                return

    async def _accept(self, person: str, question: dict[str, Any]) -> None:
        hass: HomeAssistant = self.coordinator.hass
        new_mac = normalize_mac(question.get("mac") or "")
        entity_id = question.get("entity_id")
        if new_mac:
            _adopt_mac(hass, self.coordinator.entry, person, new_mac, entity_id)
            if entity_id:
                _enable_tracker(hass, entity_id)
                await _link_person_tracker(hass, person, entity_id)
        self._close(person)
        await self._save()
        _dismiss(hass, person)
        await self.coordinator.async_refresh()

    async def _reject(self, person: str, question: dict[str, Any]) -> None:
        mac = normalize_mac(question.get("mac") or "")
        if mac:
            ignored = self.coordinator._stored.setdefault("ignored_macs", [])
            if mac not in ignored:
                ignored.append(mac)
        self._close(person)
        await self._save()
        _dismiss(self.coordinator.hass, person)

    def _close(self, person: str) -> None:
        self.coordinator._stored.get("open_questions", {}).pop(person, None)

    async def _save(self) -> None:
        async with self.coordinator._lock:
            await self.coordinator._store.async_save(self.coordinator._stored)


def _fritz_devices(hass: HomeAssistant) -> list[NewDevice]:
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    devices: list[NewDevice] = []
    for entry in ent_reg.entities.values():
        if entry.domain != "device_tracker" or entry.platform != "fritz":
            continue
        if entry.device_id is None:
            continue
        device = dev_reg.async_get(entry.device_id)
        if device is None:
            continue
        mac = next(
            (
                normalize_mac(value)
                for kind, value in device.connections
                if kind == dr.CONNECTION_NETWORK_MAC and normalize_mac(value)
            ),
            None,
        )
        if mac is None:
            continue
        devices.append(NewDevice(mac, device.name or "", device.created_at))
    return devices


def _entity_for_mac(hass: HomeAssistant, mac: str) -> str | None:
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    for entry in ent_reg.entities.values():
        if entry.domain != "device_tracker" or entry.platform != "fritz" or entry.device_id is None:
            continue
        device = dev_reg.async_get(entry.device_id)
        if device is None:
            continue
        for kind, value in device.connections:
            if kind == dr.CONNECTION_NETWORK_MAC and normalize_mac(value) == mac:
                return entry.entity_id
    return None


def _absent_since(hass: HomeAssistant, trackers: list[str]) -> datetime | None:
    """Return when the person left, ignoring trackers that report no presence.

    An older assigned tracker that is unavailable or unknown does not keep
    the person from counting as absent. A tracker that is still home does.
    """
    if not trackers:
        return None
    left: list[datetime] = []
    for entity_id in trackers:
        state = hass.states.get(entity_id)
        if state is None or state.state in _ABSENT_SKIP:
            continue
        if state.state != STATE_NOT_HOME:
            return None
        left.append(state.last_changed)
    if not left:
        return None
    return max(left)


def _person_name(hass: HomeAssistant, person: str) -> str:
    state = hass.states.get(person)
    if state is not None and state.name:
        return state.name
    return person


def _adopt_mac(
    hass: HomeAssistant, entry: Any, person: str, new_mac: str, entity_id: str | None
) -> None:
    from .devices import person_mac_map

    persons = [dict(item) for item in entry.options.get(CONF_PERSONS, [])]
    mapped = person_mac_map(hass, {CONF_PERSONS: persons})
    for item in persons:
        if item.get(CONF_PERSON) != person:
            continue
        extra = [normalize_mac(mac) or mac for mac in item.get(CONF_EXTRA_MACS, [])]
        for mac in mapped.get(person, set()):
            if mac != new_mac and mac not in extra:
                extra.append(mac)
        trackers = list(item.get(CONF_DEVICE_TRACKERS, []))
        if entity_id and entity_id not in trackers:
            trackers.append(entity_id)
        item[CONF_EXTRA_MACS] = extra
        item[CONF_DEVICE_TRACKERS] = trackers
        break
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_PERSONS: persons}
    )


def _enable_tracker(hass: HomeAssistant, entity_id: str) -> None:
    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if entry is not None and entry.disabled_by is not None:
        registry.async_update_entity(entity_id, disabled_by=None)


async def _link_person_tracker(hass: HomeAssistant, person: str, tracker: str) -> None:
    if "person" not in hass.config.components:
        return
    from homeassistant.components.person.const import CONF_DEVICE_TRACKERS, CONF_ID, DATA_PERSON

    data = hass.data.get(DATA_PERSON)
    if data is None:
        return
    registry = er.async_get(hass).async_get(person)
    if registry is None or not registry.unique_id:
        return
    collection = data.storage_collection
    current = next(
        (item for item in collection.async_items() if item.get(CONF_ID) == registry.unique_id),
        None,
    )
    if current is None:
        return
    trackers = list(current.get(CONF_DEVICE_TRACKERS) or [])
    if tracker in trackers:
        return
    await collection.async_update_item(
        current[CONF_ID], {CONF_DEVICE_TRACKERS: [*trackers, tracker]}
    )


def _persistent(hass: HomeAssistant, person: str, message: str) -> None:
    from homeassistant.components.persistent_notification import async_create

    async_create(
        hass,
        message,
        "WLAN-Gerät",
        f"anwesenheit_nachtrag_rotation_{person}",
    )


def _dismiss(hass: HomeAssistant, person: str) -> None:
    from homeassistant.components.persistent_notification import async_dismiss

    async_dismiss(hass, f"anwesenheit_nachtrag_rotation_{person}")
