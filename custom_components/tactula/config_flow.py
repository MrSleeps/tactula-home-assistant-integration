"""UI setup for the shared MQTT broker."""
import probatio
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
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

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return TactulaOptionsFlow()


class TactulaOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data={"satellites": user_input.get("satellites", [])})
        return self.async_show_form(step_id="init", data_schema=probatio.Schema({
            probatio.Optional("satellites", default=self.config_entry.options.get("satellites", [])):
                selector.DeviceSelector(selector.DeviceSelectorConfig(multiple=True))
        }))
