"""Runs the integration in Home Assistant against a fake Modbus gateway."""
import json
import socket
import struct
import threading
import time

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.epever_tracer.const import DOMAIN
from custom_components.epever_tracer.diagnostics import async_get_config_entry_diagnostics
from custom_components.epever_tracer.modbus import ModbusConnOpts, TracerModbusClient

CHARGER, INVERTER = 23, 31


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations, socket_enabled):
    yield


class Gateway:
    """Answers every read; units in `mute` stay silent, FC02 can be unsupported."""

    def __init__(self):
        self.mute, self.requests, self.no_fc02, self.writes = set(), [], False, []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.conns = []
        self.threads = [threading.Thread(target=self._accept, daemon=True)]
        self.threads[0].start()

    def close(self):
        for sock in (self.server, *self.conns):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
        for thread in self.threads:
            thread.join(2)

    def _accept(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            self.conns.append(conn)
            thread = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            self.threads.append(thread)
            thread.start()

    def _serve(self, conn):
        with conn:
            while True:
                try:
                    data = conn.recv(300)
                except OSError:
                    return
                if not data:
                    return
                tid, _, _, unit, fc, addr, n = struct.unpack(">HHHBBHH", data[:12])
                self.requests.append((unit, fc, addr, time.monotonic()))
                if unit in self.mute:
                    continue
                if fc == 2 and self.no_fc02:
                    pdu = bytes([0x82, 1])
                elif fc in (1, 2):
                    pdu = bytes([fc, 1, 1])
                elif fc in (3, 4):
                    pdu = bytes([fc, n * 2]) + struct.pack(">H", 1200) * n
                else:
                    self.writes.append((unit, fc, addr))
                    pdu = data[7:12]
                conn.sendall(struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu)

    def count(self, unit, fc=None):
        return sum(1 for r in self.requests if r[0] == unit and fc in (None, r[1]))


@pytest.fixture
def gateway():
    g = Gateway()
    yield g
    g.close()


@pytest.fixture(autouse=True)
async def _unload(hass, gateway):
    """Removing the devices must release the gateway, including its thread."""
    yield
    for entry in hass.config_entries.async_entries(DOMAIN):
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert not hass.data.get(DOMAIN, {}).get("_shared")


def make_entry(hass, gw, unit, kind, location, **extra):
    data = {
        "device_type": kind, "host": "127.0.0.1", "port": gw.port, "unit_id": unit,
        "location": location, "scan_interval": 3600, "timeout": 0.3, "retries": 0,
        "inter_request_delay_ms": 0, "connect_per_transaction": True, **extra,
    }
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id=f"127.0.0.1:{gw.port}:{unit}")
    entry.add_to_hass(hass)
    return entry


async def setup_both(hass, gw, **inverter):
    a = make_entry(hass, gw, CHARGER, "charger", "Kompost")
    b = make_entry(hass, gw, INVERTER, "inverter", "IP5000-42", **inverter)
    assert await hass.config_entries.async_setup(a.entry_id)
    await hass.async_block_till_done()
    assert a.state is b.state is ConfigEntryState.LOADED
    return a, b


async def test_entities_and_over_temperature(hass, gateway):
    a, b = await setup_both(hass, gateway)
    reg = er.async_get(hass)
    assert len(er.async_entries_for_config_entry(reg, a.entry_id)) == 138
    assert len(er.async_entries_for_config_entry(reg, b.entry_id)) == 37
    eid = reg.async_get_entity_id("binary_sensor", DOMAIN, "IP5000-42_31_over_temp")
    assert hass.states.get(eid).state == "on"


async def test_unsupported_over_temperature_is_given_up(hass, gateway):
    gateway.no_fc02 = True
    _, b = await setup_both(hass, gateway)
    coordinator = hass.data[DOMAIN][b.entry_id]["coordinator"]
    for _ in range(5):
        await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert gateway.count(INVERTER, 2) == 3


async def test_each_device_uses_its_own_settings(hass, gateway):
    a, b = await setup_both(hass, gateway, retries=2)
    client = hass.data[DOMAIN][a.entry_id]["coordinator"]
    inverter = hass.data[DOMAIN][b.entry_id]["coordinator"]
    gateway.mute = {CHARGER, INVERTER}
    for coordinator, unit, expected in ((client, CHARGER, 1), (inverter, INVERTER, 3)):
        before = gateway.count(unit)
        with pytest.raises(OSError):
            await coordinator.async_run(
                lambda c=coordinator, u=unit: c._client.read_coil(0x0F, unit_id=u)
            )
        assert gateway.count(unit) - before == expected


async def test_options_change_reaches_the_bus(hass, gateway):
    _, b = await setup_both(hass, gateway)
    flow = await hass.config_entries.options.async_init(b.entry_id)
    await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {"scan_interval": 3600, "timeout": 0.3, "retries": 0,
         "inter_request_delay_ms": 150, "connect_per_transaction": True},
    )
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][b.entry_id]["coordinator"]
    gateway.requests.clear()
    await coordinator.async_refresh()
    times = [r[3] for r in gateway.requests if r[1] == 4]
    assert min(y - x for x, y in zip(times, times[1:])) >= 0.14


async def test_clock_button_writes(hass, gateway):
    a, _ = await setup_both(hass, gateway)
    hass.data[DOMAIN][a.entry_id]["coordinator"].set_write_enabled(True)
    eid = er.async_get(hass).async_get_entity_id("button", DOMAIN, "Kompost_23_sync_clock")
    await hass.services.async_call("button", "press", {"entity_id": eid}, blocking=True)
    assert gateway.writes == [(CHARGER, 16, 0x9013)]


async def test_diagnostics(hass, gateway):
    a, _ = await setup_both(hass, gateway)
    gateway.mute = {INVERTER}
    coordinator = hass.data[DOMAIN][a.entry_id]["coordinator"]
    with pytest.raises(OSError):
        await coordinator.async_run(
            lambda: coordinator._client.read_coil(0x0F, unit_id=INVERTER)
        )
    result = await async_get_config_entry_diagnostics(hass, a)
    text = json.dumps(result)
    assert "127.0.0.1" not in text
    assert len(result["devices"]) == 2
    assert result["bus"]["units"]["31"]["errors"] == 1
    failure = result["bus"]["failures"][-1]
    assert failure["failed"]["address"] == "0x000F"
    assert len(failure["before"]) == 10


def test_all_request_types(gateway):
    c = TracerModbusClient(ModbusConnOpts("127.0.0.1", gateway.port, 1, 0.5, 0, 0))
    assert c.read_input_block(0x3100, 2) == [1200, 1200]
    assert c.read_holding_block(0x9000, 2) == [1200, 1200]
    assert c.read_coil(1) is True
    assert c.read_discrete_input(0x2000) is True
    c.write_holding_u16(0x9063, 5)
    c.write_holding_block(0x9013, [1, 2, 3])
    c.write_coil(2, True)
    assert [w[1] for w in gateway.writes] == [6, 16, 5]
    c.close()
