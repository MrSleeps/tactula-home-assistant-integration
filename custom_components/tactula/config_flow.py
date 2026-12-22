"""UI setup for the shared MQTT broker."""
from homeassistant import config_entries
from homeassistant.components import mqtt

from .const import DOMAIN


class TactulaConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if not mqtt.mqtt_config_entry_enabled(self.hass):
            return self.async_abort(reason="mqtt_required")
        if user_input is not None:
            return self.async_create_entry(title="Tactula", data={})
        return self.async_show_form(step_id="user")
