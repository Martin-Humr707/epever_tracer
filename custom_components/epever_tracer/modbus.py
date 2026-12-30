from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from pymodbus.client import ModbusTcpClient


@dataclass
class ModbusConnOpts:
    host: str
    port: int
    unit_id: int
    timeout: float
    retries: int
    inter_delay_ms: int
    # When True: disconnect after every read_blocks()/write call.
    # Required when multiple HA instances share the same TCP-to-RS485 gateway
    # — a threading.Lock cannot coordinate across OS processes.
    connect_per_transaction: bool = True


class TracerModbusClient:
    """Sync pymodbus client; called via HA executor.

    Thread-safety: a threading.Lock (self._thread_lock) serialises ALL Modbus
    calls at the OS-thread level.  This is the primary guard against the
    "request ask for id=X but got id=Y" error that occurs when multiple
    HA SyncWorker threads share one TCP socket to a RS-485 gateway.

    The asyncio.Lock in the coordinator is a *higher-level* guard that prevents
    concurrent async scheduling of polls.  Both locks are required:
      - threading.Lock  → prevents thread-level socket interleaving
      - asyncio.Lock    → prevents write operations racing with poll cycles

    pymodbus unit-id kwarg compatibility: tries slave / unit / device_id variants.
    """

    def __init__(self, opts: ModbusConnOpts, logger: Any | None = None) -> None:
        self._opts = opts
        self._logger = logger
        self._client: Optional[ModbusTcpClient] = None
        # threading.Lock: additional safety net for direct calls outside executor context.
        # With the single-threaded executor in coordinator.py this lock is normally
        # redundant, but kept as a hard guard for any future direct usage.
        self._thread_lock = threading.Lock()
        import logging as _logging
        _logging.getLogger("pymodbus").setLevel(_logging.WARNING)

    def connect(self) -> None:
        if self._client is None:
            self._client = ModbusTcpClient(
                host=self._opts.host,
                port=self._opts.port,
                timeout=float(self._opts.timeout),
            )
        if not self._client.connect():
            raise ConnectionError("Modbus TCP connect failed")

    def close(self) -> None:
        if self._client:
            self._client.close()
        self._client = None

    def _disconnect_if_cpt(self) -> None:
        """Close TCP after each transaction when connect_per_transaction=True."""
        if self._opts.connect_per_transaction:
            self.close()

    def _sleep(self, ms: int | None = None) -> None:
        delay_ms = self._opts.inter_delay_ms if ms is None else ms
        if delay_ms and delay_ms > 0:
            time.sleep(delay_ms / 1000.0)

    def set_unit_id(self, unit_id: int) -> None:
        """Update the unit ID stored in opts (used as default when no per-call override given)."""
        self._opts.unit_id = int(unit_id)

    def _call(
        self,
        method_name: str,
        *,
        address: int,
        count: int | None = None,
        value: int | None = None,
        unit_id: int | None = None,
    ):
        """Call pymodbus method with unit-id compatibility across versions.
        unit_id overrides opts.unit_id when provided — required for shared-client multi-device setups.
        """
        self.connect()
        assert self._client is not None
        method = getattr(self._client, method_name)

        uid = int(unit_id) if unit_id is not None else int(self._opts.unit_id)

        kwargs: Dict[str, Any] = {"address": address}
        if count is not None:
            kwargs["count"] = count
        if value is not None:
            kwargs["value"] = value

        for key in ("slave", "unit", "device_id"):
            try:
                return method(**kwargs, **{key: uid})
            except TypeError:
                continue

        if count is not None and value is None:
            try:
                return method(address, count, uid)
            except TypeError:
                pass

        if value is not None and count is None:
            try:
                return method(address, value, uid)
            except TypeError:
                pass

        raise TypeError(f"Unsupported pymodbus signature for {method_name}()")

    # ------------------------------------------------------------------
    # Input registers (FC=04)
    # ------------------------------------------------------------------

    def read_input_block(self, address: int, count: int, unit_id: int | None = None) -> List[int]:
        last_err: Optional[Exception] = None
        with self._thread_lock:
            for _ in range(max(1, int(self._opts.retries) + 1)):
                try:
                    rr = self._call("read_input_registers", address=address, count=count, unit_id=unit_id)
                    if rr is None or rr.isError():
                        raise IOError(f"Modbus input read error at 0x{address:04X}: {rr}")
                    return list(rr.registers)
                except Exception as e:
                    last_err = e
                    self._sleep()
        raise IOError(f"Failed to read input regs at 0x{address:04X}") from last_err

    # ------------------------------------------------------------------
    # Holding registers (FC=03 / FC=06 / FC=16)
    # ------------------------------------------------------------------

    def read_holding_block(self, address: int, count: int, unit_id: int | None = None) -> List[int]:
        last_err: Optional[Exception] = None
        with self._thread_lock:
            for _ in range(max(1, int(self._opts.retries) + 1)):
                try:
                    rr = self._call("read_holding_registers", address=address, count=count, unit_id=unit_id)
                    if rr is None or rr.isError():
                        raise IOError(f"Modbus holding read error at 0x{address:04X}: {rr}")
                    return list(rr.registers)
                except Exception as e:
                    last_err = e
                    self._sleep()
        raise IOError(f"Failed to read holding regs at 0x{address:04X}") from last_err

    def read_blocks(self, blocks: List[tuple[int, int]], *, holding: bool = False, unit_id: int | None = None) -> Dict[int, int]:
        """Read multiple blocks; returns {absolute_address: u16_value}.

        When connect_per_transaction=True the TCP connection is closed after
        all blocks are read, releasing the gateway for other clients/processes.
        """
        data: Dict[int, int] = {}
        last_err: Optional[Exception] = None
        read_fn = self.read_holding_block if holding else self.read_input_block
        _uid = unit_id
        kind = "holding" if holding else "input"

        try:
            for i, (addr, cnt) in enumerate(blocks):
                try:
                    regs = read_fn(addr, cnt, unit_id=_uid)
                    for offset, val in enumerate(regs):
                        data[addr + offset] = val
                except Exception as e:
                    last_err = e
                    if self._logger:
                        self._logger.warning(
                            "Modbus %s block read failed at 0x%04X (count=%s): %s",
                            kind, addr, cnt, e,
                        )
                finally:
                    if i < len(blocks) - 1:
                        self._sleep()
        finally:
            self._disconnect_if_cpt()

        if not data and blocks:
            raise IOError(f"No Modbus {kind} data could be read") from last_err
        return data

    def write_holding_u16(self, address: int, value: int, unit_id: int | None = None) -> None:
        """Write single holding register via FC=06."""
        v = int(value)
        if not 0 <= v <= 0xFFFF:
            raise ValueError(f"u16 out of range: {v}")
        last_err: Optional[Exception] = None
        with self._thread_lock:
            try:
                for _ in range(max(1, int(self._opts.retries) + 1)):
                    try:
                        rr = self._call("write_register", address=address, value=v, unit_id=unit_id)
                        if rr is None or rr.isError():
                            raise IOError(f"Modbus FC06 write error at 0x{address:04X}: {rr}")
                        return
                    except Exception as e:
                        last_err = e
                        self._sleep()
            finally:
                # Disconnect ONCE after the whole retry sequence, not per attempt.
                # Disconnecting mid-retry can tear down the TCP session while the
                # gateway is still relaying/flushing an in-flight RS-485 frame,
                # which some RTU<->TCP bridges then bleed into the next session.
                self._disconnect_if_cpt()
        raise IOError(f"Failed FC06 write at 0x{address:04X}") from last_err

    def write_holding_block(self, start_address: int, values: List[int], unit_id: int | None = None) -> None:
        """Write multiple holding registers atomically via FC=16 (write_registers).

        REQUIRED for EPEVER battery voltage parameter blocks — the controller
        validates the entire voltage hierarchy atomically; individual FC=06
        single-register writes fail silently because any intermediate state
        violates the hierarchy constraints.
        Also required for the inverter 0x902F..0x9036 protection-threshold block
        per protocol doc V1.0 note: "The above eight variables' addresses need
        to be sent at one time."
        """
        if not values:
            raise ValueError("values list must be non-empty")
        for v in values:
            if not 0 <= int(v) <= 0xFFFF:
                raise ValueError(f"u16 out of range: {v}")

        int_values = [int(v) for v in values]
        last_err: Optional[Exception] = None

        with self._thread_lock:
            try:
                for _ in range(max(1, int(self._opts.retries) + 1)):
                    try:
                        self.connect()
                        assert self._client is not None
                        uid = int(unit_id) if unit_id is not None else int(self._opts.unit_id)
                        rr = None
                        for key in ("slave", "unit", "device_id"):
                            try:
                                rr = self._client.write_registers(
                                    address=start_address, values=int_values, **{key: uid}
                                )
                                break
                            except TypeError:
                                continue
                        else:
                            rr = self._client.write_registers(start_address, int_values, uid)

                        if rr is None or rr.isError():
                            raise IOError(
                                f"Modbus FC16 block write error at 0x{start_address:04X} "
                                f"(count={len(int_values)}): {rr}"
                            )
                        return
                    except Exception as e:
                        last_err = e
                        self._sleep()
            finally:
                self._disconnect_if_cpt()

        raise IOError(
            f"Failed FC16 block write at 0x{start_address:04X} (count={len(int_values)})"
        ) from last_err

    # ------------------------------------------------------------------
    # Coil registers (FC=01 read / FC=05 write)  — inverter only
    # ------------------------------------------------------------------

    def read_coil(self, address: int, unit_id: int | None = None) -> bool:
        """Read single coil via FC=01."""
        last_err: Optional[Exception] = None
        with self._thread_lock:
            try:
                for _ in range(max(1, int(self._opts.retries) + 1)):
                    try:
                        self.connect()
                        assert self._client is not None
                        uid = int(unit_id) if unit_id is not None else int(self._opts.unit_id)
                        rr = None
                        for key in ("slave", "unit", "device_id"):
                            try:
                                rr = self._client.read_coils(address=address, count=1, **{key: uid})
                                break
                            except TypeError:
                                continue
                        else:
                            rr = self._client.read_coils(address, 1, uid)

                        if rr is None or rr.isError():
                            raise IOError(f"Modbus FC01 coil read error at 0x{address:04X}: {rr}")
                        return bool(rr.bits[0])
                    except Exception as e:
                        last_err = e
                        self._sleep()
            finally:
                self._disconnect_if_cpt()
        raise IOError(f"Failed FC01 coil read at 0x{address:04X}") from last_err

    def write_coil(self, address: int, value: bool, unit_id: int | None = None) -> None:
        """Write single coil via FC=05."""
        last_err: Optional[Exception] = None
        with self._thread_lock:
            try:
                for _ in range(max(1, int(self._opts.retries) + 1)):
                    try:
                        self.connect()
                        assert self._client is not None
                        uid = int(unit_id) if unit_id is not None else int(self._opts.unit_id)
                        rr = None
                        for key in ("slave", "unit", "device_id"):
                            try:
                                rr = self._client.write_coil(address=address, value=bool(value), **{key: uid})
                                break
                            except TypeError:
                                continue
                        else:
                            rr = self._client.write_coil(address, bool(value), uid)

                        if rr is None or rr.isError():
                            raise IOError(f"Modbus FC05 coil write error at 0x{address:04X}: {rr}")
                        return
                    except Exception as e:
                        last_err = e
                        self._sleep()
            finally:
                self._disconnect_if_cpt()
        raise IOError(f"Failed FC05 coil write at 0x{address:04X}") from last_err

    # ------------------------------------------------------------------
    # Discrete inputs (FC=02 read-only)  — inverter over-temperature
    # ------------------------------------------------------------------

    def read_discrete_input(self, address: int, unit_id: int | None = None) -> bool:
        """Read single discrete input via FC=02."""
        last_err: Optional[Exception] = None
        with self._thread_lock:
            try:
                for _ in range(max(1, int(self._opts.retries) + 1)):
                    try:
                        self.connect()
                        assert self._client is not None
                        uid = int(unit_id) if unit_id is not None else int(self._opts.unit_id)
                        rr = None
                        for key in ("slave", "unit", "device_id"):
                            try:
                                rr = self._client.read_discrete_inputs(address=address, count=1, **{key: uid})
                                break
                            except TypeError:
                                continue
                        else:
                            rr = self._client.read_discrete_inputs(address, 1, uid)

                        if rr is None or rr.isError():
                            raise IOError(f"Modbus FC02 discrete read error at 0x{address:04X}: {rr}")
                        return bool(rr.bits[0])
                    except Exception as e:
                        last_err = e
                        self._sleep()
            finally:
                self._disconnect_if_cpt()
        raise IOError(f"Failed FC02 discrete read at 0x{address:04X}") from last_err
