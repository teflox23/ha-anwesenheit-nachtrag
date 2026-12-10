"""Fetch the WLAN log and fill presence gaps without writing the recorder."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DEVICE_TRACKERS,
    CONF_MERGE_MINUTES,
    CONF_PERSONS,
    DEFAULT_MERGE_MINUTES,
    DOMAIN,
    HEARTBEAT_INTERVAL,
    RETENTION,
    STORAGE_VERSION,
    UPDATE_INTERVAL,
)
from .devices import person_mac_map
from .fritz_client import (
    AttemptGate,
    FritzLoginRejected,
    FritzUnreachable,
    fetch_log_and_uptime,
)
from .parser import parse_rows
from .presence import (
    apply_backfill,
    boot_time_from_uptime,
    build_person_intervals,
    from_iso,
    to_iso,
    windows_from_states,
)

_LOGGER = logging.getLogger(__name__)


class AnwesenheitCoordinator(DataUpdateCoordinator[dict]):
    """Hourly log fetch plus a startup gap from the last heartbeat."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Create the coordinator for one config entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.entry = entry
        self.started_at = dt_util.utcnow()
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._stored: dict = {"intervals": {}, "gaps": []}
        self._gate = AttemptGate()
        self._startup_done = False
        self._heartbeat = None
        self._lock = asyncio.Lock()

    async def async_load(self) -> None:
        """Load the persisted intervals, gaps, and heartbeat."""
        loaded = await self._store.async_load()
        if isinstance(loaded, dict):
            loaded.setdefault("intervals", {})
            loaded.setdefault("gaps", [])
            self._stored = loaded

    def start_heartbeat(self) -> None:
        """Remember that Home Assistant is running, every few minutes."""
        if self._heartbeat is None:
            self._heartbeat = async_track_time_interval(
                self.hass, self._async_heartbeat, HEARTBEAT_INTERVAL
            )

    async def _async_heartbeat(self, _now: datetime) -> None:
        async with self._lock:
            self._stored["last_alive"] = to_iso(dt_util.utcnow())
            await self._store.async_save(self._stored)

    async def async_close(self) -> None:
        """Stop the heartbeat and stamp last_alive so a clean restart is not a gap."""
        if self._heartbeat is not None:
            self._heartbeat()
            self._heartbeat = None
        async with self._lock:
            self._stored["last_alive"] = to_iso(dt_util.utcnow())
            await self._store.async_save(self._stored)
        await self.async_shutdown()

    def _merge(self) -> timedelta:
        try:
            minutes = int(self.entry.options.get(CONF_MERGE_MINUTES, DEFAULT_MERGE_MINUTES))
        except (TypeError, ValueError):
            minutes = DEFAULT_MERGE_MINUTES
        return timedelta(minutes=max(minutes, 0))

    def _trackers(self) -> list[str]:
        trackers: list[str] = []
        for item in self.entry.options.get(CONF_PERSONS, []):
            trackers.extend(item.get(CONF_DEVICE_TRACKERS, []))
        return trackers

    async def _recorder_windows(
        self, entity_ids: list[str], start: datetime, end: datetime
    ) -> list[tuple[datetime, datetime]]:
        """Read unavailable/unknown windows. Skipped when the recorder is off."""
        if not entity_ids or "recorder" not in self.hass.config.components:
            return []
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.history import get_significant_states

        def _read():
            return get_significant_states(
                self.hass,
                start,
                end,
                entity_ids,
                None,
                True,
                False,
                False,
                True,
            )

        try:
            history = await get_instance(self.hass).async_add_executor_job(_read)
        except Exception as err:  # noqa: BLE001 - history is optional
            _LOGGER.debug("recorder history unavailable (%s)", type(err).__name__)
            return []
        windows: list[tuple[datetime, datetime]] = []
        for states in history.values():
            windows.extend(windows_from_states(list(states), start, end))
        return windows

    async def _async_update_data(self) -> dict:
        now = dt_util.utcnow()
        if not self._gate.allow(now):
            assert self._gate.next_at is not None
            remaining = max((self._gate.next_at - now).total_seconds(), 1)
            raise UpdateFailed("login backoff active", retry_after=remaining)
        try:
            rows, uptime = await self.hass.async_add_executor_job(
                fetch_log_and_uptime,
                self.entry.data[CONF_HOST],
                self.entry.data[CONF_USERNAME],
                self.entry.data[CONF_PASSWORD],
            )
        except FritzLoginRejected as err:
            self._gate.note_auth_failure(now)
            raise ConfigEntryAuthFailed("FRITZ!Box login failed") from err
        except FritzUnreachable as err:
            nxt = self._gate.note_connection_failure(now)
            raise UpdateFailed(
                "cannot reach the FRITZ!Box",
                retry_after=(nxt - now).total_seconds(),
            ) from err

        self._gate.note_success()
        _LOGGER.debug("fetched %s wlan log rows", len(rows))
        events = parse_rows(rows, dt_util.get_default_time_zone())
        mac_map = person_mac_map(self.hass, dict(self.entry.options))
        merge = self._merge()
        person_intervals = {
            person: build_person_intervals(events, macs, now, merge)
            for person, macs in mac_map.items()
        }
        candidates: list[tuple[datetime, datetime]] = []
        if not self._startup_done:
            last_alive = self._stored.get("last_alive")
            if isinstance(last_alive, str):
                start = from_iso(last_alive)
                if start < self.started_at:
                    candidates.append((start, self.started_at))
        if isinstance(self._stored.get("last_alive"), str):
            lookback = max(from_iso(self._stored["last_alive"]), now - RETENTION)
        else:
            lookback = now - timedelta(days=1)
        candidates.extend(await self._recorder_windows(self._trackers(), lookback, now))
        async with self._lock:
            intervals, gaps = apply_backfill(
                stored_intervals=self._stored.get("intervals", {}),
                stored_gaps=self._stored.get("gaps", []),
                person_intervals=person_intervals,
                candidate_gaps=candidates,
                boot_time=boot_time_from_uptime(now, uptime),
                now=now,
            )
            self._stored["intervals"] = intervals
            self._stored["gaps"] = gaps
            self._stored["last_fetch"] = to_iso(now)
            self._stored["last_alive"] = to_iso(now)
            await self._store.async_save(self._stored)
            self._startup_done = True
            return self.public_state()

    def public_state(self) -> dict:
        """Return the snapshot exposed to the sensor and the websocket."""
        intervals = self._stored.get("intervals", {})
        gaps = self._stored.get("gaps", [])
        return {
            "last_fetch": self._stored.get("last_fetch"),
            "intervals": intervals,
            "gaps": gaps,
            "gap_count": len(gaps),
            "filled_intervals": sum(len(items) for items in intervals.values()),
        }
