"""Diagnostic sensor for the last log fetch."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AnwesenheitCoordinator
from .presence import from_iso


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the diagnostic sensor."""
    coordinator: AnwesenheitCoordinator = entry.runtime_data
    async_add_entities([LastFetchSensor(coordinator, entry)])


class LastFetchSensor(CoordinatorEntity[AnwesenheitCoordinator], SensorEntity):
    """When the WLAN log was last read, and how many gaps were kept."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_fetch"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:account-clock"

    def __init__(self, coordinator: AnwesenheitCoordinator, entry: ConfigEntry) -> None:
        """Tie the sensor to the config entry."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}-last-fetch"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Anwesenheit Nachtrag",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> datetime | None:
        """Return the last successful fetch time."""
        raw = (self.coordinator.data or {}).get("last_fetch")
        if not raw:
            return None
        return from_iso(raw)

    @property
    def extra_state_attributes(self) -> dict[str, int]:
        """Return how many gaps and filled intervals are stored."""
        data = self.coordinator.data or {}
        return {
            "gaps": data.get("gap_count", 0),
            "filled_intervals": data.get("filled_intervals", 0),
        }
