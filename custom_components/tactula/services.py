"""Convenience actions using the same native timer list; no duplicate entities."""
from datetime import timedelta

import probatio
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_CONTROL
from homeassistant.core import SupportsResponse
from homeassistant.components.timer_list import TimerStatus
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN

ACTIONS = {
    "start_timer": None, "pause_timer": "async_pause_timer",
    "resume_timer": "async_unpause_timer", "cancel_timer": "async_cancel_timer",
    "restart_timer": "async_restart_timer", "add_minute": "async_add_time",
    "clear_timer": "async_remove_timer",
}


def register(hass, hub):
    def resolve(call):
        entities = [entity for entity in hub.entities.values()
                    if entity.available and hub.matches_device_id(entity.suffix, call.data["device_id"])]
        if not entities and not hub.is_tactula_device_id(call.data["device_id"]):
            owner = hub.room_owner(call.data["device_id"])
            candidate = hub.entities.get(owner)
            if candidate and candidate.available:
                entities = [candidate]
        if len(entities) != 1:
            raise ServiceValidationError("Choose an available Tactula device with Advanced Timers running")
        return entities[0]

    async def handle(call):
        entity = resolve(call)
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.permissions.check_entity(entity.entity_id, POLICY_CONTROL):
                raise Unauthorized(context=call.context, entity_id=entity.entity_id,
                                   permission=POLICY_CONTROL, perm_category=CAT_ENTITIES)
        if call.service == "start_timer":
            timer_id = await entity.async_create_timer(name=call.data.get("name"),
                                                       duration=timedelta(seconds=call.data["duration"]),
                                                       scope=call.data.get("scope"))
            if call.return_response:
                return {"timer_id": timer_id}
            return None
        name = call.data["name"].strip()
        # Exact case-insensitive match for convenient automation names, never
        # choose between ambiguous locally-created names.
        matches = [item for item in entity.timers if item.name and item.name.casefold() == name.casefold()]
        live = [item for item in matches if item.status != TimerStatus.CANCELLED]
        if live:
            matches = live
        if len(matches) != 1:
            raise ServiceValidationError("Timer name is missing or ambiguous; use its native timer ID")
        method = getattr(entity, ACTIONS[call.service])
        if call.service == "add_minute":
            await method(matches[0].timer_id, timedelta(minutes=1))
        else:
            await method(matches[0].timer_id)
        return None

    for action in ACTIONS:
        fields = {probatio.Required("device_id"): cv.string}
        if action == "start_timer":
            fields[probatio.Required("duration")] = probatio.All(int, probatio.Range(min=1, max=86399))
            fields[probatio.Optional("name")] = cv.string
            fields[probatio.Optional("scope")] = probatio.In(("local", "room", "global"))
        else:
            fields[probatio.Required("name")] = cv.string
        hass.services.async_register(DOMAIN, action, handle, schema=probatio.Schema(fields),
                                     supports_response=SupportsResponse.OPTIONAL if action == "start_timer"
                                     else SupportsResponse.NONE)


def unregister(hass):
    for action in ACTIONS:
        hass.services.async_remove(DOMAIN, action)
