from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN, CONF_LOCATION, CONF_UNIT_ID, CONF_DEVICE_TYPE,
    DEVICE_TYPE_CHARGER, DEVICE_TYPE_INVERTER,
    CHARGING_MODE_MAP,
    BAT_VOLT_STATUS_MAP, BAT_TEMP_STATUS_MAP,
    INPUT_VOLTAGE_STATUS_MAP, DISCHARGE_INPUT_VOLTAGE_STATUS_MAP, OUTPUT_POWER_MAP,
    INVERTER_INPUT_VOLTAGE_STATUS_MAP, INVERTER_OUTPUT_POWER_MAP,
)
from .coordinator import TracerCoordinator


# ---------------------------------------------------------------------------
# Integer helpers
# ---------------------------------------------------------------------------

def u16(data: dict, addr: int) -> int | None:
    v = data.get(addr)
    return int(v) if v is not None else None


def s32_from_u16lh(low: int, high: int) -> int:
    val = (high << 16) | low
    if val & 0x80000000:
        val -= 0x100000000
    return val


def u32_from_u16lh(low: int, high: int) -> int:
    return (high << 16) | low


# ---------------------------------------------------------------------------
# Sensor description
# ---------------------------------------------------------------------------

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class TracerSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict], Optional[float] | str]
    min_value: float | None = None
    max_value: float | None = None
    max_delta: float | None = None
    non_decreasing: bool = False
    hold_last_updates: int = 2
    # Po kolika po sobě jdoucích MĚKKÝCH zamítnutích (max_delta / non_decreasing /
    # generický spike filtr) přijmout hodnotu jako novou baseline.
    # Při scan_interval=10 s je 20 cyklů ≈ 3,5 min — dost dlouho na odfiltrování
    # krátkých spiků, dost krátko na to, aby se senzor sám zotavil z otrávené
    # baseline místo trvalého "Unknown".
    rebaseline_after: int = 20


# ---------------------------------------------------------------------------
# Calculation helpers
# ---------------------------------------------------------------------------

def _u16_div(d: dict, addr: int, div: float) -> float | None:
    v = u16(d, addr)
    return None if v is None else v / div


def _s16_div(d: dict, addr: int, div: float) -> float | None:
    """Read a register as signed 16-bit, then divide. Use for temperature registers."""
    v = u16(d, addr)
    if v is None:
        return None
    if v > 0x7FFF:
        v = v - 0x10000
    return v / div


def _u32_div(d: dict, low_addr: int, high_addr: int, div: float) -> float | None:
    lo = u16(d, low_addr)
    hi = u16(d, high_addr)
    if lo is None or hi is None:
        return None
    return u32_from_u16lh(lo, hi) / div


def _s32_div(d: dict, low_addr: int, high_addr: int, div: float) -> float | None:
    lo = u16(d, low_addr)
    hi = u16(d, high_addr)
    if lo is None or hi is None:
        return None
    return s32_from_u16lh(lo, hi) / div


# ---------------------------------------------------------------------------
# Charger status text helpers  (diagnostic string sensors)
# ---------------------------------------------------------------------------

def _charging_fault_flags(v: int) -> list[str]:
    flags = []
    if (v >> 13) & 1: flags.append("chg_mosfet_short")
    if (v >> 12) & 1: flags.append("chg_or_antirev_mosfet_open")
    if (v >> 11) & 1: flags.append("antirev_mosfet_short")
    if (v >> 10) & 1: flags.append("input_over_current")
    if (v >>  9) & 1: flags.append("load_over_current")
    if (v >>  8) & 1: flags.append("load_short_circuit")
    if (v >>  7) & 1: flags.append("load_mosfet_short")
    if (v >>  6) & 1: flags.append("three_circuits_disequilibrium")
    if (v >>  4) & 1: flags.append("pv_input_short_circuit")
    return flags


def _discharging_fault_flags(v: int) -> list[str]:
    flags = []
    if (v >> 11) & 1: flags.append("short_circuit")
    if (v >> 10) & 1: flags.append("unable_to_discharge")
    if (v >>  9) & 1: flags.append("unable_to_stop_discharging")
    if (v >>  8) & 1: flags.append("output_voltage_abnormal")
    if (v >>  7) & 1: flags.append("input_over_voltage")
    if (v >>  6) & 1: flags.append("hv_side_short_circuit")
    if (v >>  5) & 1: flags.append("boost_over_voltage")
    if (v >>  4) & 1: flags.append("output_over_voltage")
    return flags


def _battery_status_text(d: dict) -> str:
    v = u16(d, 0x3200) or 0
    return (
        f"rated_voltage={'wrong' if (v >> 15) & 1 else 'ok'}, "
        f"inner_resistance={'abnormal' if (v >> 8) & 1 else 'ok'}, "
        f"temp={BAT_TEMP_STATUS_MAP.get((v >> 4) & 0xF, str((v >> 4) & 0xF))}, "
        f"voltage={BAT_VOLT_STATUS_MAP.get(v & 0xF, str(v & 0xF))}"
    )


def _charging_status_text(d: dict) -> str:
    v = u16(d, 0x3201) or 0
    flags_txt = ",".join(_charging_fault_flags(v)) or "none"
    return (
        f"input={INPUT_VOLTAGE_STATUS_MAP.get((v >> 14) & 0x3, str((v >> 14) & 0x3))}, "
        f"charge={CHARGING_MODE_MAP.get((v >> 2) & 0x3, 'unknown')}, "
        f"fault={bool((v >> 1) & 1)}, running={bool(v & 1)}, "
        f"flags={flags_txt}"
    )


def _discharging_status_text(d: dict) -> str:
    v = u16(d, 0x3202) or 0
    flags_txt = ",".join(_discharging_fault_flags(v)) or "none"
    return (
        f"input_v={DISCHARGE_INPUT_VOLTAGE_STATUS_MAP.get((v >> 14) & 0x3, str((v >> 14) & 0x3))}, "
        f"output_power={OUTPUT_POWER_MAP.get((v >> 12) & 0x3, str((v >> 12) & 0x3))}, "
        f"fault={bool((v >> 1) & 1)}, running={bool(v & 1)}, "
        f"flags={flags_txt}"
    )


# ---------------------------------------------------------------------------
# Inverter status text helper
# ---------------------------------------------------------------------------

def _inverter_status_text(d: dict) -> str:
    v = u16(d, 0x3202) or 0
    input_v = INVERTER_INPUT_VOLTAGE_STATUS_MAP.get((v >> 14) & 0x3, str((v >> 14) & 0x3))
    out_p   = INVERTER_OUTPUT_POWER_MAP.get((v >> 12) & 0x3, str((v >> 12) & 0x3))
    faults: list[str] = []
    if (v >> 11) & 1: faults.append("short_circuit")
    if (v >> 10) & 1: faults.append("unable_to_discharge")
    if (v >>  9) & 1: faults.append("unable_to_stop_discharging")
    if (v >>  8) & 1: faults.append("abnormal_output_voltage")
    if (v >>  7) & 1: faults.append("input_over_current")
    if (v >>  6) & 1: faults.append("hv_short_circuit")
    if (v >>  5) & 1: faults.append("output_fail")
    return (
        f"input_v={input_v}, output_power={out_p}, "
        f"fault={bool((v >> 1) & 1)}, running={bool(v & 1)}, "
        f"flags={','.join(faults) or 'none'}"
    )


# ---------------------------------------------------------------------------
# Charger sensor list  (Tracer 5420AN / 8420AN — B-Series V2.3 complete)
# ---------------------------------------------------------------------------

def build_charger_sensors() -> list[TracerSensorDescription]:
    return [

        # ── Rated data (diagnostic, read once) ─────────────────────────────
        TracerSensorDescription(
            key="pv_rated_voltage", name="PV Rated Voltage",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x3000, 100.0),
        ),
        TracerSensorDescription(
            key="pv_rated_current", name="PV Rated Current",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x3001, 100.0),
        ),
        TracerSensorDescription(
            key="pv_rated_power", name="PV Rated Power",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="W", device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
            value_fn=lambda d: _u32_div(d, 0x3002, 0x3003, 100.0),
        ),
        TracerSensorDescription(
            key="battery_rated_voltage_reported", name="Battery Rated Voltage (Reported)",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x3004, 100.0),
        ),
        TracerSensorDescription(
            key="battery_rated_current", name="Battery Rated Current",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x3005, 100.0),
        ),
        TracerSensorDescription(
            key="battery_rated_power", name="Battery Rated Power",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="W", device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
            value_fn=lambda d: _u32_div(d, 0x3006, 0x3007, 100.0),
        ),
        TracerSensorDescription(
            key="rated_load_current", name="Rated Load Current",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x300E, 100.0),
        ),

        # ── Real-time PV (solar array input) ───────────────────────────────
        TracerSensorDescription(
            key="pv_voltage", name="PV Voltage",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            # 8420AN jede do 190 V a MPPT sweep umí mezi dvěma polly legitimně
            # skočit z Vmp na Voc — max_delta=60 bylo příliš utažené.
            suggested_display_precision=2, min_value=0, max_value=260, max_delta=200,
            value_fn=lambda d: _u16_div(d, 0x3100, 100.0),
        ),
        TracerSensorDescription(
            key="pv_current", name="PV Current",
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=120, max_delta=40,
            value_fn=lambda d: _u16_div(d, 0x3101, 100.0),
        ),
        TracerSensorDescription(
            key="pv_power", name="PV Power",
            native_unit_of_measurement="W", device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=0, max_value=10000, max_delta=3000,
            value_fn=lambda d: _u32_div(d, 0x3102, 0x3103, 100.0),
        ),

        # ── Real-time battery charging (output of charger) ─────────────────
        # 0x3104 / 0x3105 are in the B-Series spec real-time section but were
        # absent from the original code — added here.
        TracerSensorDescription(
            key="battery_charging_voltage", name="Battery Charging Voltage",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=70, max_delta=5,
            value_fn=lambda d: _u16_div(d, 0x3104, 100.0),
        ),
        TracerSensorDescription(
            key="battery_charging_current", name="Battery Charging Current",
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=120, max_delta=40,
            value_fn=lambda d: _u16_div(d, 0x3105, 100.0),
        ),
        TracerSensorDescription(
            key="battery_charging_power", name="Battery Charging Power",
            native_unit_of_measurement="W", device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=0, max_value=10000, max_delta=3000,
            value_fn=lambda d: _u32_div(d, 0x3106, 0x3107, 100.0),
        ),

        # ── Real-time load (discharging output) ────────────────────────────
        TracerSensorDescription(
            key="load_voltage", name="Load Voltage",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=70, max_delta=5,
            value_fn=lambda d: _u16_div(d, 0x310C, 100.0),
        ),
        TracerSensorDescription(
            key="load_current", name="Load Current",
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=120, max_delta=40,
            value_fn=lambda d: _u16_div(d, 0x310D, 100.0),
        ),
        TracerSensorDescription(
            key="load_power", name="Load Power",
            native_unit_of_measurement="W", device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=0, max_value=10000, max_delta=3000,
            value_fn=lambda d: _u32_div(d, 0x310E, 0x310F, 100.0),
        ),

        # ── Temperatures ────────────────────────────────────────────────────
        TracerSensorDescription(
            key="battery_temp", name="Battery Temperature",
            native_unit_of_measurement="°C", device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=-40, max_value=120, max_delta=20,
            value_fn=lambda d: _s16_div(d, 0x3110, 100.0),
        ),
        TracerSensorDescription(
            key="device_temp", name="Device Temperature",
            native_unit_of_measurement="°C", device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=-40, max_value=120, max_delta=20,
            value_fn=lambda d: _s16_div(d, 0x3111, 100.0),
        ),

        # ── Battery SOC + remote temp + real rated voltage ──────────────────
        TracerSensorDescription(
            key="battery_soc", name="Battery SOC",
            native_unit_of_measurement="%", device_class=SensorDeviceClass.BATTERY,
            state_class=SensorStateClass.MEASUREMENT,
            min_value=0, max_value=100,
            # No max_delta — SOC can legitimately jump (midnight reset to 0, or fast discharge).
            # hold_last_updates=5 keeps last known value for 5 poll cycles (~50 s default)
            # before reporting Unknown, avoiding spurious dropouts from TCP timeouts.
            hold_last_updates=5,
            value_fn=lambda d: float(u16(d, 0x311A)) if u16(d, 0x311A) is not None else None,
        ),
        # 0x311B — remote battery temperature (external sensor, present in V2.3 spec)
        TracerSensorDescription(
            key="remote_battery_temp", name="Remote Battery Temperature",
            native_unit_of_measurement="°C", device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=-40, max_value=120, max_delta=20,
            value_fn=lambda d: _s16_div(d, 0x311B, 100.0),
        ),
        # 0x311D — current system rated voltage (1200=12V, 2400=24V, etc.)
        TracerSensorDescription(
            key="battery_real_rated_voltage", name="Battery Real Rated Voltage",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=0, min_value=0, max_value=60, max_delta=60,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: _u16_div(d, 0x311D, 100.0),
        ),

        # ── Battery V/I (statistical block, 0x331A..0x331C) ────────────────
        TracerSensorDescription(
            key="battery_voltage", name="Battery Voltage",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=70, max_delta=5,
            value_fn=lambda d: _u16_div(d, 0x331A, 100.0),
        ),
        # 0x331B / 0x331C — signed 32-bit net battery current
        TracerSensorDescription(
            key="battery_current", name="Battery Current",
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=-200, max_value=200, max_delta=120,
            value_fn=lambda d: _s32_div(d, 0x331B, 0x331C, 100.0),
        ),

        # ── Daily min/max statistics ────────────────────────────────────────
        # 0x3300 / 0x3301 — PV voltage max/min today (in original spec but missing before)
        TracerSensorDescription(
            key="pv_voltage_max_today", name="PV Voltage Max Today",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=260, max_delta=260,
            value_fn=lambda d: _u16_div(d, 0x3300, 100.0),
        ),
        TracerSensorDescription(
            key="pv_voltage_min_today", name="PV Voltage Min Today",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=260, max_delta=260,
            value_fn=lambda d: _u16_div(d, 0x3301, 100.0),
        ),
        TracerSensorDescription(
            key="battery_voltage_max_today", name="Battery Voltage Max Today",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=70, max_delta=70,
            value_fn=lambda d: _u16_div(d, 0x3302, 100.0),
        ),
        TracerSensorDescription(
            key="battery_voltage_min_today", name="Battery Voltage Min Today",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=70, max_delta=70,
            value_fn=lambda d: _u16_div(d, 0x3303, 100.0),
        ),

        # ── Energy counters ─────────────────────────────────────────────────
        # NOTE on state_class:
        #   today/month/year counters are reset by the device RTC at midnight /
        #   month-end / year-end.  They are NOT monotonically increasing across
        #   that boundary → MEASUREMENT is correct.  Using TOTAL_INCREASING here
        #   would cause HA's Energy dashboard to misinterpret the daily reset as
        #   a meter rollover and produce incorrect totals.
        #
        #   Only the lifetime *_total sensors are truly non-decreasing and should
        #   use TOTAL_INCREASING so HA can track them in the Energy dashboard.
        TracerSensorDescription(
            key="load_energy_today", name="Load Energy Today",
            native_unit_of_measurement="kWh", device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=5000, max_delta=100,
            value_fn=lambda d: _u32_div(d, 0x3304, 0x3305, 100.0),
        ),
        TracerSensorDescription(
            key="load_energy_month", name="Load Energy Month",
            native_unit_of_measurement="kWh", device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=50000, max_delta=1000,
            value_fn=lambda d: _u32_div(d, 0x3306, 0x3307, 100.0),
        ),
        TracerSensorDescription(
            key="load_energy_year", name="Load Energy Year",
            native_unit_of_measurement="kWh", device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=500000, max_delta=5000,
            value_fn=lambda d: _u32_div(d, 0x3308, 0x3309, 100.0),
        ),
        TracerSensorDescription(
            key="load_energy_total", name="Load Energy Total",
            native_unit_of_measurement="kWh", device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
            suggested_display_precision=2, min_value=0, max_value=10_000_000, max_delta=10000,
            non_decreasing=True,
            value_fn=lambda d: _u32_div(d, 0x330A, 0x330B, 100.0),
        ),
        TracerSensorDescription(
            key="generated_today", name="Generated Energy Today",
            native_unit_of_measurement="kWh", device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=5000, max_delta=100,
            value_fn=lambda d: _u32_div(d, 0x330C, 0x330D, 100.0),
        ),
        TracerSensorDescription(
            key="generated_month", name="Generated Energy Month",
            native_unit_of_measurement="kWh", device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=50000, max_delta=1000,
            value_fn=lambda d: _u32_div(d, 0x330E, 0x330F, 100.0),
        ),
        TracerSensorDescription(
            key="generated_year", name="Generated Energy Year",
            native_unit_of_measurement="kWh", device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=500000, max_delta=5000,
            value_fn=lambda d: _u32_div(d, 0x3310, 0x3311, 100.0),
        ),
        TracerSensorDescription(
            key="generated_total", name="Generated Energy Total",
            native_unit_of_measurement="kWh", device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
            suggested_display_precision=2, min_value=0, max_value=10_000_000, max_delta=10000,
            non_decreasing=True,
            value_fn=lambda d: _u32_div(d, 0x3312, 0x3313, 100.0),
        ),

        # ── Charging mode / status (derived from 0x3201 D3:D2) ─────────────
        # Named "Charging Status" to match cloud UI label
        TracerSensorDescription(
            key="charging_status", name="Charging Status",
            value_fn=lambda d: CHARGING_MODE_MAP.get((int(d.get(0x3201, 0)) >> 2) & 0x3, "unknown"),
        ),

        # ── Dedicated alarm / status text sensors (cloud UI equivalents) ───
        # "Battery Voltage Alarm" — cloud Battery Information tab
        TracerSensorDescription(
            key="battery_voltage_alarm", name="Battery Voltage Alarm",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: BAT_VOLT_STATUS_MAP.get(
                int(d.get(0x3200, 0)) & 0xF, str(int(d.get(0x3200, 0)) & 0xF)
            ),
        ),
        # "Battery Temperature Alarm" — cloud Battery Information tab
        TracerSensorDescription(
            key="battery_temperature_alarm", name="Battery Temperature Alarm",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: BAT_TEMP_STATUS_MAP.get(
                (int(d.get(0x3200, 0)) >> 4) & 0xF,
                str((int(d.get(0x3200, 0)) >> 4) & 0xF),
            ),
        ),
        # "Input Voltage Status" — cloud Device Information tab (PV input side)
        TracerSensorDescription(
            key="input_voltage_status", name="Input Voltage Status",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: INPUT_VOLTAGE_STATUS_MAP.get(
                (int(d.get(0x3201, 0)) >> 14) & 0x3,
                str((int(d.get(0x3201, 0)) >> 14) & 0x3),
            ),
        ),
        # "System Voltage Status" — cloud Device Information tab (battery/discharge side)
        TracerSensorDescription(
            key="system_voltage_status", name="System Voltage Status",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: DISCHARGE_INPUT_VOLTAGE_STATUS_MAP.get(
                (int(d.get(0x3202, 0)) >> 14) & 0x3,
                str((int(d.get(0x3202, 0)) >> 14) & 0x3),
            ),
        ),
        # "Device Fault" — cloud Device Information tab (0x3201 D1)
        TracerSensorDescription(
            key="device_fault", name="Device Fault",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: "fault" if ((int(d.get(0x3201, 0)) >> 1) & 1) else "normal",
        ),

        # ── Status text sensors (diagnostic) ───────────────────────────────
        TracerSensorDescription(
            key="battery_status", name="Battery Status",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=_battery_status_text,
        ),
        TracerSensorDescription(
            key="battery_status_raw", name="Battery Status Raw",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: int(u16(d, 0x3200) or 0),
        ),
        TracerSensorDescription(
            key="charging_equipment_status", name="Charging Equipment Status",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=_charging_status_text,
        ),
        TracerSensorDescription(
            key="charging_equipment_status_raw", name="Charging Equipment Status Raw",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: int(u16(d, 0x3201) or 0),
        ),
        TracerSensorDescription(
            key="discharging_equipment_status", name="Discharging Equipment Status",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=_discharging_status_text,
        ),
        TracerSensorDescription(
            key="discharging_equipment_status_raw", name="Discharging Equipment Status Raw",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: int(u16(d, 0x3202) or 0),
        ),

        # ── Holding register readbacks — battery parameter thresholds ───────
        # Displayed as diagnostic sensors; write via number entities.
        TracerSensorDescription(
            key="high_voltage_disconnect", name="High Voltage Disconnect",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9003, 100.0),
        ),
        TracerSensorDescription(
            key="charging_limit_voltage", name="Charging Limit Voltage",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9004, 100.0),
        ),
        TracerSensorDescription(
            key="over_voltage_reconnect", name="Over Voltage Reconnect",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9005, 100.0),
        ),
        TracerSensorDescription(
            key="equalization_voltage", name="Equalization Voltage",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9006, 100.0),
        ),
        TracerSensorDescription(
            key="boost_voltage", name="Boost Voltage",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9007, 100.0),
        ),
        TracerSensorDescription(
            key="float_voltage", name="Float Voltage",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9008, 100.0),
        ),
        TracerSensorDescription(
            key="boost_reconnect_voltage", name="Boost Reconnect Voltage",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9009, 100.0),
        ),
        TracerSensorDescription(
            key="low_voltage_reconnect", name="Low Voltage Reconnect",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x900A, 100.0),
        ),
        TracerSensorDescription(
            key="under_voltage_recover", name="Under Voltage Recover",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x900B, 100.0),
        ),
        TracerSensorDescription(
            key="under_voltage_warning", name="Under Voltage Warning",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x900C, 100.0),
        ),
        TracerSensorDescription(
            key="low_voltage_disconnect", name="Low Voltage Disconnect",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x900D, 100.0),
        ),
        TracerSensorDescription(
            key="discharging_limit_voltage", name="Discharging Limit Voltage",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x900E, 100.0),
        ),
        TracerSensorDescription(
            key="battery_capacity_ah", name="Battery Capacity",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="Ah",
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=0,
            value_fn=lambda d: float(u16(d, 0x9001)) if u16(d, 0x9001) is not None else None,
        ),
        # ── Extended holding registers — battery temp limits (0x9017..0x9018) ──
        TracerSensorDescription(
            key="battery_temp_upper_limit", name="Battery Temperature Upper Limit",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="°C", device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
            value_fn=lambda d: _s16_div(d, 0x9017, 100.0),
        ),
        TracerSensorDescription(
            key="battery_temp_lower_limit", name="Battery Temperature Lower Limit",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="°C", device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
            value_fn=lambda d: _s16_div(d, 0x9018, 100.0),
        ),
        # ── Extended holding registers — device temp limits (0x9019..0x901A) ──
        TracerSensorDescription(
            key="device_temp_upper_limit", name="Device Temperature Upper Limit",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="°C", device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
            value_fn=lambda d: _s16_div(d, 0x9019, 100.0),
        ),
        TracerSensorDescription(
            key="device_temp_recovery", name="Device Over-Temperature Recovery",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="°C", device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
            value_fn=lambda d: _s16_div(d, 0x901A, 100.0),
        ),
        # ── Load controlling mode readback ─────────────────────────────────
        TracerSensorDescription(
            key="load_ctrl_mode", name="Load Controlling Mode",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: {0:"manual",1:"light_on_off",2:"light_on_timer",3:"time_control"}.get(
                u16(d, 0x903D), str(u16(d, 0x903D))
            ) if u16(d, 0x903D) is not None else None,
        ),
        # ── Extended holding registers — timing (0x9063, 0x906B, 0x906C) ───
        TracerSensorDescription(
            key="backlight_time", name="Backlight Time",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="s",
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=0,
            value_fn=lambda d: float(u16(d, 0x9063)) if u16(d, 0x9063) is not None else None,
        ),
        TracerSensorDescription(
            key="equalize_charging_time", name="Equalize Charging Time",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="min",
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=0,
            value_fn=lambda d: float(u16(d, 0x906B)) if u16(d, 0x906B) is not None else None,
        ),
        TracerSensorDescription(
            key="boost_charging_time", name="Boost Charging Time",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="min",
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=0,
            value_fn=lambda d: float(u16(d, 0x906C)) if u16(d, 0x906C) is not None else None,
        ),
    ]


# ---------------------------------------------------------------------------
# Inverter sensor list  (IPower IP5000-42-Plus — protocol V1.0 complete)
# ---------------------------------------------------------------------------

def build_inverter_sensors() -> list[TracerSensorDescription]:
    return [

        # ── DC input (battery side) ─────────────────────────────────────────
        TracerSensorDescription(
            key="input_voltage", name="Input Voltage",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=100, max_delta=20,
            value_fn=lambda d: _u16_div(d, 0x3108, 100.0),
        ),
        TracerSensorDescription(
            key="input_current", name="Input Current",
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=300, max_delta=80,
            value_fn=lambda d: _u16_div(d, 0x3109, 100.0),
        ),
        TracerSensorDescription(
            key="input_power", name="Input Power",
            native_unit_of_measurement="W", device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=0, max_value=8000, max_delta=3000,
            value_fn=lambda d: _u32_div(d, 0x310A, 0x310B, 100.0),
        ),

        # ── AC output ───────────────────────────────────────────────────────
        TracerSensorDescription(
            key="output_voltage", name="Output Voltage",
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=90, max_value=260, max_delta=30,
            value_fn=lambda d: _u16_div(d, 0x310C, 100.0),
        ),
        TracerSensorDescription(
            key="output_current", name="Output Current",
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2, min_value=0, max_value=100, max_delta=30,
            value_fn=lambda d: _u16_div(d, 0x310D, 100.0),
        ),
        TracerSensorDescription(
            key="output_power", name="Output Power",
            native_unit_of_measurement="W", device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=0, max_value=6000, max_delta=3000,
            value_fn=lambda d: _u32_div(d, 0x310E, 0x310F, 100.0),
        ),

        # ── Temperatures ────────────────────────────────────────────────────
        TracerSensorDescription(
            key="device_temp", name="Device Temperature",
            native_unit_of_measurement="°C", device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=-40, max_value=120, max_delta=20,
            value_fn=lambda d: _s16_div(d, 0x3111, 100.0),
        ),
        TracerSensorDescription(
            key="heatsink_temp", name="Heat Sink Temperature",
            native_unit_of_measurement="°C", device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1, min_value=-40, max_value=120, max_delta=20,
            value_fn=lambda d: _s16_div(d, 0x3112, 100.0),
        ),

        # ── Status ──────────────────────────────────────────────────────────
        TracerSensorDescription(
            key="inverter_status", name="Inverter Status",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=_inverter_status_text,
        ),
        TracerSensorDescription(
            key="inverter_status_raw", name="Inverter Status Raw",
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: int(u16(d, 0x3202) or 0),
        ),

        # ── Protection threshold readbacks (diagnostic) ─────────────────────
        # 0x902F — immediate over-discharge (read-only per protocol)
        TracerSensorDescription(
            key="inv_low_voltage_immediate", name="Low Voltage Disconnect (immediate, fixed)",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x902F, 100.0),
        ),
        # 0x9030..0x9033 — writable thresholds, shown as sensors + number entities
        TracerSensorDescription(
            key="inv_low_voltage_5s", name="Low Voltage Disconnect (5s)",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9030, 100.0),
        ),
        TracerSensorDescription(
            key="inv_low_voltage_recovery", name="Low Voltage Recovery",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9031, 100.0),
        ),
        TracerSensorDescription(
            key="inv_high_voltage_recovery", name="High Voltage Recovery",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9032, 100.0),
        ),
        TracerSensorDescription(
            key="inv_high_voltage_5s", name="High Voltage Disconnect (5s)",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9033, 100.0),
        ),
        # 0x9034..0x9036 — read-only fixed thresholds per protocol V1.0
        TracerSensorDescription(
            key="inv_high_voltage_immediate", name="High Voltage Disconnect (immediate, fixed)",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="V", device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9034, 100.0),
        ),
        TracerSensorDescription(
            key="inv_high_current_rated", name="High Input Current Rated (fixed)",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9035, 100.0),
        ),
        TracerSensorDescription(
            key="inv_high_current_recovery", name="High Input Current Recovery (fixed)",
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement="A", device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
            value_fn=lambda d: _u16_div(d, 0x9036, 100.0),
        ),
    ]


# ---------------------------------------------------------------------------
# Entity class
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


class TracerSensor(TracerBase, SensorEntity):
    entity_description: TracerSensorDescription

    def __init__(
        self,
        coordinator: TracerCoordinator,
        entry: ConfigEntry,
        desc: TracerSensorDescription,
    ) -> None:
        super().__init__(coordinator, entry)
        self.entity_description = desc
        self._last_good = None
        self._bad_reads = 0
        self._soft_rejects = 0
        self._attr_unique_id = f"{self._loc}_{self._uid}_{desc.key}"
        self._attr_name = f"{self._loc} {desc.name}"
        self._attr_has_entity_name = False
        if getattr(desc, "suggested_display_precision", None) is not None:
            self._attr_suggested_display_precision = desc.suggested_display_precision

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        desc = self.entity_description
        val = desc.value_fn(data)

        # String sensors (status text) — pass through directly
        if isinstance(val, str):
            self._last_good = val
            self._bad_reads = 0
            self._soft_rejects = 0
            return val

        if val is None:
            return self._fallback()

        if isinstance(val, (int, float)):
            # ── Tvrdé meze: fyzikálně nemožné hodnoty, nikdy nepřijímat ──
            if desc.min_value is not None and val < desc.min_value:
                return self._fallback()
            if desc.max_value is not None and val > desc.max_value:
                return self._fallback()

            # ── Měkké kontroly: závisí na _last_good, a proto mohou uváznout.
            # Když se baseline jednou rozejde s realitou, každá další hodnota
            # se zamítne a baseline se už nikdy neopraví. Proto po
            # rebaseline_after zamítnutích v řadě hodnotu přijmeme.
            soft_reject_reason = None

            if (
                desc.max_delta is not None
                and isinstance(self._last_good, (int, float))
                and abs(val - self._last_good) > desc.max_delta
            ):
                soft_reject_reason = (
                    f"delta {abs(val - self._last_good):.2f} > max_delta {desc.max_delta}"
                )
            elif (
                desc.non_decreasing
                and isinstance(self._last_good, (int, float))
                and val < self._last_good
            ):
                soft_reject_reason = f"pokles {self._last_good} -> {val} u non_decreasing"
            elif desc.max_delta is None and self._last_good is not None:
                # Generic spike filter for sensors without explicit max_delta
                if abs(val - self._last_good) > max(5 * abs(self._last_good), 1000):
                    soft_reject_reason = "genericky spike filtr"

            if soft_reject_reason is not None:
                self._soft_rejects += 1
                if self._soft_rejects < desc.rebaseline_after:
                    return self._fallback()
                # Baseline je zjevně mimo. Hodnota prošla tvrdými mezemi,
                # takže ji přijmeme jako nový výchozí bod.
                _LOGGER.warning(
                    "%s: re-baseline po %d zamitnutich (%s); posledni dobra=%s, nova=%s",
                    self._attr_name,
                    self._soft_rejects,
                    soft_reject_reason,
                    self._last_good,
                    val,
                )

        self._last_good = val
        self._bad_reads = 0
        self._soft_rejects = 0
        return val

    def _fallback(self):
        self._bad_reads += 1
        if (
            self._bad_reads <= self.entity_description.hold_last_updates
            and self._last_good is not None
        ):
            return self._last_good
        return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: TracerCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    device_type = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)

    descs = (
        build_inverter_sensors()
        if device_type == DEVICE_TYPE_INVERTER
        else build_charger_sensors()
    )
    async_add_entities([TracerSensor(coordinator, entry, d) for d in descs])
