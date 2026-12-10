"""Fill presence gaps from the FRITZ!Box WLAN event log."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import probatio
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, SERVICE_REFRESH
from .coordinator import AnwesenheitCoordinator
from .presence import from_iso, snapshot_between

PLATFORMS = [Platform.SENSOR]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the websocket command and the refresh service."""
    hass.data.setdefault(DOMAIN, {})
    websocket_api.async_register_command(hass, ws_intervals)

    async def handle_refresh(_call: ServiceCall) -> None:
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is not ConfigEntryState.LOADED:
                continue
            coordinator: AnwesenheitCoordinator = entry.runtime_data
            await coordinator.async_refresh()

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, handle_refresh)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one FRITZ!Box presence backfill entry."""
    coordinator = AnwesenheitCoordinator(hass, entry)
    await coordinator.async_load()
    entry.runtime_data = coordinator
    hass.data[DOMAIN][entry.entry_id] = coordinator
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_heartbeat()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the entry and stamp the heartbeat."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: AnwesenheitCoordinator = entry.runtime_data
        await coordinator.async_close()
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


def _parse_bound(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return from_iso(value)
    except ValueError as err:
        raise ValueError("invalid time") from err


def collect_intervals(
    hass: HomeAssistant, start: datetime | None, end: datetime | None
) -> dict[str, Any]:
    """Merge the stored intervals of every loaded config entry."""
    persons: dict[str, list[dict[str, str]]] = {}
    gaps: list[dict[str, str]] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        coordinator: AnwesenheitCoordinator = entry.runtime_data
        state = coordinator.public_state()
        snapshot = snapshot_between(state["intervals"], state["gaps"], start, end)
        for person, items in snapshot["persons"].items():
            persons.setdefault(person, []).extend(items)
        gaps.extend(snapshot["gaps"])
    return {"persons": persons, "gaps": gaps}


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "anwesenheit_nachtrag/intervals",
        probatio.Optional("start"): str,
        probatio.Optional("end"): str,
    }
)
@websocket_api.async_response
async def ws_intervals(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return filled intervals and gaps, optionally clipped to a window."""
    try:
        start = _parse_bound(msg.get("start"))
        end = _parse_bound(msg.get("end"))
    except ValueError:
        connection.send_error(
            msg["id"], websocket_api.ERR_INVALID_FORMAT, "invalid time range"
        )
        return
    if start is not None and end is not None and end <= start:
        connection.send_error(
            msg["id"], websocket_api.ERR_INVALID_FORMAT, "invalid time range"
        )
        return
    connection.send_result(msg["id"], collect_intervals(hass, start, end))
