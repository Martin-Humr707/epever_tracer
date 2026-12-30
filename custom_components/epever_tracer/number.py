from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberEntityDescription, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN, CONF_LOCATION, CONF_UNIT_ID, CONF_DEVICE_TYPE,
    DEVICE_TYPE_CHARGER, DEVICE_TYPE_INVERTER,
    BATTERY_BLOCK_BASE, BATTERY_BLOCK_LEN,
    INVERTER_VBLOCK_BASE, INVERTER_VBLOCK_LEN,
)
from .coordinator import TracerCoordinator


@dataclass(frozen=True, kw_only=True)
class TracerNumberDescription(NumberEntityDescription):
    register: int
    scale: float = 1.0
    signed: bool = False      # True for registers that store signed s16 (temperature limits)
    packed_hm: str | None = None  # "hour" or "minute" — for registers encoding H in D15:D8, M in D7:D0
    min_raw: int = -32768     # default covers full signed range; clipped by native_min_value
    max_raw: int = 0x7FFF


def _raw_to_s16(raw: int) -> int:
    """Interpret a u16 Modbus register value as a signed 16-bit integer."""
    return raw - 0x10000 if raw > 0x7FFF else raw


def _s16_to_u16(signed_val: int) -> int:
    """Convert a signed 16-bit integer to unsigned wire format for Modbus."""
    return signed_val & 0xFFFF


# ---------------------------------------------------------------------------
# Charger numbers — battery parameter block 0x9000..0x900E
# ---------------------------------------------------------------------------

def build_charger_numbers() -> list[TracerNumberDescription]:
    return [
        TracerNumberDescription(
            key="battery_capacity", name="Battery Capacity",
            register=0x9001, scale=1.0,
            native_unit_of_measurement="Ah",
            native_min_value=1, native_max_value=9999, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="temperature_compensation_coefficient", name="Temperature Compensation Coefficient",
            register=0x9002, scale=100.0,
            native_unit_of_measurement="mV/°C/2V",
            native_min_value=0.0, native_max_value=9.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="high_voltage_disconnect", name="High Voltage Disconnect",
            register=0x9003, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="charging_limit_voltage", name="Charging Limit Voltage",
            register=0x9004, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="over_voltage_reconnect", name="Over Voltage Reconnect",
            register=0x9005, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="equalization_voltage", name="Equalization Voltage",
            register=0x9006, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="boost_voltage", name="Boost Voltage",
            register=0x9007, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="float_voltage", name="Float Voltage",
            register=0x9008, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="boost_reconnect_voltage", name="Boost Reconnect Voltage",
            register=0x9009, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="low_voltage_reconnect", name="Low Voltage Reconnect",
            register=0x900A, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="under_voltage_recover", name="Under Voltage Recover",
            register=0x900B, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="under_voltage_warning", name="Under Voltage Warning",
            register=0x900C, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="low_voltage_disconnect", name="Low Voltage Disconnect",
            register=0x900D, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="discharging_limit_voltage", name="Discharging Limit Voltage",
            register=0x900E, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        # ── Battery temperature limits (0x9017 / 0x9018) ───────────────────
        TracerNumberDescription(
            key="battery_temp_upper_limit", name="Battery Temperature Upper Limit",
            register=0x9017, scale=100.0, signed=True,
            device_class=NumberDeviceClass.TEMPERATURE, native_unit_of_measurement="°C",
            native_min_value=-40.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="battery_temp_lower_limit", name="Battery Temperature Lower Limit",
            register=0x9018, scale=100.0, signed=True,
            device_class=NumberDeviceClass.TEMPERATURE, native_unit_of_measurement="°C",
            native_min_value=-40.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        # ── Device temperature limits (0x9019 / 0x901A) ────────────────────
        TracerNumberDescription(
            key="device_temp_upper_limit", name="Device Temperature Upper Limit",
            register=0x9019, scale=100.0, signed=True,
            device_class=NumberDeviceClass.TEMPERATURE, native_unit_of_measurement="°C",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="device_temp_recovery", name="Device Over-Temperature Recovery",
            register=0x901A, scale=100.0, signed=True,
            device_class=NumberDeviceClass.TEMPERATURE, native_unit_of_measurement="°C",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        # ── Backlight time (0x9063) ─────────────────────────────────────────
        TracerNumberDescription(
            key="backlight_time", name="Backlight Time",
            register=0x9063, scale=1.0,
            native_unit_of_measurement="s",
            native_min_value=0, native_max_value=3600, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        # ── Charging duration limits (0x906B / 0x906C) ─────────────────────
        TracerNumberDescription(
            key="equalize_charging_time", name="Equalize Charging Time",
            register=0x906B, scale=1.0,
            native_unit_of_measurement="min",
            native_min_value=0, native_max_value=120, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="boost_charging_time", name="Boost Charging Time",
            register=0x906C, scale=1.0,
            native_unit_of_measurement="min",
            native_min_value=0, native_max_value=120, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        # ── Load output working time lengths (0x903E / 0x903F) ─────────────
        # Each register encodes hours in D15-D8 and minutes in D7-D0.
        # Exposed as two separate number entities (hours and minutes) for each timer.
        TracerNumberDescription(
            key="load_working_time1_hour", name="Load Working Time 1 Hour",
            register=0x903E, scale=1.0, packed_hm="hour",
            native_unit_of_measurement="h",
            native_min_value=0, native_max_value=23, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="load_working_time1_minute", name="Load Working Time 1 Minute",
            register=0x903E, scale=1.0, packed_hm="minute",
            native_unit_of_measurement="min",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="load_working_time2_hour", name="Load Working Time 2 Hour",
            register=0x903F, scale=1.0, packed_hm="hour",
            native_unit_of_measurement="h",
            native_min_value=0, native_max_value=23, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="load_working_time2_minute", name="Load Working Time 2 Minute",
            register=0x903F, scale=1.0, packed_hm="minute",
            native_unit_of_measurement="min",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        # ── Turn on / off timing 1 ──────────────────────────────────────────
        TracerNumberDescription(
            key="turn_on1_second",  name="Turn On Timing 1 Second",
            register=0x9042, scale=1.0, native_unit_of_measurement="s",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_on1_minute",  name="Turn On Timing 1 Minute",
            register=0x9043, scale=1.0, native_unit_of_measurement="min",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_on1_hour",    name="Turn On Timing 1 Hour",
            register=0x9044, scale=1.0, native_unit_of_measurement="h",
            native_min_value=0, native_max_value=23, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_off1_second", name="Turn Off Timing 1 Second",
            register=0x9045, scale=1.0, native_unit_of_measurement="s",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_off1_minute", name="Turn Off Timing 1 Minute",
            register=0x9046, scale=1.0, native_unit_of_measurement="min",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_off1_hour",   name="Turn Off Timing 1 Hour",
            register=0x9047, scale=1.0, native_unit_of_measurement="h",
            native_min_value=0, native_max_value=23, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        # ── Turn on / off timing 2 ──────────────────────────────────────────
        TracerNumberDescription(
            key="turn_on2_second",  name="Turn On Timing 2 Second",
            register=0x9048, scale=1.0, native_unit_of_measurement="s",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_on2_minute",  name="Turn On Timing 2 Minute",
            register=0x9049, scale=1.0, native_unit_of_measurement="min",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_on2_hour",    name="Turn On Timing 2 Hour",
            register=0x904A, scale=1.0, native_unit_of_measurement="h",
            native_min_value=0, native_max_value=23, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_off2_second", name="Turn Off Timing 2 Second",
            register=0x904B, scale=1.0, native_unit_of_measurement="s",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_off2_minute", name="Turn Off Timing 2 Minute",
            register=0x904C, scale=1.0, native_unit_of_measurement="min",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="turn_off2_hour",   name="Turn Off Timing 2 Hour",
            register=0x904D, scale=1.0, native_unit_of_measurement="h",
            native_min_value=0, native_max_value=23, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        # ── Length of night (0x9065) — packed h/m same as working time ──────
        TracerNumberDescription(
            key="night_length_hour",   name="Night Length Hour",
            register=0x9065, scale=1.0, packed_hm="hour", native_unit_of_measurement="h",
            native_min_value=0, native_max_value=23, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="night_length_minute", name="Night Length Minute",
            register=0x9065, scale=1.0, packed_hm="minute", native_unit_of_measurement="min",
            native_min_value=0, native_max_value=59, native_step=1,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
    ]


# ---------------------------------------------------------------------------
# Inverter numbers — protection threshold block 0x902F..0x9036
# Registers 0x9034 (HV immediate), 0x9035 (HI rated), 0x9036 (HI recovery)
# are read-only per protocol and shown as DIAGNOSTIC only (no write).
# ---------------------------------------------------------------------------

def build_inverter_numbers() -> list[TracerNumberDescription]:
    return [
        TracerNumberDescription(
            key="inv_low_voltage_5s", name="Over-Discharge Voltage (5 s)",
            register=0x9030, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="inv_low_voltage_recovery", name="Over-Discharge Recovery Voltage",
            register=0x9031, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="inv_high_voltage_recovery", name="Over-Voltage Recovery Voltage",
            register=0x9032, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
        TracerNumberDescription(
            key="inv_high_voltage_5s", name="Over-Voltage (5 s)",
            register=0x9033, scale=100.0,
            device_class=NumberDeviceClass.VOLTAGE, native_unit_of_measurement="V",
            native_min_value=0.0, native_max_value=100.0, native_step=0.01,
            mode=NumberMode.BOX, entity_category=EntityCategory.CONFIG,
        ),
    ]


# ---------------------------------------------------------------------------
# Entity classes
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


class TracerConfigNumber(TracerBase, NumberEntity):
    entity_description: TracerNumberDescription

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry, desc: TracerNumberDescription) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = desc
        self._attr_unique_id = f"{self._loc}_{self._uid}_{desc.key}"
        self._attr_name = f"{self._loc} {desc.name}"
        self._attr_has_entity_name = False

    @property
    def native_value(self) -> float | None:
        raw = (self.coordinator.data or {}).get(self.entity_description.register)
        if raw is None:
            return None
        raw = int(raw)
        phm = self.entity_description.packed_hm
        if phm == "hour":
            return float((raw >> 8) & 0xFF)
        if phm == "minute":
            return float(raw & 0xFF)
        if self.entity_description.signed:
            raw = _raw_to_s16(raw)
        return raw / self.entity_description.scale

    async def async_set_native_value(self, value: float) -> None:
        reg = self.entity_description.register
        phm = self.entity_description.packed_hm

        if phm is not None:
            # Read current packed value, replace the relevant byte, write back
            current_raw = int((self.coordinator.data or {}).get(reg, 0))
            new_int = int(round(value))
            if phm == "hour":
                wire_raw = (new_int << 8) | (current_raw & 0xFF)
            else:  # minute
                wire_raw = (current_raw & 0xFF00) | (new_int & 0xFF)
        else:
            signed_raw = int(round(float(value) * self.entity_description.scale))
            wire_raw = _s16_to_u16(signed_raw) if self.entity_description.signed else signed_raw

        if not 0 <= wire_raw <= 0xFFFF:
            raise ValueError(
                f"Register 0x{reg:04X} wire value out of u16 range: {wire_raw}"
            )

        device_type = self._entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)

        if device_type == DEVICE_TYPE_CHARGER and BATTERY_BLOCK_BASE <= reg < BATTERY_BLOCK_BASE + BATTERY_BLOCK_LEN:
            # Charger: must write entire battery block atomically via FC16
            await self.coordinator.async_write_battery_params({reg: wire_raw}, force_user_defined=True)

        elif device_type == DEVICE_TYPE_INVERTER and INVERTER_VBLOCK_BASE <= reg < INVERTER_VBLOCK_BASE + INVERTER_VBLOCK_LEN:
            # Inverter: must write entire voltage-threshold block atomically via FC16
            await self.coordinator.async_write_inverter_vblock({reg: wire_raw})

        else:
            await self.coordinator.async_write_holding_u16(reg, wire_raw)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: TracerCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    device_type = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)

    descs = build_inverter_numbers() if device_type == DEVICE_TYPE_INVERTER else build_charger_numbers()
    async_add_entities([TracerConfigNumber(coordinator, entry, desc) for desc in descs])
