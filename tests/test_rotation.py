"""Private MAC rotation: the heuristic, then a confirmed yes or no."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from homeassistant.const import STATE_HOME, STATE_NOT_HOME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_registry import RegistryEntryDisabler
from pytest_homeassistant.common import MockConfigEntry

from custom_components.anwesenheit_nachtrag.const import (
    DOMAIN,
    EVENT_MOBILE_APP_NOTIFICATION_ACTION,
    EVENT_ROTATION,
)
from custom_components.anwesenheit_nachtrag.rotation import (
    NewDevice,
    find_rotation_candidate,
    is_pc_mac_hostname,
    is_private_mac,
    is_rotation_hostname,
    is_uuid_hostname,
)

MAC_OLD = "02:00:00:00:00:01"
MAC_NEW = "02:00:00:00:00:02"
UUID_NAME = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
PC_MAC_NAME = "PC-02-00-00-00-00-02"
UTC = timezone.utc
DAY = datetime(2020, 1, 1, tzinfo=UTC)


def _at(hour: int, minute: int = 0) -> datetime:
    return DAY.replace(hour=hour, minute=minute)


def _candidate(**overrides: object) -> str | None:
    values = {
        "person_macs": {MAC_OLD},
        "mapped_macs": {MAC_OLD},
        "ignored_macs": set(),
        "absent_since": _at(8),
        "devices": [NewDevice(MAC_NEW, UUID_NAME, _at(8, 10))],
        "now": _at(8, 20),
        "appear_window": timedelta(minutes=30),
        "unseen_for": timedelta(hours=6),
    }
    values.update(overrides)
    return find_rotation_candidate(**values)  # type: ignore[arg-type]


def test_private_mac_and_uuid_name() -> None:
    """The local-unicast nibble and an empty or UUID name qualify."""
    assert is_private_mac(MAC_OLD)
    assert not is_private_mac("00" + ":00:00:00:00:01")
    assert is_uuid_hostname("")
    assert is_uuid_hostname(UUID_NAME)
    assert not is_uuid_hostname("phone")
    assert is_pc_mac_hostname(PC_MAC_NAME)
    assert is_pc_mac_hostname("pc-02:00:00:00:00:02")
    assert is_rotation_hostname(PC_MAC_NAME)
    assert not is_pc_mac_hostname("PC-Office")
    assert not is_rotation_hostname("PC-Office")
    assert not is_rotation_hostname("phone")


def test_candidate_within_the_window() -> None:
    """A new private address just after the person leaves is a candidate."""
    assert _candidate() == MAC_NEW


def test_pc_mac_name_is_a_candidate() -> None:
    """A FRITZ!Box PC-MAC name is offered like an empty or UUID name."""
    assert _candidate(devices=[NewDevice(MAC_NEW, PC_MAC_NAME, _at(8, 10))]) == MAC_NEW


def test_ordinary_name_or_mapped_or_ignored_is_not_a_candidate() -> None:
    """Only an unmapped private device with a generic name is offered."""
    assert _candidate(devices=[NewDevice(MAC_NEW, "phone", _at(8, 10))]) is None
    assert _candidate(devices=[NewDevice(MAC_NEW, "PC-Office", _at(8, 10))]) is None
    assert _candidate(mapped_macs={MAC_OLD, MAC_NEW}) is None
    assert _candidate(ignored_macs={MAC_NEW}) is None
    assert _candidate(devices=[NewDevice("00" + ":00:00:00:00:02", UUID_NAME, _at(8, 10))]) is None


def test_late_device_needs_a_long_absence() -> None:
    """Outside the short window, the person must have been unseen for hours."""
    late = [NewDevice(MAC_NEW, UUID_NAME, _at(10))]
    assert _candidate(devices=late, now=_at(10, 30)) is None
    assert _candidate(absent_since=_at(1), devices=late, now=_at(10)) == MAC_NEW
    late_pc = [NewDevice(MAC_NEW, PC_MAC_NAME, _at(10))]
    assert _candidate(devices=late_pc, now=_at(10, 30)) is None
    assert _candidate(absent_since=_at(1), devices=late_pc, now=_at(10)) == MAC_NEW


def _entry(*, trackers: list[str] | None = None) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={"host": "fritz.box", "username": "boxuser", "password": "box-secret"},
        options={
            "merge_minutes": 3,
            "notify_target": "notify.mobile_app_phone",
            "persons": [
                {
                    "person": "person.alice",
                    "device_trackers": trackers or ["device_tracker.phone"],
                    "extra_macs": [],
                }
            ],
        },
    )


def _devices(
    hass: HomeAssistant,
    entry_id: str,
    *,
    new_name: str = UUID_NAME,
    stale: bool = False,
) -> None:
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    old = dev_reg.async_get_or_create(
        config_entry_id=entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_OLD)},
        identifiers={("fritz", "phone")},
        name="phone",
    )
    ent_reg.async_get_or_create(
        "device_tracker",
        "fritz",
        "phone",
        suggested_object_id="phone",
        device_id=old.id,
    )
    if stale:
        previous = dev_reg.async_get_or_create(
            config_entry_id=entry_id,
            identifiers={("fritz", "stale")},
            name="stale",
        )
        ent_reg.async_get_or_create(
            "device_tracker",
            "fritz",
            "stale",
            suggested_object_id="stale",
            device_id=previous.id,
        )
    new = dev_reg.async_get_or_create(
        config_entry_id=entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_NEW)},
        identifiers={("fritz", "rotated")},
        name=new_name,
    )
    ent_reg.async_get_or_create(
        "device_tracker",
        "fritz",
        "rotated",
        suggested_object_id="rotated",
        device_id=new.id,
        disabled_by=RegistryEntryDisabler.USER,
    )


async def test_yes_adopts_the_new_mac_and_keeps_the_old(
    hass: HomeAssistant,
) -> None:
    """Yes stores the new tracker, keeps the old MAC, and does not ask twice."""
    calls: list[object] = []

    async def _notify(call: object) -> None:
        calls.append(call)

    hass.services.async_register("notify", "mobile_app_phone", _notify)
    entry = _entry()
    entry.add_to_hass(hass)
    _devices(hass, entry.entry_id)
    hass.states.async_set("device_tracker.phone", STATE_NOT_HOME)
    events: list[dict] = []
    hass.bus.async_listen(EVENT_ROTATION, lambda event: events.append(dict(event.data)))
    with patch(
        "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
        return_value=([], 864000),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        await coordinator.rotation.async_scan()
        await coordinator.rotation.async_scan()
        assert len(calls) == 1
        yes_action = calls[0].data["data"]["actions"][0]["action"]  # type: ignore[attr-defined]
        assert calls[0].data["data"]["actions"][0]["title"].startswith("Ja, ist ")  # type: ignore[attr-defined]
        assert events and "mac" not in events[0]
        hass.bus.async_fire(EVENT_MOBILE_APP_NOTIFICATION_ACTION, {"action": yes_action})
        await hass.async_block_till_done()
    person = next(item for item in entry.options["persons"] if item["person"] == "person.alice")
    assert MAC_OLD in person["extra_macs"]
    assert "device_tracker.rotated" in person["device_trackers"]
    assert "device_tracker.phone" in person["device_trackers"]
    assert er.async_get(hass).async_get("device_tracker.rotated").disabled_by is None


async def test_no_ignores_the_mac(hass: HomeAssistant) -> None:
    """No remembers the address and does not change the mapping."""
    calls: list[object] = []

    async def _notify(call: object) -> None:
        calls.append(call)

    hass.services.async_register("notify", "mobile_app_phone", _notify)
    entry = _entry()
    entry.add_to_hass(hass)
    _devices(hass, entry.entry_id)
    hass.states.async_set("device_tracker.phone", STATE_NOT_HOME)
    with patch(
        "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
        return_value=([], 864000),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await entry.runtime_data.rotation.async_scan()
        no_action = calls[0].data["data"]["actions"][1]["action"]  # type: ignore[attr-defined]
        hass.bus.async_fire(EVENT_MOBILE_APP_NOTIFICATION_ACTION, {"action": no_action})
        await hass.async_block_till_done()
    assert MAC_NEW in entry.runtime_data._stored["ignored_macs"]
    person = next(item for item in entry.options["persons"] if item["person"] == "person.alice")
    assert person["extra_macs"] == []
    assert person["device_trackers"] == ["device_tracker.phone"]


async def test_unavailable_old_tracker_still_asks_for_pc_mac_name(
    hass: HomeAssistant,
) -> None:
    """An unavailable older tracker does not hide a new PC-MAC device."""
    calls: list[object] = []

    async def _notify(call: object) -> None:
        calls.append(call)

    hass.services.async_register("notify", "mobile_app_phone", _notify)
    entry = _entry(trackers=["device_tracker.phone", "device_tracker.stale"])
    entry.add_to_hass(hass)
    _devices(hass, entry.entry_id, new_name=PC_MAC_NAME, stale=True)
    hass.states.async_set("device_tracker.phone", STATE_NOT_HOME)
    hass.states.async_set("device_tracker.stale", STATE_UNAVAILABLE)
    with patch(
        "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
        return_value=([], 864000),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await entry.runtime_data.rotation.async_scan()
    assert len(calls) == 1
    person = next(item for item in entry.options["persons"] if item["person"] == "person.alice")
    assert person["extra_macs"] == []
    assert "device_tracker.rotated" not in person["device_trackers"]


async def test_home_tracker_blocks_even_if_another_is_unavailable(
    hass: HomeAssistant,
) -> None:
    """A tracker that is still home means the person is not absent."""
    calls: list[object] = []

    async def _notify(call: object) -> None:
        calls.append(call)

    hass.services.async_register("notify", "mobile_app_phone", _notify)
    entry = _entry(trackers=["device_tracker.phone", "device_tracker.stale"])
    entry.add_to_hass(hass)
    _devices(hass, entry.entry_id, new_name=PC_MAC_NAME, stale=True)
    hass.states.async_set("device_tracker.phone", STATE_HOME)
    hass.states.async_set("device_tracker.stale", STATE_UNAVAILABLE)
    with patch(
        "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
        return_value=([], 864000),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await entry.runtime_data.rotation.async_scan()
    assert calls == []
