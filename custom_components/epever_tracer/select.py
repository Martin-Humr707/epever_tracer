from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN, CONF_LOCATION, CONF_UNIT_ID, CONF_DEVICE_TYPE,
    DEVICE_TYPE_CHARGER, DEVICE_TYPE_INVERTER,
    BATTERY_TYPE_REGISTER, BATTERY_RATED_VOLTAGE_REGISTER,
    BATTERY_TYPE_OPTIONS, BATTERY_RATED_VOLTAGE_OPTIONS,
    BATTERY_MANAGEMENT_MODE_OPTIONS,
    LOAD_CTRL_MODE_REGISTER, LOAD_TIMER_SEL_REGISTER,
    LOAD_CTRL_MODE_OPTIONS,
    INVERTER_AC_VOLTAGE_OPTIONS, INVERTER_AC_FREQ_OPTIONS,
)
from .coordinator import TracerCoordinator


@dataclass(frozen=True, kw_only=True)
class TracerSelectDescription(SelectEntityDescription):
    register: int
    options_map: dict[int, str]


# ---------------------------------------------------------------------------
# Charger selects
# ---------------------------------------------------------------------------

def build_charger_selects() -> list[TracerSelectDescription]:
    return [
        TracerSelectDescription(
            key="battery_type",
            name="Battery Type",
            register=BATTERY_TYPE_REGISTER,
            options_map=BATTERY_TYPE_OPTIONS,
            options=list(BATTERY_TYPE_OPTIONS.values()),
            entity_category=EntityCategory.CONFIG,
        ),
        TracerSelectDescription(
            key="battery_rated_voltage_mode",
            name="Battery Rated Voltage Mode",
            register=BATTERY_RATED_VOLTAGE_REGISTER,
            options_map=BATTERY_RATED_VOLTAGE_OPTIONS,
            options=list(BATTERY_RATED_VOLTAGE_OPTIONS.values()),
            entity_category=EntityCategory.CONFIG,
        ),
        # 0x9070 — battery management mode / Li-ion protect
        TracerSelectDescription(
            key="battery_management_mode",
            name="Li-ion Battery Protect / Management Mode",
            register=0x9070,
            options_map=BATTERY_MANAGEMENT_MODE_OPTIONS,
            options=list(BATTERY_MANAGEMENT_MODE_OPTIONS.values()),
            entity_category=EntityCategory.CONFIG,
        ),
        # 0x903D — load controlling mode
        TracerSelectDescription(
            key="load_ctrl_mode",
            name="Load Controlling Mode",
            register=LOAD_CTRL_MODE_REGISTER,
            options_map=LOAD_CTRL_MODE_OPTIONS,
            options=list(LOAD_CTRL_MODE_OPTIONS.values()),
            entity_category=EntityCategory.CONFIG,
        ),
        # 0x9069 — load timing control selection (0=timer1 only, 1=both timers)
        TracerSelectDescription(
            key="load_timer_selection",
            name="Load Timer Selection",
            register=LOAD_TIMER_SEL_REGISTER,
            options_map={0: "timer_1_only", 1: "timer_1_and_2"},
            options=["timer_1_only", "timer_1_and_2"],
            entity_category=EntityCategory.CONFIG,
        ),
    ]


# ---------------------------------------------------------------------------
# Inverter selects — AC output voltage and frequency
# Only available on IP-Plus / NP4000-22 / NP5000-42.
# On plain IP series these registers are silently ignored or return 0.
# ---------------------------------------------------------------------------

def build_inverter_selects() -> list[TracerSelectDescription]:
    return [
        TracerSelectDescription(
            key="inverter_ac_voltage",
            name="Output AC Voltage",
            register=0x9022,
            options_map=INVERTER_AC_VOLTAGE_OPTIONS,
            options=list(INVERTER_AC_VOLTAGE_OPTIONS.values()),
            entity_category=EntityCategory.CONFIG,
        ),
        TracerSelectDescription(
            key="inverter_ac_freq",
            name="Output AC Frequency",
            register=0x9023,
            options_map=INVERTER_AC_FREQ_OPTIONS,
            options=list(INVERTER_AC_FREQ_OPTIONS.values()),
            entity_category=EntityCategory.CONFIG,
        ),
    ]


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _device_name(entry: ConfigEntry) -> str:
    dt = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)
    kind = "Inverter" if dt == DEVICE_TYPE_INVERTER else "Tracer"
    return f"Epever {kind} - {entry.data[CONF_LOCATION]}"


def _device_model(entry: ConfigEntry) -> str:
    dt = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)
    return "IPower IP5000-42-Plus" if dt == DEVICE_TYPE_INVERTER else "Tracer AN (5420AN/8420AN)"


class TracerBase(CoordinatorEntity[TracerCoordinator]):
    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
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


# ---------------------------------------------------------------------------
# Entity class
# ---------------------------------------------------------------------------

class TracerConfigSelect(TracerBase, SelectEntity):
    entity_description: TracerSelectDescription

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry, desc: TracerSelectDescription) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = desc
        self._attr_unique_id = f"{self._loc}_{self._uid}_{desc.key}"
        self._attr_name = f"{self._loc} {desc.name}"
        self._attr_has_entity_name = False

    @property
    def current_option(self) -> str | None:
        raw = (self.coordinator.data or {}).get(self.entity_description.register)
        if raw is None:
            return None
        return self.entity_description.options_map.get(raw, f"unknown_{raw}")

    async def async_select_option(self, option: str) -> None:
        raw_by_option = {v: k for k, v in self.entity_description.options_map.items()}
        if option not in raw_by_option:
            raise ValueError(f"Unsupported option: {option}")
        raw = raw_by_option[option]
        reg = self.entity_description.register

        if reg == BATTERY_TYPE_REGISTER:
            # Battery type is inside the charger block but gets its own FC06 path
            await self.coordinator.async_set_battery_type(raw)
        else:
            # All other selects (battery rated voltage, inverter AC V/Hz) use plain FC06
            await self.coordinator.async_write_holding_u16(reg, raw)


# ---------------------------------------------------------------------------
# Platform setup
# ---------------------------------------------------------------------------

async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: TracerCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    device_type = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)

    descs = build_inverter_selects() if device_type == DEVICE_TYPE_INVERTER else build_charger_selects()
    async_add_entities([TracerConfigSelect(coordinator, entry, desc) for desc in descs])
