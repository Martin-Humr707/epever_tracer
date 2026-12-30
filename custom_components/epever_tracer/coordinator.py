from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from datetime import timedelta
from typing import Dict

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_ID,
    CONF_SCAN_INTERVAL,
    CONF_TIMEOUT,
    CONF_RETRIES,
    CONF_INTER_DELAY_MS,
    CONF_WRITE_ENABLED,
    CONF_DEVICE_TYPE,
    CONF_CONNECT_PER_TRANSACTION,
    DEFAULT_CONNECT_PER_TRANSACTION,
    DEVICE_TYPE_CHARGER,
    DEVICE_TYPE_INVERTER,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DEFAULT_RETRIES,
    DEFAULT_INTER_DELAY_MS,
    CHARGER_INPUT_BLOCKS,
    CHARGER_HOLDING_BLOCKS,
    CHARGER_COIL_CHARGING_ON_OFF,
    CHARGER_COIL_OUTPUT_MODE,
    CHARGER_COIL_LOAD_MANUAL,
    CHARGER_COIL_KEY_CHARGING,
    CHARGER_COIL_KEY_OUT_MODE,
    CHARGER_COIL_KEY_LOAD_MAN,
    INVERTER_INPUT_BLOCKS,
    INVERTER_HOLDING_BLOCKS,
    BATTERY_BLOCK_BASE,
    BATTERY_BLOCK_LEN,
    BATTERY_TYPE_REGISTER,
    INVERTER_VBLOCK_BASE,
    INVERTER_VBLOCK_LEN,
    INVERTER_DISCRETE_OVER_TEMP,
)
from .modbus import ModbusConnOpts, TracerModbusClient

_LOGGER = logging.getLogger(__name__)

# Namespace keys for coil states stored in coordinator data dict
# (prefixed to avoid collision with register addresses)
COIL_KEY_REMOTE  = "coil_remote"   # 0x11
COIL_KEY_ON_OFF  = "coil_on_off"   # 0x0F
COIL_KEY_PSAVING = "coil_psaving"  # 0x04


class TracerCoordinator(DataUpdateCoordinator[Dict]):
    """Fetches realtime and settings data from an Epever device via Modbus/TCP.

    Supports:
      - DEVICE_TYPE_CHARGER  (Tracer 5420AN / 8420AN)  — FC04 input + FC03 holding
      - DEVICE_TYPE_INVERTER (IPower IP5000-42-Plus)    — FC04 input + FC03 holding + FC01 coils
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry

        host           = entry.data[CONF_HOST]
        port           = int(entry.data.get(CONF_PORT, DEFAULT_PORT))
        unit_id        = int(entry.data[CONF_UNIT_ID])
        timeout        = float(entry.data.get(CONF_TIMEOUT, DEFAULT_TIMEOUT))
        retries        = int(entry.data.get(CONF_RETRIES, DEFAULT_RETRIES))
        inter_delay_ms = int(entry.data.get(CONF_INTER_DELAY_MS, DEFAULT_INTER_DELAY_MS))
        scan_interval  = int(entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))

        self.device_type: str = entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_CHARGER)

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{unit_id}",
            update_interval=timedelta(seconds=scan_interval),
        )

        # ----------------------------------------------------------------
        # Shared gateway pool: one entry per gateway (host:port).
        #
        # KEY DESIGN — single-threaded executor per gateway:
        #   HA's default thread pool (SyncWorker_N) has many workers.
        #   Even with asyncio.Lock + threading.Lock, multiple SyncWorkers
        #   can end up with overlapping Modbus transactions because
        #   asyncio yields between awaits, potentially allowing a second
        #   coordinator's executor job to be submitted before the first's
        #   thread has finished.
        #
        #   A ThreadPoolExecutor(max_workers=1) is the definitive fix:
        #   the OS scheduler guarantees that only ONE thread runs at a time
        #   for this executor, so Modbus frames are always strictly serial,
        #   regardless of how many coordinators or asyncio tasks are active.
        #
        #   The asyncio.Lock is kept as a higher-level guard to prevent
        #   write operations from racing with poll cycles at the HA layer.
        # ----------------------------------------------------------------
        conn_key = f"{host}:{port}"
        shared = hass.data.setdefault(DOMAIN, {}).setdefault("_shared", {})

        connect_per_transaction = bool(
            entry.data.get(CONF_CONNECT_PER_TRANSACTION, DEFAULT_CONNECT_PER_TRANSACTION)
        )

        # Each device keeps its own options; async_run() applies them to the shared client.
        opts = ModbusConnOpts(
            host=host,
            port=port,
            unit_id=unit_id,
            timeout=timeout,
            retries=retries,
            inter_delay_ms=inter_delay_ms,
            connect_per_transaction=connect_per_transaction,
        )
        self._opts = opts

        if conn_key not in shared:
            shared[conn_key] = {
                "client":   TracerModbusClient(opts, logger=_LOGGER),
                "lock":     asyncio.Lock(),
                # Single-threaded executor: hard OS-level guarantee of serial
                # Modbus access regardless of asyncio scheduling.
                "executor": concurrent.futures.ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix=f"modbus_{host}_{port}",
                ),
            }
            _LOGGER.debug(
                "Created shared Modbus client+executor for gateway %s (unit_id=%s)",
                conn_key, unit_id,
            )
        else:
            _LOGGER.debug(
                "Re-using shared Modbus client for gateway %s (unit_id=%s)",
                conn_key, unit_id,
            )

        self._client:   TracerModbusClient               = shared[conn_key]["client"]
        self._lock:     asyncio.Lock                     = shared[conn_key]["lock"]
        self._executor: concurrent.futures.ThreadPoolExecutor = shared[conn_key]["executor"]
        self._conn_key = conn_key
        self._unit_id = unit_id
        # Failed reads of the over-temperature input; not every firmware supports it.
        self._over_temp_failures = 0

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def is_charger(self) -> bool:
        return self.device_type == DEVICE_TYPE_CHARGER

    def is_inverter(self) -> bool:
        return self.device_type == DEVICE_TYPE_INVERTER

    async def async_run(self, func):
        """Run a Modbus call on the gateway thread with this device's settings."""

        def _job():
            self._client.apply_opts(self._opts)
            return func()

        return await asyncio.get_running_loop().run_in_executor(self._executor, _job)

    async def async_release_gateway(self) -> None:
        """Close the gateway connection when no other device uses it any more."""
        domain_data = self.hass.data[DOMAIN]
        if any(
            key != "_shared" and item["coordinator"]._client is self._client
            for key, item in domain_data.items()
        ):
            return
        domain_data["_shared"].pop(self._conn_key, None)
        await self.async_run(self._client.close)
        self._executor.shutdown(wait=False)

    @property
    def trace(self):
        """Transaction record of the gateway this device is connected to."""
        return self._client.trace

    def set_write_enabled(self, enabled: bool) -> None:
        self.hass.data[DOMAIN][self.entry.entry_id][CONF_WRITE_ENABLED] = bool(enabled)

    def is_write_enabled(self) -> bool:
        return bool(
            self.hass.data[DOMAIN][self.entry.entry_id].get(CONF_WRITE_ENABLED, False)
        )

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------

    async def _async_update_data(self) -> Dict:
        try:
            async with self._lock:
                if self.is_charger():
                    return await self._poll_charger()
                else:
                    return await self._poll_inverter()
        except Exception as e:
            raise UpdateFailed(str(e)) from e

    async def _poll_charger(self) -> Dict:
        """Poll all charger input registers, holding registers, and persistent coil states."""
        uid = self._unit_id
        data = await self.async_run(
            lambda: self._client.read_blocks(list(CHARGER_INPUT_BLOCKS), unit_id=uid)
        )
        holding = await self.async_run(
            lambda: self._client.read_blocks(list(CHARGER_HOLDING_BLOCKS), holding=True, unit_id=uid)
        )
        data.update(holding)

        # FC01 — read persistent coil states (non-fatal; older firmware may not support all)
        for coil_key, coil_addr in (
            (CHARGER_COIL_KEY_CHARGING, CHARGER_COIL_CHARGING_ON_OFF),
            (CHARGER_COIL_KEY_OUT_MODE, CHARGER_COIL_OUTPUT_MODE),
            (CHARGER_COIL_KEY_LOAD_MAN, CHARGER_COIL_LOAD_MANUAL),
        ):
            try:
                val = await self.async_run(
                    lambda a=coil_addr: self._client.read_coil(a, unit_id=uid)
                )
                data[coil_key] = val
            except Exception as e:
                _LOGGER.debug("Charger coil 0x%02X read failed (non-fatal): %s", coil_addr, e)

        return data

    async def _poll_inverter(self) -> Dict:
        """Poll inverter input registers, holding registers, and coil states."""
        uid = self._unit_id
        data: Dict = {}

        # FC04 — input registers
        input_data = await self.async_run(
            lambda: self._client.read_blocks(list(INVERTER_INPUT_BLOCKS), unit_id=uid)
        )
        data.update(input_data)

        # FC03 — voltage protection thresholds (mandatory on all models)
        try:
            holding = await self.async_run(
                lambda: self._client.read_blocks([(0x902F, 8)], holding=True, unit_id=uid)
            )
            data.update(holding)
        except Exception as e:
            _LOGGER.warning("Inverter voltage-threshold block read failed: %s", e)

        # FC03 — AC output voltage/frequency setting (IP-Plus only, non-fatal)
        for block in [(0x9022, 1), (0x9023, 1)]:
            try:
                result = await self.async_run(
                    lambda b=block: self._client.read_blocks([b], holding=True, unit_id=uid)
                )
                data.update(result)
            except Exception as e:
                _LOGGER.debug(
                    "Inverter optional register 0x%04X read failed (IP-Plus only, non-fatal): %s",
                    block[0], e,
                )

        # FC01 — coil states (non-fatal)
        for coil_key, coil_addr in (
            (COIL_KEY_REMOTE,  0x11),
            (COIL_KEY_ON_OFF,  0x0F),
            (COIL_KEY_PSAVING, 0x04),
        ):
            try:
                val = await self.async_run(
                    lambda a=coil_addr: self._client.read_coil(a, unit_id=uid)
                )
                data[coil_key] = val
            except Exception as e:
                _LOGGER.debug("Coil 0x%02X read failed: %s", coil_addr, e)

        # FC02 — over-temperature input (non-fatal; given up after 3 failures so an
        # unsupported input does not keep blocking the bus with timeouts)
        if self._over_temp_failures < 3:
            try:
                data[INVERTER_DISCRETE_OVER_TEMP] = await self.async_run(
                    lambda: self._client.read_discrete_input(
                        INVERTER_DISCRETE_OVER_TEMP, unit_id=uid
                    )
                )
                self._over_temp_failures = 0
            except Exception as e:
                self._over_temp_failures += 1
                _LOGGER.debug("Over-temperature input read failed: %s", e)

        if not data:
            raise IOError("No inverter data could be read")
        return data

    # ------------------------------------------------------------------
    # Write helpers — single register (FC06)
    # ------------------------------------------------------------------

    async def async_write_holding_u16(self, address: int, value: int) -> None:
        """Write a single holding register via FC=06 and refresh holding cache."""
        if not self.is_write_enabled():
            raise UpdateFailed(
                "Writes are disabled. Enable the 'Write enabled' switch first."
            )
        uid = self._unit_id
        try:
            holding_blocks = (
                CHARGER_HOLDING_BLOCKS if self.is_charger() else INVERTER_HOLDING_BLOCKS
            )
            async with self._lock:
                await self.async_run(
                    lambda: self._client.write_holding_u16(address, value, unit_id=uid)
                )
                fresh = await self.async_run(
                    lambda: self._client.read_blocks(list(holding_blocks), holding=True, unit_id=uid)
                )
            self.async_set_updated_data({**(self.data or {}), **fresh})
        except Exception as e:
            raise UpdateFailed(str(e)) from e

    # ------------------------------------------------------------------
    # Write helpers — charger battery block (FC16, atomic)
    # ------------------------------------------------------------------

    async def async_set_battery_type(self, battery_type_raw: int) -> None:
        """Write battery type directly via FC06."""
        await self.async_write_holding_u16(BATTERY_TYPE_REGISTER, int(battery_type_raw))

    async def async_write_battery_params(
        self,
        updates: Dict[int, int],
        *,
        force_user_defined: bool = True,
        pre_delay_ms: int = 200,
        post_delay_ms: int = 100,
    ) -> None:
        """Write charger battery parameter block 0x9000..0x900E atomically via FC16.

        Strategy:
          FC06 set battery_type=0 (user-defined) → delay →
          FC16 full 15-register block → read back + verify.

        The controller validates the entire voltage hierarchy atomically;
        individual FC06 writes fail silently on mid-sequence invalid states.
        """
        if not self.is_write_enabled():
            raise UpdateFailed(
                "Writes are disabled. Enable the 'Write enabled' switch first."
            )

        current = self.data or {}
        missing = [
            addr
            for addr in range(BATTERY_BLOCK_BASE, BATTERY_BLOCK_BASE + BATTERY_BLOCK_LEN)
            if addr not in current
        ]
        if missing:
            raise UpdateFailed(
                "Battery parameter cache incomplete; wait for next refresh. Missing: "
                + ", ".join(f"0x{a:04X}" for a in missing)
            )

        block = [
            int(current[BATTERY_BLOCK_BASE + offset])
            for offset in range(BATTERY_BLOCK_LEN)
        ]
        for addr, val in updates.items():
            if not BATTERY_BLOCK_BASE <= addr < BATTERY_BLOCK_BASE + BATTERY_BLOCK_LEN:
                raise UpdateFailed(
                    f"Register 0x{addr:04X} is outside battery parameter block"
                )
            block[addr - BATTERY_BLOCK_BASE] = int(val)

        if force_user_defined:
            block[0] = 0  # battery type = user_defined

        intended = {
            BATTERY_BLOCK_BASE + i: int(v) for i, v in enumerate(block)
        }

        uid = self._unit_id
        try:
            async with self._lock:
                if force_user_defined:
                    await self.async_run(
                        lambda: self._client.write_holding_u16(BATTERY_TYPE_REGISTER, 0, unit_id=uid)
                    )
                    await asyncio.sleep(pre_delay_ms / 1000.0)

                await self.async_run(
                    lambda: self._client.write_holding_block(BATTERY_BLOCK_BASE, block, unit_id=uid)
                )
                await asyncio.sleep(post_delay_ms / 1000.0)

                fresh = await self.async_run(
                    lambda: self._client.read_blocks(
                        list(CHARGER_HOLDING_BLOCKS), holding=True, unit_id=uid
                    )
                )

            mismatches = {
                addr: (intended[addr], fresh.get(addr))
                for addr in intended
                if fresh.get(addr) != intended[addr]
            }
            self.async_set_updated_data({**current, **fresh})

            if mismatches:
                details = ", ".join(
                    f"0x{addr:04X}: wrote {w} read {r}"
                    for addr, (w, r) in mismatches.items()
                )
                raise UpdateFailed(
                    f"Battery block written but readback differs: {details}"
                )

            _LOGGER.debug(
                "Charger battery block written+verified: %s",
                ", ".join(f"0x{a:04X}=0x{v:04X}" for a, v in intended.items()),
            )
        except UpdateFailed:
            raise
        except Exception as e:
            raise UpdateFailed(str(e)) from e

    # ------------------------------------------------------------------
    # Write helpers — inverter voltage threshold block (FC16, atomic)
    # ------------------------------------------------------------------

    async def async_write_inverter_vblock(self, updates: Dict[int, int]) -> None:
        """Write inverter protection threshold block 0x902F..0x9036 atomically via FC16.

        Per protocol V1.0: "The above eight variables' addresses need to be sent
        at one time. For the variables that cannot be modified, you can fill in
        the default value or 0."
        Read-only registers 0x9034 (HV immediate), 0x9035 (HI rated),
        0x9036 (HI recovery) are written back with their cached value or 0.
        """
        if not self.is_write_enabled():
            raise UpdateFailed(
                "Writes are disabled. Enable the 'Write enabled' switch first."
            )

        current = self.data or {}
        block: list[int] = []
        for offset in range(INVERTER_VBLOCK_LEN):
            addr = INVERTER_VBLOCK_BASE + offset
            block.append(updates.get(addr, current.get(addr, 0)))

        uid = self._unit_id
        try:
            async with self._lock:
                await self.async_run(
                    lambda: self._client.write_holding_block(INVERTER_VBLOCK_BASE, block, unit_id=uid)
                )
                await asyncio.sleep(0.1)
                fresh = await self.async_run(
                    lambda: self._client.read_blocks(
                        list(INVERTER_HOLDING_BLOCKS), holding=True, unit_id=uid
                    )
                )
            self.async_set_updated_data({**current, **fresh})
            _LOGGER.debug("Inverter voltage block written: %s", block)
        except Exception as e:
            raise UpdateFailed(str(e)) from e

    # ------------------------------------------------------------------
    # Write helpers — charger coils (FC05)
    # ------------------------------------------------------------------

    async def async_write_charger_coil(self, address: int, value: bool) -> None:
        """Write a single charger coil via FC=05 and refresh persistent coil cache."""
        if not self.is_write_enabled():
            raise UpdateFailed(
                "Writes are disabled. Enable the 'Write enabled' switch first."
            )
        uid = self._unit_id
        try:
            async with self._lock:
                await self.async_run(
                    lambda: self._client.write_coil(address, bool(value), unit_id=uid)
                )
                from .const import CHARGER_COIL_RESTORE_DEFAULTS, CHARGER_COIL_CLEAR_ENERGY
                trigger_coils = {CHARGER_COIL_RESTORE_DEFAULTS, CHARGER_COIL_CLEAR_ENERGY}
                if address not in trigger_coils:
                    new_val = await self.async_run(
                        lambda: self._client.read_coil(address, unit_id=uid)
                    )
                else:
                    new_val = False

            coil_key_map = {
                CHARGER_COIL_CHARGING_ON_OFF: CHARGER_COIL_KEY_CHARGING,
                CHARGER_COIL_OUTPUT_MODE:     CHARGER_COIL_KEY_OUT_MODE,
                CHARGER_COIL_LOAD_MANUAL:     CHARGER_COIL_KEY_LOAD_MAN,
            }
            updated = {**(self.data or {})}
            key = coil_key_map.get(address)
            if key:
                updated[key] = new_val
            self.async_set_updated_data(updated)
        except Exception as e:
            raise UpdateFailed(str(e)) from e

    # ------------------------------------------------------------------
    # Write helpers — inverter coils (FC05)
    # ------------------------------------------------------------------

    async def async_write_coil(self, address: int, value: bool) -> None:
        """Write a single inverter coil via FC=05 and refresh coil cache."""
        if not self.is_write_enabled():
            raise UpdateFailed(
                "Writes are disabled. Enable the 'Write enabled' switch first."
            )
        uid = self._unit_id
        try:
            async with self._lock:
                await self.async_run(
                    lambda: self._client.write_coil(address, bool(value), unit_id=uid)
                )
                new_val = await self.async_run(
                    lambda: self._client.read_coil(address, unit_id=uid)
                )

            coil_key_map = {
                0x11: COIL_KEY_REMOTE,
                0x0F: COIL_KEY_ON_OFF,
                0x04: COIL_KEY_PSAVING,
            }
            updated = {**(self.data or {})}
            key = coil_key_map.get(address)
            if key:
                updated[key] = new_val
            self.async_set_updated_data(updated)
        except Exception as e:
            raise UpdateFailed(str(e)) from e
