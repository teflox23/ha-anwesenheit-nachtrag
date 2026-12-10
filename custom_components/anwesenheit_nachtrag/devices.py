"""Resolve WLAN MAC addresses from FRITZ!Box device tracker entities."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import CONF_DEVICE_TRACKERS, CONF_EXTRA_MACS, CONF_PERSON, CONF_PERSONS
from .parser import normalize_mac


def macs_for_entities(hass: HomeAssistant, entity_ids: list[str]) -> set[str]:
    """Read MAC connections from the device registry for tracker entities."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    found: set[str] = set()
    for entity_id in entity_ids:
        entry = ent_reg.async_get(entity_id)
        if entry is None or entry.device_id is None:
            continue
        device = dev_reg.async_get(entry.device_id)
        if device is None:
            continue
        for conn_type, conn_value in device.connections:
            if conn_type != dr.CONNECTION_NETWORK_MAC:
                continue
            mac = normalize_mac(conn_value)
            if mac:
                found.add(mac)
    return found


def person_mac_map(hass: HomeAssistant, options: dict) -> dict[str, set[str]]:
    """Map each configured person to the union of registry and extra MACs."""
    result: dict[str, set[str]] = {}
    for item in options.get(CONF_PERSONS, []):
        person = item.get(CONF_PERSON)
        if not person:
            continue
        macs: set[str] = set()
        for value in item.get(CONF_EXTRA_MACS, []):
            mac = normalize_mac(value)
            if mac:
                macs.add(mac)
        macs.update(macs_for_entities(hass, list(item.get(CONF_DEVICE_TRACKERS, []))))
        if macs:
            result[person] = macs
    return result
