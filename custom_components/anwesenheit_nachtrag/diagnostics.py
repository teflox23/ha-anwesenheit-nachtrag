"""Diagnostics with credentials and MAC addresses removed."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_EXTRA_MACS, DOMAIN
from .coordinator import AnwesenheitCoordinator

TO_REDACT = {
    "password",
    "username",
    "mac",
    "macs",
    CONF_EXTRA_MACS,
    "sid",
    "token",
}
_MAC_TEXT = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")


def _redact_mac_text(value: Any) -> Any:
    if isinstance(value, str):
        return _MAC_TEXT.sub("**REDACTED**", value)
    if isinstance(value, dict):
        return {key: _redact_mac_text(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_mac_text(item) for item in value]
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for one config entry."""
    coordinator: AnwesenheitCoordinator = hass.data[DOMAIN][entry.entry_id]
    state = coordinator.public_state()
    payload = {
        "entry": entry.as_dict(),
        "last_fetch": state.get("last_fetch"),
        "gap_count": state.get("gap_count"),
        "filled_intervals": state.get("filled_intervals"),
        "gaps": state.get("gaps"),
    }
    return _redact_mac_text(async_redact_data(payload, TO_REDACT))
