"""One MQTT subscription per topic pattern; immutable snapshots and scoped commands."""
import asyncio
from collections import defaultdict
from time import monotonic

from homeassistant.components import mqtt
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_time_interval

from datetime import timedelta
from .const import STATE_TTL, COMMAND_TIMEOUT
from .protocol import ID, START_ACTIONS, command, decode, device_from_topic
from .routing import primary_for, projected, mirror_payload


class Hub:
    def __init__(self, hass, entry_id):
        self.hass = hass
        self.entry_id = entry_id
        self.online = set()
        self.status_known = set()
        self.states = {}
        self.entities = {}
        self.listeners = []
        self.unsubs = []
        self.locks = defaultdict(asyncio.Lock)
        self.pending = {}
        self.closed = False
        self.mirror_task = None
        self.mirror_at = 0.0
        self.mirror_requests = {}
        self.aliases = {}

    def device(self, suffix):
        # Identifiers are scoped to a config entry on HA 2026.8+. Never
        # accidentally resolve the historical Tactula-owned duplicate.
        registry = dr.async_get(self.hass)
        matches = []
        for entry in self.hass.config_entries.async_entries("mqtt"):
            if entry.disabled_by:
                continue
            device = registry.async_get_device_by_identifier(
                ("mqtt", f"tactula_{suffix}"), entry.entry_id
            )
            if device is not None and not device.disabled_by:
                matches.append(device)
        return matches[0] if len(matches) == 1 else None

    def legacy_device(self, suffix):
        """Resolve the linked integration record (including v0.1.0 legacy IDs)."""
        return dr.async_get(self.hass).async_get_device_by_identifier(
            ("mqtt", f"tactula_{suffix}"), self.entry_id
        )

    @callback
    def label_legacy_device(self, suffix):
        """Keep old action targets usable without leaving an anonymous device."""
        source = self.device(suffix)
        legacy = self.legacy_device(suffix)
        if (source is None or legacy is None or legacy.name_by_user
                or getattr(legacy, "via_device_id", None) == source.id):
            return
        if er.async_entries_for_device(er.async_get(self.hass), legacy.id,
                                      include_disabled_entities=True):
            return
        # No deletion or user name/area edits. This historical record may
        # still be referenced by an automation using tactula.start_timer.
        name = f"{source.name_by_user or source.name or f'Tactula {suffix}'} (legacy)"
        if legacy.name != name:
            dr.async_get(self.hass).async_update_device(legacy.id, name=name)

    def matches_device_id(self, suffix, device_id):
        source = self.device(suffix)
        if source is None:
            return False
        if source.id == device_id:
            return True
        legacy = self.legacy_device(suffix)
        return legacy is not None and legacy.id == device_id

    def is_tactula_device_id(self, device_id):
        """Reject room fallback for a physical or linked Tactula without timers."""
        device = dr.async_get(self.hass).async_get(device_id)
        if device is None:
            return False
        owners = {self.entry_id, *(entry.entry_id for entry in self.hass.config_entries.async_entries("mqtt"))}
        return device.config_entry_id in owners and any(
            domain == "mqtt" and identifier.startswith("tactula_")
            and ID.fullmatch(identifier.removeprefix("tactula_"))
            for domain, identifier in device.identifiers
        )

    def devices(self):
        result = {}
        for suffix in tuple(self.states):
            snap = self.fresh(suffix)
            if snap is not None:
                device = self.device(suffix)
                if device is not None:
                    result[suffix] = (device.area_id, snap)
        return result

    def room_owner(self, device_id):
        device = dr.async_get(self.hass).async_get(device_id)
        if device is None or device.disabled_by:
            return None
        return primary_for(device.area_id, self.devices())

    async def mirror_cycle(self):
        devices = self.devices()
        for suffix, (_, snap) in devices.items():
            if not snap.mirrors:
                continue
            # A snapshot is replaced atomically, including an empty projection.
            try:
                await mqtt.async_publish(self.hass, f"tactula/{suffix}/extensions/advanced-timers/mirror",
                                         mirror_payload(suffix, devices), qos=0, retain=False)
            except HomeAssistantError:
                continue

    async def forward_mirror(self, suffix, instance, request):
        rid, key, action, number = request
        try:
            devices = self.devices()
            source = devices.get(suffix)
            if not source or source[1].instance != instance or not source[1].enabled or not source[1].mirrors:
                return
            # The current projection authorizes exactly the currently visible run.
            if not any(row["key"] == key for row in projected(suffix, devices)):
                return
            owner, owner_instance, run = key.split(":")
            await self.send(owner, action, int(run), number, expected_instance=int(owner_instance))
        except (HomeAssistantError, ValueError):
            # The source does not assume success; the next projection is authoritative.
            return

    def fresh(self, suffix):
        value = self.states.get(suffix)
        return (value[0] if value and suffix in self.online
                and monotonic() - value[1] < STATE_TTL
                and self.device(suffix) is not None else None)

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
            self.status_known.add(suffix)
            self.online.add(suffix)
            self.notify(suffix)
        elif message.payload == "offline":
            self.status_known.add(suffix)
            self.online.discard(suffix)
            self.invalidate(suffix)

    @callback
    def state(self, message):
        suffix = device_from_topic(message.topic, ["extensions", "advanced-timers", "state"])
        if suffix is None or message.retain:
            return
        # Buffer recent live state while MQTT registry creation/availability
        # catches up. Limit unknown devices; never expose unregistered state.
        if suffix not in self.states and len(self.states) >= 128 and self.device(suffix) is None:
            return
        snap = decode(message.payload)
        if snap is None:
            return
        previous = self.states.get(suffix)
        self.states[suffix] = (snap, monotonic())
        if self.fresh(suffix) is None:
            return
        self.notify(suffix)
        if snap.request is not None and snap.enabled and snap.mirrors:
            rid = snap.request[0]
            last = self.mirror_requests.get(suffix)
            if last is None or last[0] != snap.instance or rid > last[1]:
                self.mirror_requests[suffix] = (snap.instance, rid)
                # Never replay an action in the first snapshot after a reload,
                # disconnection or module-instance change.
                if previous is not None and previous[0].instance == snap.instance:
                    self.hass.async_create_task(self.forward_mirror(suffix, snap.instance, snap.request))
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
        if not self.closed and any(snap.mirrors for snap, _ in self.states.values()) and mqtt.is_connected(self.hass) and monotonic()-self.mirror_at >= 2 and (self.mirror_task is None or self.mirror_task.done()):
            self.mirror_at = monotonic()
            self.mirror_task = self.hass.async_create_task(self.mirror_cycle())
        for suffix, (_, received) in list(self.states.items()):
            if monotonic() - received >= STATE_TTL:
                self.invalidate(suffix)
            elif self.fresh(suffix) is not None:
                # Handles registry creation after the first heartbeat.
                if suffix not in self.entities:
                    self.notify(suffix)
            elif suffix in self.entities:
                self.invalidate(suffix)

    @callback
    def connection(self, connected):
        if not connected:
            known = self.status_known.copy()
            self.status_known.clear()
            self.online.clear()
            for suffix in list(self.states):
                self.invalidate(suffix)
                known.discard(suffix)
            for suffix in known:
                self.notify(suffix)

    async def start(self):
        self.unsubs.append(await mqtt.async_subscribe(self.hass, "tactula/+/status", self.status, qos=0))
        self.unsubs.append(await mqtt.async_subscribe(
            self.hass, "tactula/+/extensions/advanced-timers/state", self.state, qos=0))
        self.unsubs.append(mqtt.async_subscribe_connection_status(self.hass, self.connection))
        self.unsubs.append(async_track_time_interval(self.hass, self.expire, timedelta(seconds=1)))

    @callback
    def close(self):
        self.closed = True
        if self.mirror_task is not None:
            self.mirror_task.cancel()
        self.online.clear()
        self.status_known.clear()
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
            if action in START_ACTIONS and len(snap.records) >= 6:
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
