from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    CONF_LOCATION, CONF_UNIT_ID, CONF_DEVICE_TYPE,
    DEVICE_TYPE_CHARGER, DEVICE_TYPE_INVERTER,
    CHARGER_RTC_BASE, CHARGER_RTC_LEN,
)
from .coordinator import TracerCoordinator

_LOGGER = logging.getLogger(__name__)


def _device_name(entry: ConfigEntry) -> str:
    dt = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)
    kind = "Inverter" if dt == DEVICE_TYPE_INVERTER else "Tracer"
    return f"Epever {kind} - {entry.data[CONF_LOCATION]}"


def _device_model(entry: ConfigEntry) -> str:
    dt = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)
    return "IPower IP5000-42-Plus" if dt == DEVICE_TYPE_INVERTER else "Tracer AN (5420AN/8420AN)"


class _ButtonBase(ButtonEntity):
    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        self._coordinator = coordinator
        self._entry = entry
        self._loc = entry.data[CONF_LOCATION]
        self._uid = int(entry.data[CONF_UNIT_ID])

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._loc}_{self._uid}")},
            name=_device_name(self._entry),
            manufacturer="Epever",
            model=_device_model(self._entry),
        )


class ChargerSyncClockButton(_ButtonBase):
    """Writes HA's current local time into the Tracer RTC registers (0x9013-0x9015).

    The Tracer resets its today/month/year energy counters at midnight
    according to its own internal clock.  If the device RTC drifts or was
    never set to the local timezone the daily reset will occur at the wrong
    time.  Press this button after adding the device (or after any power
    cycle that resets the RTC) to align the device clock with Home Assistant.

    Register layout (B-Series V2.3 spec):
      0x9013  D15-D8=minute  D7-D0=second
      0x9014  D15-D8=day     D7-D0=hour
      0x9015  D15-D8=year    D7-D0=month   (year = last 2 digits, e.g. 25 for 2025)

    All three registers are written atomically as a single FC16 block.
    """

    _attr_icon = "mdi:clock-sync"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._loc}_{self._uid}_sync_clock"
        self._attr_name = f"{self._loc} Sync Device Clock"
        self._attr_has_entity_name = False

    async def async_press(self) -> None:
        """Write the current HA local time to the device RTC."""
        if not self._coordinator.is_write_enabled():
            raise RuntimeError(
                "Writes are disabled. Enable the 'Write enabled' switch first."
            )

        now: datetime = dt_util.now()  # HA local time, respects tz configured in HA
        _LOGGER.info(
            "Syncing Tracer RTC to HA local time: %s (tz=%s)",
            now.strftime("%Y-%m-%d %H:%M:%S"), now.tzinfo,
        )

        year   = now.year % 100   # e.g. 2025 → 25
        month  = now.month        # 1-12
        day    = now.day          # 1-31
        hour   = now.hour         # 0-23
        minute = now.minute       # 0-59
        second = now.second       # 0-59

        # Pack into three 16-bit register values
        reg_9013 = (minute << 8) | second   # D15-D8=minute, D7-D0=second
        reg_9014 = (day    << 8) | hour     # D15-D8=day,    D7-D0=hour
        reg_9015 = (year   << 8) | month    # D15-D8=year,   D7-D0=month

        block = [reg_9013, reg_9014, reg_9015]

        uid = self._coordinator._unit_id
        client = self._coordinator._client
        executor = self._coordinator._executor
        lock = self._coordinator._lock

        try:
            async with lock:
                await asyncio.get_event_loop().run_in_executor(
                    executor,
                    lambda: client.write_holding_block(CHARGER_RTC_BASE, block, unit_id=uid),
                )
            _LOGGER.info(
                "Tracer RTC synced: %04d-%02d-%02d %02d:%02d:%02d",
                now.year, month, day, hour, minute, second,
            )
        except Exception as exc:
            _LOGGER.error("Failed to sync Tracer RTC: %s", exc)
            raise


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: TracerCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    device_type = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)

    entities: list[ButtonEntity] = []

    # RTC sync is only applicable to the charger (Tracer AN).
    # The inverter (IPower) does not expose RTC registers in its protocol.
    if device_type == DEVICE_TYPE_CHARGER:
        entities.append(ChargerSyncClockButton(coordinator, entry))

    async_add_entities(entities)
