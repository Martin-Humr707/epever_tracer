from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN, CONF_LOCATION, CONF_UNIT_ID, CONF_WRITE_ENABLED, CONF_DEVICE_TYPE,
    DEVICE_TYPE_CHARGER, DEVICE_TYPE_INVERTER,
    CHARGER_COIL_CHARGING_ON_OFF, CHARGER_COIL_OUTPUT_MODE, CHARGER_COIL_LOAD_MANUAL,
    CHARGER_COIL_RESTORE_DEFAULTS, CHARGER_COIL_CLEAR_ENERGY,
    CHARGER_COIL_KEY_CHARGING, CHARGER_COIL_KEY_OUT_MODE, CHARGER_COIL_KEY_LOAD_MAN,
    INVERTER_COIL_ON_OFF, INVERTER_COIL_LOCAL_REMOTE,
)
from .coordinator import TracerCoordinator, COIL_KEY_REMOTE, COIL_KEY_ON_OFF


def _device_name(entry: ConfigEntry) -> str:
    dt = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)
    kind = "Inverter" if dt == DEVICE_TYPE_INVERTER else "Tracer"
    return f"Epever {kind} - {entry.data[CONF_LOCATION]}"


def _device_model(entry: ConfigEntry) -> str:
    dt = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)
    return "IPower IP5000-42-Plus" if dt == DEVICE_TYPE_INVERTER else "Tracer AN (5420AN/8420AN)"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: TracerCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    device_type = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)

    entities: list[SwitchEntity] = [
        TracerWriteEnableSwitch(hass, coordinator, entry),
    ]

    if device_type == DEVICE_TYPE_INVERTER:
        entities.append(InverterRemoteSwitch(coordinator, entry))
        entities.append(InverterOnOffSwitch(coordinator, entry))
    else:
        # Charger — persistent state coil switches
        entities.append(ChargerChargingOnOffSwitch(coordinator, entry))
        entities.append(ChargerOutputModeSwitch(coordinator, entry))
        entities.append(ChargerLoadManualSwitch(coordinator, entry))
        # Charger — momentary trigger coil switches
        entities.append(ChargerRestoreDefaultsSwitch(coordinator, entry))
        entities.append(ChargerClearEnergySwitch(coordinator, entry))

    async_add_entities(entities)


# ---------------------------------------------------------------------------
# Write-enable safety switch (both device types)
# ---------------------------------------------------------------------------

class TracerWriteEnableSwitch(SwitchEntity):
    """Global per-device safety gate for any Modbus writes."""

    _attr_has_entity_name = True
    _attr_name = "Write enabled"
    _attr_icon = "mdi:shield-lock"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hass: HomeAssistant, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self._entry = entry
        self._loc = entry.data[CONF_LOCATION]
        self._uid = int(entry.data[CONF_UNIT_ID])
        self._attr_unique_id = f"{self._loc}_{self._uid}_write_enabled"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._loc}_{self._uid}")},
            name=_device_name(self._entry),
            manufacturer="Epever",
            model=_device_model(self._entry),
        )

    @property
    def is_on(self) -> bool:
        return bool(self.hass.data[DOMAIN][self._entry.entry_id].get(CONF_WRITE_ENABLED, False))

    async def async_turn_on(self, **kwargs) -> None:
        self.coordinator.set_write_enabled(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        self.coordinator.set_write_enabled(False)
        self.async_write_ha_state()


# ---------------------------------------------------------------------------
# Inverter coil switches (CoordinatorEntity so they refresh with polled data)
# ---------------------------------------------------------------------------

class _InverterCoilSwitch(CoordinatorEntity[TracerCoordinator], SwitchEntity):
    """Base for inverter coil switches."""

    _coil_address: int
    _coil_data_key: str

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

    @property
    def is_on(self) -> bool | None:
        val = (self.coordinator.data or {}).get(self._coil_data_key)
        return bool(val) if val is not None else None

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_write_coil(self._coil_address, True)

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_write_coil(self._coil_address, False)


class InverterRemoteSwitch(_InverterCoilSwitch):
    """Local (off) / Remote (on) control mode.

    Must be ON (remote) before InverterOnOffSwitch has any effect.
    """
    _coil_address = INVERTER_COIL_LOCAL_REMOTE
    _coil_data_key = COIL_KEY_REMOTE
    _attr_icon = "mdi:remote"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._loc}_{self._uid}_remote_control"
        self._attr_name = f"{self._loc} Remote Control"
        self._attr_has_entity_name = False


class InverterOnOffSwitch(_InverterCoilSwitch):
    """Inverter output ON (on) / OFF (off).

    Only takes effect when Remote Control switch is ON.
    """
    _coil_address = INVERTER_COIL_ON_OFF
    _coil_data_key = COIL_KEY_ON_OFF
    _attr_icon = "mdi:power"

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._loc}_{self._uid}_inverter_output"
        self._attr_name = f"{self._loc} Inverter Output"
        self._attr_has_entity_name = False


# ---------------------------------------------------------------------------
# Charger coil switches
# ---------------------------------------------------------------------------

class _ChargerCoilSwitch(CoordinatorEntity[TracerCoordinator], SwitchEntity):
    """Base for charger coil switches that have persistent on/off state."""

    _coil_address: int
    _coil_data_key: str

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

    @property
    def is_on(self) -> bool | None:
        val = (self.coordinator.data or {}).get(self._coil_data_key)
        return bool(val) if val is not None else None

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_write_charger_coil(self._coil_address, True)

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_write_charger_coil(self._coil_address, False)


class ChargerChargingOnOffSwitch(_ChargerCoilSwitch):
    """Enable / disable the charging device (coil H1, address 0x00)."""
    _coil_address = CHARGER_COIL_CHARGING_ON_OFF
    _coil_data_key = CHARGER_COIL_KEY_CHARGING
    _attr_icon = "mdi:solar-power"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._loc}_{self._uid}_charging_on_off"
        self._attr_name = f"{self._loc} Charging Device"
        self._attr_has_entity_name = False


class ChargerOutputModeSwitch(_ChargerCoilSwitch):
    """Output control: auto (off) / manual (on) — coil H2, address 0x01."""
    _coil_address = CHARGER_COIL_OUTPUT_MODE
    _coil_data_key = CHARGER_COIL_KEY_OUT_MODE
    _attr_icon = "mdi:cog"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._loc}_{self._uid}_output_mode_manual"
        self._attr_name = f"{self._loc} Output Manual Mode"
        self._attr_has_entity_name = False


class ChargerLoadManualSwitch(_ChargerCoilSwitch):
    """Load output: off (off) / on (on) in manual mode — coil H3, address 0x02."""
    _coil_address = CHARGER_COIL_LOAD_MANUAL
    _coil_data_key = CHARGER_COIL_KEY_LOAD_MAN
    _attr_icon = "mdi:power-socket"

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._loc}_{self._uid}_load_manual_on"
        self._attr_name = f"{self._loc} Load Manual On"
        self._attr_has_entity_name = False


# ---------------------------------------------------------------------------
# Charger momentary trigger switches (Return to Default / Clear Energy)
# These auto-reset to OFF after triggering — the device resets the coil itself.
# ---------------------------------------------------------------------------

class _ChargerTriggerSwitch(CoordinatorEntity[TracerCoordinator], SwitchEntity):
    """Momentary trigger coil — turns on to fire action, shows OFF at rest."""

    _coil_address: int

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._loc = entry.data[CONF_LOCATION]
        self._uid = int(entry.data[CONF_UNIT_ID])
        self._triggered = False  # local ephemeral state

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._loc}_{self._uid}")},
            name=_device_name(self._entry),
            manufacturer="Epever",
            model=_device_model(self._entry),
        )

    @property
    def is_on(self) -> bool:
        # Always reports OFF — trigger coils self-reset on the device
        return False

    async def async_turn_on(self, **kwargs) -> None:
        """Fire the trigger."""
        await self.coordinator.async_write_charger_coil(self._coil_address, True)

    async def async_turn_off(self, **kwargs) -> None:
        """No-op — coil is already reset by device after trigger."""


class ChargerRestoreDefaultsSwitch(_ChargerTriggerSwitch):
    """Restore system defaults — coil H20, address 0x0D.

    Cloud UI: Basic Parameter Settings → Return To Default.
    """
    _coil_address = CHARGER_COIL_RESTORE_DEFAULTS
    _attr_icon = "mdi:restore"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._loc}_{self._uid}_restore_defaults"
        self._attr_name = f"{self._loc} Return To Default"
        self._attr_has_entity_name = False


class ChargerClearEnergySwitch(_ChargerTriggerSwitch):
    """Clear accumulated energy statistics — coil H21, address 0x0E.

    Cloud UI: Basic Parameter Settings → Clear Accumulated Energy.
    """
    _coil_address = CHARGER_COIL_CLEAR_ENERGY
    _attr_icon = "mdi:counter"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: TracerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._loc}_{self._uid}_clear_energy"
        self._attr_name = f"{self._loc} Clear Accumulated Energy"
        self._attr_has_entity_name = False
