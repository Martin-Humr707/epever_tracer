"""Diagnostics download: settings of the devices on the gateway and the bus record."""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_HOST, CONF_PORT, DOMAIN

_PRIVATE = {CONF_HOST}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for every device sharing this entry's gateway."""
    gateway = (entry.data[CONF_HOST], entry.data.get(CONF_PORT))
    devices = [
        {k: v for k, v in other.data.items() if k not in _PRIVATE}
        for other in hass.config_entries.async_entries(DOMAIN)
        if (other.data[CONF_HOST], other.data.get(CONF_PORT)) == gateway
    ]
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    trace = await hass.async_add_executor_job(coordinator.trace.as_dict)
    # Connection errors can quote the gateway address.
    for item in [*trace["recent"], *(i for f in trace["failures"] for i in (f["failed"], *f["before"]))]:
        if "error" in item:
            item["error"] = item["error"].replace(entry.data[CONF_HOST], "**GATEWAY**")
    return {"devices": devices, "bus": trace}
