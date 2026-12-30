from __future__ import annotations

import logging
import re
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    DOMAIN,
    CONF_HOST, CONF_PORT, CONF_UNIT_ID, CONF_LOCATION,
    CONF_SCAN_INTERVAL, CONF_TIMEOUT, CONF_RETRIES, CONF_INTER_DELAY_MS,
    CONF_DEVICE_TYPE, CONF_CONNECT_PER_TRANSACTION,
    DEFAULT_PORT, DEFAULT_SCAN_INTERVAL, DEFAULT_TIMEOUT, DEFAULT_RETRIES, DEFAULT_INTER_DELAY_MS,
    DEFAULT_CONNECT_PER_TRANSACTION,
    DEFAULT_UNIT_ID_CHARGER, DEFAULT_UNIT_ID_INVERTER,
    DEVICE_TYPE_CHARGER, DEVICE_TYPE_INVERTER, DEVICE_TYPE_OPTIONS,
)
from .modbus import ModbusConnOpts, TracerModbusClient

_LOGGER = logging.getLogger(__name__)


def _slug_location(s: str) -> str:
    s = s.strip().lower()
    s = re.sub(r"[^a-z0-9_]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "site"


async def _test_connection(
    hass: HomeAssistant,
    host: str,
    port: int,
    unit_id: int,
    timeout: float,
    device_type: str,
) -> None:
    """Probe the device with an appropriate read for the device type.

    Charger:  read FC04 at 0x3100 (PV voltage)
    Inverter: read FC04 at 0x310C (output voltage)
    """
    opts = ModbusConnOpts(
        host=host, port=port, unit_id=unit_id,
        timeout=timeout, retries=0, inter_delay_ms=0,
    )
    client = TracerModbusClient(opts)

    if device_type == DEVICE_TYPE_INVERTER:
        def _do() -> None:
            client.connect()
            _ = client.read_input_block(0x310C, 1)
            client.close()
    else:
        def _do() -> None:
            client.connect()
            _ = client.read_input_block(0x3100, 1)
            client.close()

    await hass.async_add_executor_job(_do)


class OptionsFlowHandler(config_entries.OptionsFlow):
    """Lets the user tune polling/timing parameters on an existing entry.

    Deliberately does NOT expose host/port/unit_id/location/device_type —
    those are baked into unique_id/device identifiers (see TracerBase.device_info
    across sensor.py/binary_sensor.py/select.py/switch.py/button.py/number.py).
    Changing them here would silently orphan entities and history.  Only
    timing/robustness knobs live in this flow.
    """

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        # Do NOT assign self.config_entry here — on HA 2024.12+ it's a
        # read-only property already populated by the OptionsFlowManager.
        # Manually setting it raises AttributeError, which surfaces to the
        # frontend as "Config flow could not be loaded: 500 Internal Server
        # Error". The parameter is accepted (the framework still calls
        # async_get_options_flow(config_entry) with it) but simply unused —
        # self.config_entry is available inside async_step_init regardless.
        pass

    async def async_step_init(self, user_input=None) -> FlowResult:
        errors: dict[str, str] = {}
        current = self.config_entry.data

        if user_input is not None:
            new_data = {**self.config_entry.data, **user_input}
            self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
            # Coordinator + ModbusConnOpts are built once at entry setup from
            # entry.data — a reload is required for the new values to apply.
            await self.hass.config_entries.async_reload(self.config_entry.entry_id)
            return self.async_create_entry(title="", data={})

        schema = vol.Schema({
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=current.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): vol.All(int, vol.Range(min=2, max=3600)),
            vol.Required(
                CONF_TIMEOUT,
                default=current.get(CONF_TIMEOUT, DEFAULT_TIMEOUT),
            ): vol.All(vol.Coerce(float), vol.Range(min=0.2, max=10.0)),
            vol.Required(
                CONF_RETRIES,
                default=current.get(CONF_RETRIES, DEFAULT_RETRIES),
            ): vol.All(int, vol.Range(min=0, max=10)),
            vol.Required(
                CONF_INTER_DELAY_MS,
                default=current.get(CONF_INTER_DELAY_MS, DEFAULT_INTER_DELAY_MS),
            ): vol.All(int, vol.Range(min=0, max=2000)),
            vol.Required(
                CONF_CONNECT_PER_TRANSACTION,
                default=current.get(CONF_CONNECT_PER_TRANSACTION, DEFAULT_CONNECT_PER_TRANSACTION),
            ): cv.boolean,
        })

        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
        )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._device_type: str = DEVICE_TYPE_CHARGER

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> OptionsFlowHandler:
        return OptionsFlowHandler(config_entry)

    # ------------------------------------------------------------------
    # Step 1 — select device type
    # ------------------------------------------------------------------

    async def async_step_user(self, user_input=None) -> FlowResult:
        """Show device-type selector first."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._device_type = user_input[CONF_DEVICE_TYPE]
            return await self.async_step_connection()

        schema = vol.Schema({
            vol.Required(CONF_DEVICE_TYPE, default=DEVICE_TYPE_CHARGER): SelectSelector(
                SelectSelectorConfig(
                    options=DEVICE_TYPE_OPTIONS,
                    mode=SelectSelectorMode.LIST,
                    translation_key=CONF_DEVICE_TYPE,
                )
            ),
        })

        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "charger_desc": "Tracer AN series (5420AN, 8420AN) — MPPT solar charge controller (default unit ID: 1)",
                "inverter_desc": "IPower IP/IP-Plus/NP series (IP5000-42-Plus) — pure-sine inverter (default unit ID: 3)",
            },
        )

    # ------------------------------------------------------------------
    # Step 2 — connection parameters
    # ------------------------------------------------------------------

    async def async_step_connection(self, user_input=None) -> FlowResult:
        errors: dict[str, str] = {}

        default_uid = (
            DEFAULT_UNIT_ID_INVERTER
            if self._device_type == DEVICE_TYPE_INVERTER
            else DEFAULT_UNIT_ID_CHARGER
        )
        defaults = user_input or {}

        if user_input is not None:
            host     = user_input[CONF_HOST]
            port     = int(user_input[CONF_PORT])
            unit_id  = int(user_input[CONF_UNIT_ID])
            location = _slug_location(user_input[CONF_LOCATION])

            await self.async_set_unique_id(f"{host}:{port}:{unit_id}")
            self._abort_if_unique_id_configured()

            try:
                await _test_connection(
                    self.hass, host, port, unit_id,
                    float(user_input[CONF_TIMEOUT]),
                    self._device_type,
                )
            except Exception:
                _LOGGER.exception(
                    "Config flow connection test failed type=%s host=%s port=%s unit=%s",
                    self._device_type, host, port, unit_id,
                )
                errors["base"] = "cannot_connect"
            else:
                type_label = "Inverter" if self._device_type == DEVICE_TYPE_INVERTER else "Tracer"
                data = {
                    CONF_DEVICE_TYPE:    self._device_type,
                    CONF_HOST:           host,
                    CONF_PORT:           port,
                    CONF_UNIT_ID:        unit_id,
                    CONF_LOCATION:       user_input[CONF_LOCATION],
                    CONF_SCAN_INTERVAL:  int(user_input[CONF_SCAN_INTERVAL]),
                    CONF_TIMEOUT:        float(user_input[CONF_TIMEOUT]),
                    CONF_RETRIES:        int(user_input[CONF_RETRIES]),
                    CONF_INTER_DELAY_MS: int(user_input[CONF_INTER_DELAY_MS]),
                    CONF_CONNECT_PER_TRANSACTION: bool(user_input[CONF_CONNECT_PER_TRANSACTION]),
                }
                title = f"Epever {type_label} - {location}"
                return self.async_create_entry(title=title, data=data)

        schema = vol.Schema({
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): cv.string,
            vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): cv.port,
            vol.Required(CONF_UNIT_ID, default=defaults.get(CONF_UNIT_ID, default_uid)): NumberSelector(
                NumberSelectorConfig(min=1, max=247, step=1, mode=NumberSelectorMode.BOX)
            ),
            vol.Required(CONF_LOCATION, default=defaults.get(CONF_LOCATION, "Garden")): cv.string,
            vol.Required(CONF_SCAN_INTERVAL, default=defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)): vol.All(int, vol.Range(min=2, max=3600)),
            vol.Required(CONF_TIMEOUT, default=defaults.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)): vol.All(vol.Coerce(float), vol.Range(min=0.2, max=10.0)),
            vol.Required(CONF_RETRIES, default=defaults.get(CONF_RETRIES, DEFAULT_RETRIES)): vol.All(int, vol.Range(min=0, max=10)),
            vol.Required(CONF_INTER_DELAY_MS, default=defaults.get(CONF_INTER_DELAY_MS, DEFAULT_INTER_DELAY_MS)): vol.All(int, vol.Range(min=0, max=2000)),
            vol.Required(CONF_CONNECT_PER_TRANSACTION, default=defaults.get(CONF_CONNECT_PER_TRANSACTION, DEFAULT_CONNECT_PER_TRANSACTION)): cv.boolean,
        })

        return self.async_show_form(
            step_id="connection",
            data_schema=schema,
            errors=errors,
            description_placeholders={"device_type": self._device_type},
        )
