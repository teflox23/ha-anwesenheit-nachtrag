"""Websocket intervals, the diagnostic sensor, and redacted diagnostics."""

from datetime import datetime, timezone
import json
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.anwesenheit_nachtrag.const import DOMAIN, RETENTION
from custom_components.anwesenheit_nachtrag.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.anwesenheit_nachtrag.fritz_client import FritzLoginRejected

MAC_A = "02:00:00:00:00:01"
ENTRY_FILLED = "01filled000000000000000001"
ENTRY_UNKNOWN = "01unknown0000000000000001"
FIXED = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
CONNECT = [
    {
        "id": "1",
        "group": "wlan",
        "date": "10.12.26",
        "time": "09:00:00",
        "msg": f"WLAN-Gerät angemeldet. MAC-Adresse: {MAC_A}.",
    }
]


def _entry(entry_id: str, unique_id: str) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        unique_id=unique_id,
        data={"host": "fritz.box", "username": "boxuser", "password": "box-secret"},
        options={
            "merge_minutes": 3,
            "persons": [
                {
                    "person": "person.alice",
                    "device_trackers": ["device_tracker.phone"],
                    "extra_macs": [],
                }
            ],
        },
    )


def _remember_outage(hass_storage: dict, entry_id: str) -> None:
    hass_storage[f"{DOMAIN}.{entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry_id}",
        "data": {
            "last_alive": "2026-12-10T08:00:00+00:00",
            "intervals": {},
            "gaps": [],
        },
    }


def _register_phone(hass: HomeAssistant, entry_id: str) -> None:
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, MAC_A)},
        identifiers={("fritz", "phone")},
    )
    er.async_get(hass).async_get_or_create(
        "device_tracker",
        "fritz",
        f"phone-{entry_id}",
        suggested_object_id="phone",
        device_id=device.id,
    )


async def test_websocket_fills_gap_from_registry_mac(
    hass: HomeAssistant, hass_storage: dict, hass_ws_client
) -> None:
    """A covered outage is returned by the websocket and the sensor."""
    _remember_outage(hass_storage, ENTRY_FILLED)
    entry = _entry(ENTRY_FILLED, "fritz.box")
    entry.add_to_hass(hass)
    _register_phone(hass, ENTRY_FILLED)
    await hass.config.async_set_time_zone("UTC")
    with patch(
        "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
        return_value=(CONNECT, 10 * 24 * 3600),
    ) as fetch:
        with patch(
            "custom_components.anwesenheit_nachtrag.coordinator.dt_util.utcnow",
            return_value=FIXED,
        ):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
        client = await hass_ws_client(hass)
        await client.send_json_auto_id({"type": "anwesenheit_nachtrag/intervals"})
        message = await client.receive_json()
        assert fetch.call_count == 1
        assert message["success"] is True
    assert message["result"] == {
        "persons": {
            "person.alice": [
                {
                    "start": "2026-12-10T09:00:00+00:00",
                    "end": "2026-12-10T10:00:00+00:00",
                }
            ]
        },
        "gaps": [
            {
                "start": "2026-12-10T08:00:00+00:00",
                "end": "2026-12-10T10:00:00+00:00",
                "status": "filled",
            }
        ],
    }
    await client.send_json_auto_id(
        {
            "type": "anwesenheit_nachtrag/intervals",
            "start": "2026-12-10T09:30:00+00:00",
            "end": "2026-12-10T10:00:00+00:00",
        }
    )
    clipped = await client.receive_json()
    assert clipped["result"]["persons"]["person.alice"] == [
        {
            "start": "2026-12-10T09:30:00+00:00",
            "end": "2026-12-10T10:00:00+00:00",
        }
    ]
    await client.send_json_auto_id(
        {"type": "anwesenheit_nachtrag/intervals", "start": "not-a-time"}
    )
    invalid = await client.receive_json()
    assert invalid["success"] is False

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{ENTRY_FILLED}-last-fetch"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["gaps"] == 1
    assert state.attributes["filled_intervals"] == 1

    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diag)
    assert "box-secret" not in text
    assert "boxuser" not in text
    assert MAC_A not in text

    with patch(
        "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
        return_value=(CONNECT, 10 * 24 * 3600),
    ) as refresh:
        await hass.services.async_call(DOMAIN, "refresh", blocking=True)
        await hass.async_block_till_done()
        assert refresh.call_count == 1


async def test_reboot_gap_is_unknown_on_the_websocket(
    hass: HomeAssistant, hass_storage: dict, hass_ws_client
) -> None:
    """A FRITZ!Box boot inside the outage is reported as unknown."""
    _remember_outage(hass_storage, ENTRY_UNKNOWN)
    entry = _entry(ENTRY_UNKNOWN, "fritz.box-unknown")
    entry.add_to_hass(hass)
    _register_phone(hass, ENTRY_UNKNOWN)
    await hass.config.async_set_time_zone("UTC")
    with (
        patch(
            "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
            return_value=(CONNECT, 30 * 60),
        ),
        patch(
            "custom_components.anwesenheit_nachtrag.coordinator.dt_util.utcnow",
            return_value=FIXED,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "anwesenheit_nachtrag/intervals"})
    message = await client.receive_json()
    assert message["result"]["persons"] == {}
    assert message["result"]["gaps"][0]["status"] == "unknown"


async def test_setup_auth_failure_is_a_single_attempt(hass: HomeAssistant) -> None:
    """A rejected login raises reauth and does not hammer the box."""
    entry = _entry("01auth00000000000000000001", "fritz.box-auth")
    entry.add_to_hass(hass)
    with patch(
        "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
        side_effect=FritzLoginRejected("login rejected"),
    ) as fetch:
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert fetch.call_count == 1


async def test_first_start_without_heartbeat_uses_recorder_runs(
    hass: HomeAssistant, hass_ws_client
) -> None:
    """No stored heartbeat: a recorder-run gap is still filled, including on refresh."""
    hass.config.components.add("recorder")
    entry_id = "01runs00000000000000000001"
    entry = _entry(entry_id, "fritz.box-runs")
    entry.add_to_hass(hass)
    _register_phone(hass, entry_id)
    await hass.config.async_set_time_zone("UTC")
    now = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
    gap = (datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc), now)
    seen: list[tuple[datetime, datetime]] = []

    def _runs(_hass: HomeAssistant, start: datetime, end: datetime) -> list:
        seen.append((start, end))
        return [gap]

    class _Recorder:
        def async_add_executor_job(self, target, *args):
            future = hass.loop.create_future()
            future.set_result(target(*args))
            return future

    with (
        patch(
            "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
            return_value=(CONNECT, 10 * 24 * 3600),
        ),
        patch(
            "custom_components.anwesenheit_nachtrag.coordinator.dt_util.utcnow",
            return_value=now,
        ),
        patch(
            "homeassistant.components.recorder.get_instance",
            return_value=_Recorder(),
        ),
        patch(
            "custom_components.anwesenheit_nachtrag.coordinator.read_recorder_run_gaps",
            side_effect=_runs,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await hass.services.async_call(DOMAIN, "refresh", blocking=True)
        await hass.async_block_till_done()
    assert len(seen) == 2
    assert seen[0][1] - seen[0][0] == RETENTION
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "anwesenheit_nachtrag/intervals"})
    message = await client.receive_json()
    assert message["result"]["gaps"] == [
        {
            "start": "2026-12-10T08:00:00+00:00",
            "end": "2026-12-10T18:00:00+00:00",
            "status": "filled",
        }
    ]
    assert message["result"]["persons"]["person.alice"][0]["start"] == (
        "2026-12-10T09:00:00+00:00"
    )
