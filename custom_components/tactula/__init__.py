"""Tactula's native Home Assistant integration."""
from homeassistant.components import mqtt
from homeassistant.exceptions import ConfigEntryNotReady

from .const import PLATFORMS
from .hub import Hub
from .services import register, unregister


async def async_setup_entry(hass, entry):
    if not await mqtt.async_wait_for_mqtt_client(hass):
        raise ConfigEntryNotReady("MQTT must be configured first")
    hub = Hub(hass, entry.entry_id)
    entry.runtime_data = hub
    try:
        await hub.start()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        register(hass, hub)
    except Exception:
        hub.close()
        raise
    return True


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    unregister(hass)
    entry.runtime_data.close()
    return True
