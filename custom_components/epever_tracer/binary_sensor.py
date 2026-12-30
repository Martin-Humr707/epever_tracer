from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass, BinarySensorEntity, BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN, CONF_LOCATION, CONF_UNIT_ID, CONF_DEVICE_TYPE,
    DEVICE_TYPE_CHARGER, DEVICE_TYPE_INVERTER,
    INVERTER_DISCRETE_OVER_TEMP,
)
from .coordinator import TracerCoordinator


def _get_u16(data: dict | None, addr: int) -> int | None:
    return data.get(addr) if data else None


def _bit(value: int, bit: int) -> bool:
    return ((value >> bit) & 1) == 1


# ---------------------------------------------------------------------------
# Description dataclasses
# ---------------------------------------------------------------------------

@dataclass(frozen=True, kw_only=True)
class TracerBinaryDescription(BinarySensorEntityDescription):
    value_fn: Callable[[dict], bool]


@dataclass(frozen=True, kw_only=True)
class TracerBitBinaryDescription(BinarySensorEntityDescription):
    register: int
    bit: int


# ---------------------------------------------------------------------------
# Charger binary sensors
# ---------------------------------------------------------------------------

def _pv_running(d: dict) -> bool:
    lo = d.get(0x3102)
    hi = d.get(0x3103)
    if lo is None or hi is None:
        return False
    return ((hi << 16) | lo) > 0


def _chg_fault(d: dict) -> bool:
    v = d.get(0x3201)
    return False if v is None else _bit(v, 1)


def _dis_fault(d: dict) -> bool:
    v = d.get(0x3202)
    return False if v is None else _bit(v, 1)


CHARGER_BINARY_SENSORS: list[TracerBinaryDescription] = [
    TracerBinaryDescription(
        key="running", name="Running",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_pv_running,
    ),
    TracerBinaryDescription(
        key="fault", name="Fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: _chg_fault(d) or _dis_fault(d),
    ),
]


def build_charger_bit_sensors() -> list[TracerBitBinaryDescription]:
    """Bit-level fault sensors from 0x3201 and 0x3202."""
    return [
        # 0x3201 Charging equipment status
        TracerBitBinaryDescription(key="chg_mosfet_short",          name="Charging MOSFET Short",                register=0x3201, bit=13, device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="chg_or_antirev_mosfet_open",name="Charging or Anti-Reverse MOSFET Open", register=0x3201, bit=12, device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="antirev_mosfet_short",      name="Anti-Reverse MOSFET Short",            register=0x3201, bit=11, device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="input_over_current",        name="Input Over Current",                   register=0x3201, bit=10, device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="load_over_current",         name="Load Over Current",                    register=0x3201, bit=9,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="load_short_circuit",        name="Load Short Circuit",                   register=0x3201, bit=8,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="load_mosfet_short",         name="Load MOSFET Short",                    register=0x3201, bit=7,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="three_circuits_diseq",      name="Three Circuits Disequilibrium",        register=0x3201, bit=6,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="pv_input_short_circuit",    name="PV Input Short Circuit",               register=0x3201, bit=4,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        # 0x3202 Discharging equipment status
        TracerBitBinaryDescription(key="dis_short_circuit",         name="Discharging Short Circuit",            register=0x3202, bit=11, device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="unable_to_discharge",       name="Unable to Discharge",                  register=0x3202, bit=10, device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="unable_stop_discharge",     name="Unable to Stop Discharging",           register=0x3202, bit=9,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="output_voltage_abnormal",   name="Output Voltage Abnormal",              register=0x3202, bit=8,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="input_over_voltage",        name="Input Over Voltage",                   register=0x3202, bit=7,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="hv_side_short_circuit",     name="High Voltage Side Short Circuit",      register=0x3202, bit=6,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="boost_over_voltage",        name="Boost Over Voltage",                   register=0x3202, bit=5,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="output_over_voltage",       name="Output Over Voltage",                  register=0x3202, bit=4,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
    ]


# ---------------------------------------------------------------------------
# Inverter binary sensors  (status register 0x3202 per protocol doc V1.0)
# ---------------------------------------------------------------------------

def _inv_running(d: dict) -> bool:
    v = d.get(0x3202)
    return False if v is None else _bit(v, 0)   # D0: 1=Run, 0=Standby


def _inv_fault(d: dict) -> bool:
    v = d.get(0x3202)
    return False if v is None else _bit(v, 1)   # D1: 1=Fault


INVERTER_BINARY_SENSORS: list[TracerBinaryDescription] = [
    TracerBinaryDescription(
        key="running", name="Running",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_inv_running,
    ),
    TracerBinaryDescription(
        key="fault", name="Fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_inv_fault,
    ),
]


def build_inverter_bit_sensors() -> list[TracerBitBinaryDescription]:
    """Bit-level fault flags from inverter status register 0x3202."""
    return [
        TracerBitBinaryDescription(key="inv_short_circuit",        name="Short Circuit",                 register=0x3202, bit=11, device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="inv_unable_discharge",     name="Unable to Discharge",           register=0x3202, bit=10, device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="inv_unable_stop_dis",      name="Unable to Stop Discharging",    register=0x3202, bit=9,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="inv_output_voltage_abn",   name="Abnormal Output Voltage",       register=0x3202, bit=8,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="inv_input_over_current",   name="Input Over-Current",            register=0x3202, bit=7,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="inv_hv_short_circuit",     name="High Voltage Side Short",       register=0x3202, bit=6,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
        TracerBitBinaryDescription(key="inv_output_fail",          name="Output Fail",                   register=0x3202, bit=5,  device_class=BinarySensorDeviceClass.PROBLEM, entity_category=EntityCategory.DIAGNOSTIC),
    ]


# ---------------------------------------------------------------------------
# Entity base
# ---------------------------------------------------------------------------

def _device_name(entry: ConfigEntry) -> str:
    dt = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)
    kind = "Inverter" if dt == DEVICE_TYPE_INVERTER else "Tracer"
    return f"Epever {kind} - {entry.data[CONF_LOCATION]}"


def _device_model(entry: ConfigEntry) -> str:
    dt = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)
    return "IPower IP5000-42-Plus" if dt == DEVICE_TYPE_INVERTER else "Tracer AN (5420AN/8420AN)"


class _EntityBase(CoordinatorEntity[TracerCoordinator]):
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
# Concrete entity classes
# ---------------------------------------------------------------------------

class TracerBinarySensor(_EntityBase, BinarySensorEntity):
    entity_description: TracerBinaryDescription

    def __init__(self, coordinator, entry, desc: TracerBinaryDescription) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = desc
        self._attr_name = f"{self._loc} {desc.name}"
        self._attr_unique_id = f"{self._loc}_{self._uid}_{desc.key}"

    @property
    def is_on(self) -> bool:
        return self.entity_description.value_fn(self.coordinator.data or {})


class TracerBitBinarySensor(_EntityBase, BinarySensorEntity):
    entity_description: TracerBitBinaryDescription

    def __init__(self, coordinator, entry, desc: TracerBitBinaryDescription) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = desc
        self._attr_name = f"{self._loc} {desc.name}"
        self._attr_unique_id = f"{self._loc}_{self._uid}_{desc.key}"

    @property
    def is_on(self) -> bool | None:
        reg = _get_u16(self.coordinator.data, self.entity_description.register)
        if reg is None:
            return None
        return _bit(reg, self.entity_description.bit)


# ---------------------------------------------------------------------------
# Special inverter over-temperature sensor (read from discrete input 0x2000)
# It is stored in coordinator data as a boolean keyed by the address.
# ---------------------------------------------------------------------------

class InverterOverTempSensor(_EntityBase, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.HEAT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_name = f"{self._loc} Over Temperature"
        self._attr_unique_id = f"{self._loc}_{self._uid}_over_temp"

    @property
    def is_on(self) -> bool | None:
        val = (self.coordinator.data or {}).get(INVERTER_DISCRETE_OVER_TEMP)
        return bool(val) if val is not None else None


# ---------------------------------------------------------------------------
# Platform setup
# ---------------------------------------------------------------------------

async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: TracerCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    device_type = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)
    entities: list[BinarySensorEntity] = []

    if device_type == DEVICE_TYPE_INVERTER:
        entities.extend(TracerBinarySensor(coordinator, entry, d) for d in INVERTER_BINARY_SENSORS)
        entities.extend(TracerBitBinarySensor(coordinator, entry, d) for d in build_inverter_bit_sensors())
        entities.append(InverterOverTempSensor(coordinator, entry))
    else:
        entities.extend(TracerBinarySensor(coordinator, entry, d) for d in CHARGER_BINARY_SENSORS)
        entities.extend(TracerBitBinarySensor(coordinator, entry, d) for d in build_charger_bit_sensors())

    async_add_entities(entities)
