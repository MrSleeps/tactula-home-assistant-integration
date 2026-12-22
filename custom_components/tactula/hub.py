"""One MQTT subscription per topic pattern; immutable snapshots and scoped commands."""
import asyncio
from collections import defaultdict
from time import monotonic

from homeassistant.components import mqtt
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval

from datetime import timedelta
from .const import STATE_TTL, COMMAND_TIMEOUT
from .protocol import command, decode, device_from_topic


class Hub:
    def __init__(self, hass):
        self.hass = hass
        self.online = set()
        self.states = {}
        self.entities = {}
        self.listeners = []
        self.unsubs = []
        self.locks = defaultdict(asyncio.Lock)
        self.pending = {}
        self.closed = False

    def device(self, suffix):
        device = dr.async_get(self.hass).async_get_device(
            identifiers={("mqtt", f"tactula_{suffix}")}
        )
        if device is None or device.disabled_by:
            return None
        return device

    def fresh(self, suffix):
        value = self.states.get(suffix)
        return (value[0] if value and suffix in self.online
                and monotonic() - value[1] < STATE_TTL else None)

    @callback
    def notify(self, suffix):
        for listener in tuple(self.listeners):
            listener(suffix)

    @callback
    def invalidate(self, suffix):
        self.states.pop(suffix, None)
        if pending := self.pending.get(suffix):
            if not pending[2].done():
                pending[2].set_exception(HomeAssistantError("Tactula went offline; check the device before retrying"))
        self.notify(suffix)

    @callback
    def status(self, message):
        suffix = device_from_topic(message.topic, ["status"])
        if suffix is None:
            return
        if message.payload == "online":
            self.online.add(suffix)
        elif message.payload == "offline":
            self.online.discard(suffix)
            self.invalidate(suffix)

    @callback
    def state(self, message):
        suffix = device_from_topic(message.topic, ["extensions", "advanced-timers", "state"])
        if suffix is None or message.retain or suffix not in self.online or self.device(suffix) is None:
            return
        snap = decode(message.payload)
        if snap is None:
            return
        self.states[suffix] = (snap, monotonic())
        self.notify(suffix)
        if pending := self.pending.get(suffix):
            instance, token, future = pending
            if not future.done():
                if snap.instance != instance:
                    future.set_exception(HomeAssistantError("Tactula restarted; command result unknown"))
                elif snap.ack == token:
                    if snap.ack_ok:
                        future.set_result(snap)
                    else:
                        future.set_exception(ServiceValidationError("Tactula rejected the timer command"))

    @callback
    def expire(self, _now):
        for suffix in list(self.states):
            if self.fresh(suffix) is None:
                self.invalidate(suffix)

    @callback
    def connection(self, connected):
        if not connected:
            self.online.clear()
            for suffix in list(self.states):
                self.invalidate(suffix)

    async def start(self):
        self.unsubs.append(await mqtt.async_subscribe(self.hass, "tactula/+/status", self.status, qos=0))
        self.unsubs.append(await mqtt.async_subscribe(
            self.hass, "tactula/+/extensions/advanced-timers/state", self.state, qos=0))
        self.unsubs.append(mqtt.async_subscribe_connection_status(self.hass, self.connection))
        self.unsubs.append(async_track_time_interval(self.hass, self.expire, timedelta(seconds=1)))

    @callback
    def close(self):
        self.closed = True
        self.online.clear()
        for unsub in self.unsubs:
            unsub()
        self.unsubs.clear()
        for suffix in list(self.states):
            self.invalidate(suffix)

    async def send(self, suffix, action, target, number=0, *, expected_instance=None, on_token=None):
        async with self.locks[suffix]:
            snap = self.fresh(suffix)
            if self.closed or not mqtt.is_connected(self.hass) or snap is None or self.device(suffix) is None:
                raise ServiceValidationError("Tactula timer module is unavailable")
            if not snap.enabled:
                raise ServiceValidationError("Allow MQTT timer control on the Tactula first")
            if expected_instance is not None and snap.instance != expected_instance:
                raise ServiceValidationError("Tactula restarted; refresh the timer list")
            if action == "start_id" and len(snap.records) >= 6:
                raise ServiceValidationError("All six timer slots are occupied; clear a timer first")
            try:
                token, payload = command(snap.instance, action, target, number)
            except (ValueError, UnicodeError) as err:
                raise ServiceValidationError(str(err)) from err
            if on_token is not None:
                on_token(token)
            future = asyncio.get_running_loop().create_future()
            self.pending[suffix] = (snap.instance, token, future)
            try:
                await mqtt.async_publish(self.hass, f"tactula/{suffix}/extensions/advanced-timers/set",
                                         payload, qos=0, retain=False)
                async with asyncio.timeout(COMMAND_TIMEOUT):
                    return await future
            except TimeoutError as err:
                raise HomeAssistantError("Tactula did not confirm the command; check the timer before retrying") from err
            finally:
                self.pending.pop(suffix, None)
                if not future.done():
                    future.cancel()
