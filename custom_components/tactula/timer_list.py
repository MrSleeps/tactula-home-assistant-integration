"""Native Assist timer lists backed by the device's authoritative state."""
import asyncio
from datetime import timedelta

from homeassistant.components.timer_list import (
    TimerItem, TimerListEntity, TimerListEntityFeature, TimerListEventType, TimerStatus,
)
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er, device_registry as dr
from homeassistant.util import dt as dt_util


# Entity.__init_subclass__ in HA wraps _attr_supported_features on each
# concrete entity type. Share the raw enum mask, never the wrapped class attr.
TIMER_FEATURES = (
    TimerListEntityFeature.CREATE_TIMER | TimerListEntityFeature.PAUSE_TIMER
    | TimerListEntityFeature.CANCEL_TIMER | TimerListEntityFeature.ADD_TIME
    | TimerListEntityFeature.REMOVE_TIMER | TimerListEntityFeature.FINISH_TIMER
)


async def async_setup_entry(hass, entry, async_add_entities):
    hub = entry.runtime_data

    @callback
    def discover(suffix):
        if suffix not in hub.entities and hub.fresh(suffix) is not None:
            device = hub.device(suffix)
            if device is None:
                return
            entity = TactulaTimerList(hub, suffix, device)
            hub.entities[suffix] = entity
            async_add_entities([entity])

    @callback
    def discover_aliases(_suffix=None):
        # Explicit opt-in avoids taking over unrelated Assist satellites.
        for device_id in entry.options.get("satellites", []):
            if device_id in hub.aliases:
                continue
            device = dr.async_get(hass).async_get(device_id)
            if device is None or device.disabled_by or hub.room_owner(device_id) is None:
                continue
            existing = er.async_entries_for_device(er.async_get(hass), device_id, include_disabled_entities=False)
            # Do not compete with a pre-existing native timer list or a Tactula.
            if any(e.domain == "timer_list" and e.platform != "tactula" for e in existing):
                continue
            if any(hub.matches_device_id(suffix, device_id) for suffix in hub.states):
                continue
            entity = SatelliteTimerList(hub, device)
            hub.aliases[device_id] = entity
            async_add_entities([entity])

    hub.listeners.append(discover_aliases)
    entry.async_on_unload(lambda: hub.listeners.remove(discover_aliases))
    hub.listeners.append(discover)
    entry.async_on_unload(lambda: hub.listeners.remove(discover))
    for suffix in tuple(hub.states):
        discover(suffix)
    discover_aliases()


class TactulaTimerList(TimerListEntity):
    _attr_has_entity_name = True
    _attr_name = "Advanced Timers"
    _attr_icon = "mdi:timer-outline"
    _attr_supported_features = TIMER_FEATURES

    def __init__(self, hub, suffix, device):
        super().__init__()
        self.hub = hub
        self.suffix = suffix
        self._attr_unique_id = f"{suffix}_advanced_timers"
        # Same cross-entry entity attachment used by HA Template and other
        # helper integrations. DeviceInfo would create a *new* owned device.
        self.device_entry = device
        self._items = {}
        self._cancelled = {}
        self._instance = None
        self._lock = asyncio.Lock()
        self._operation = None
        self._loaded = False

    @property
    def available(self):
        return self.hub.fresh(self.suffix) is not None

    @property
    def timers(self):
        if not self.available:
            return []
        return list(self._items.values()) + list(self._cancelled.values())

    @property
    def extra_state_attributes(self):
        snapshot = self.hub.fresh(self.suffix)
        return {"remote_control_enabled": bool(snapshot and snapshot.enabled)}

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._loaded = True
        self.hub.listeners.append(self._changed)
        self.async_on_remove(lambda: self.hub.listeners.remove(self._changed))
        self._changed(self.suffix)
        self.hub.label_legacy_device(self.suffix)

    async def async_will_remove_from_hass(self):
        self._loaded = False
        await super().async_will_remove_from_hass()

    @callback
    def _changed(self, suffix):
        if suffix != self.suffix or not self._loaded:
            return
        snapshot = self.hub.fresh(suffix)
        if snapshot is not None and self.registry_entry is not None:
            # If the MQTT config entry/device was removed and recreated while
            # Tactula remained loaded, reattach without changing entity ID or
            # user options. Normal registration already migrates v0.1.0.
            device = self.hub.device(suffix)
            if device is not None and self.registry_entry.device_id != device.id:
                er.async_get(self.hass).async_update_entity(
                    self.entity_id, device_id=device.id
                )
        if snapshot is None:
            self._items.clear()
            self._cancelled.clear()
            self._instance = None
            self.async_write_ha_state()
            return
        now = dt_util.utcnow()
        initial = self._instance != snapshot.instance
        if initial:
            self._items.clear()
            self._cancelled.clear()
        self._instance = snapshot.instance
        previous = self._items
        current = {}
        events = []
        for record in snapshot.records:
            key = f"{snapshot.instance}:{record.id}"
            old = previous.get(key)
            status = {"running": TimerStatus.ACTIVE, "paused": TimerStatus.PAUSED,
                      "finished": TimerStatus.FINISHED}[record.state]
            item = TimerItem(
                timer_id=key, name=record.name, status=status,
                created_at=old.created_at if old else now,
                created_duration=timedelta(seconds=record.original),
                total_duration=timedelta(seconds=record.total),
                finishes_at=now + timedelta(seconds=record.remaining) if status == TimerStatus.ACTIVE else None,
                paused_remaining=timedelta(seconds=record.remaining) if status == TimerStatus.PAUSED else None,
                ended_at=(old.ended_at if old and old.ended_at else now) if status == TimerStatus.FINISHED else None,
            )
            current[key] = item
            if initial:
                continue
            if old is None:
                events.append((TimerListEventType.CREATED, item, None))
            elif old.status != item.status:
                kind = {TimerStatus.PAUSED: TimerListEventType.PAUSED,
                        TimerStatus.ACTIVE: TimerListEventType.UNPAUSED,
                        TimerStatus.FINISHED: TimerListEventType.FINISHED}[item.status]
                events.append((kind, item, None))
            elif item.status in (TimerStatus.ACTIVE, TimerStatus.PAUSED):
                delta = item.remaining_at(now) - old.remaining_at(now)
                # The scoped command has an exact requested delta. Unsolicited
                # local changes are detected from the sampled remaining time.
                if (self._operation and self._operation[0] == key
                    and self._operation[1] == "adjust" and snapshot.ack == self._operation[3]
                    and snapshot.ack_ok):
                    delta = timedelta(seconds=self._operation[2])
                    events.append((TimerListEventType.TIME_CHANGED, item, delta))
                    self._operation = None
                elif abs(delta.total_seconds()) > 3 and not (self._operation and self._operation[0] == key and self._operation[1] == "adjust"):
                    events.append((TimerListEventType.TIME_CHANGED, item,
                                   timedelta(seconds=round(delta.total_seconds()))))
        for key, old in previous.items():
            if key in current:
                continue
            if self._operation and self._operation[0] == key and self._operation[1] == "remove":
                events.append((TimerListEventType.REMOVED, old, None))
            elif old.status in (TimerStatus.ACTIVE, TimerStatus.PAUSED):
                old.status = TimerStatus.CANCELLED
                old.ended_at = now
                old.finishes_at = old.paused_remaining = None
                self._cancelled[key] = old
                events.append((TimerListEventType.CANCELLED, old, None))
            else:
                events.append((TimerListEventType.REMOVED, old, None))
        while len(self._cancelled) > 6:
            key = next(iter(self._cancelled))
            events.append((TimerListEventType.REMOVED, self._cancelled.pop(key), None))
        self._items = current
        self.async_write_ha_state()
        for kind, item, delta in events:
            self._notify(kind, item, delta)

    def _get(self, timer_id):
        if not self.available:
            raise ServiceValidationError("Tactula timer module is unavailable")
        if item := self._items.get(timer_id) or self._cancelled.get(timer_id):
            return item
        raise ServiceValidationError(translation_domain="timer_list", translation_key="timer_not_found")

    async def async_create_timer(self, *, name, duration, scope=None):
        seconds = duration.total_seconds()
        if not seconds.is_integer() or not 1 <= seconds <= 86399:
            raise ServiceValidationError("Duration must be 1–86399 whole seconds")
        async with self._lock:
            current = self.hub.fresh(self.suffix)
            if current is None:
                raise ServiceValidationError("Tactula timer module is unavailable")
            scope = scope or current.default_scope
            if scope not in ("local", "room", "global"):
                raise ServiceValidationError("Invalid timer scope")
            if scope != "local" and not current.shared:
                raise ServiceValidationError("Update the Tactula firmware and Advanced Timers for shared timers")
            # Legacy owners advertise no shared support; preserve start_id.
            action = "start_id" if scope == "local" else f"start_{scope}_id"
            snap = await self.hub.send(self.suffix, action, name or "", int(seconds))
            return f"{snap.instance}:{snap.ack_id}"

    async def _control(self, timer_id, action, *, permitted=None, number=0, operation=None):
        async with self._lock:
            item = self._get(timer_id)
            if permitted is not None and item.status not in permitted:
                return
            if item.status == TimerStatus.CANCELLED:
                if action == "cancel_id" and operation == "remove":
                    self._cancelled.pop(timer_id)
                    self._notify(TimerListEventType.REMOVED, item)
                return
            instance, key = (int(value) for value in timer_id.split(":"))
            self._operation = (timer_id, operation, -number if action == "subtract_seconds_id" else number, None)
            try:
                await self.hub.send(self.suffix, action, key, number, expected_instance=instance,
                                    on_token=self._set_token)
            finally:
                self._operation = None

    def _set_token(self, token):
        if self._operation:
            self._operation = (*self._operation[:3], token)

    async def async_pause_timer(self, timer_id):
        await self._control(timer_id, "pause_id", permitted=(TimerStatus.ACTIVE,))

    async def async_unpause_timer(self, timer_id):
        await self._control(timer_id, "resume_id", permitted=(TimerStatus.PAUSED,))

    async def async_cancel_timer(self, timer_id):
        await self._control(timer_id, "cancel_id", permitted=(TimerStatus.ACTIVE, TimerStatus.PAUSED))

    async def async_finish_timer(self, timer_id):
        await self._control(timer_id, "finish_id", permitted=(TimerStatus.ACTIVE, TimerStatus.PAUSED))

    async def async_remove_timer(self, timer_id):
        await self._control(timer_id, "cancel_id", operation="remove")

    async def async_add_time(self, timer_id, duration):
        seconds = duration.total_seconds()
        if not seconds.is_integer() or abs(seconds) > 86399:
            raise ServiceValidationError("Adjustment must be whole seconds within 23:59:59")
        if seconds == 0:
            self._get(timer_id)
            return
        # Signed delta for the event; the wire number is always positive.
        await self._control(timer_id, "add_seconds_id" if seconds > 0 else "subtract_seconds_id",
                            permitted=(TimerStatus.ACTIVE, TimerStatus.PAUSED), number=int(abs(seconds)),
                            operation="adjust")

    async def async_restart_timer(self, timer_id):
        await self._control(timer_id, "restart_id", operation="remove")


class SatelliteTimerList(TimerListEntity):
    """Explicit satellite alias; commands are delegated, never run locally."""
    _attr_has_entity_name = True
    _attr_name = "Room timers"
    _attr_icon = "mdi:timer-outline"
    _attr_supported_features = TIMER_FEATURES

    def __init__(self, hub, device):
        super().__init__()
        self.hub = hub
        self.device_entry = device
        self.device_id = device.id
        self._attr_unique_id = f"satellite_{device.id}_room_timers"

    @property
    def owner(self):
        return self.hub.entities.get(self.hub.room_owner(self.device_id))

    @property
    def available(self):
        return bool(self.owner and self.owner.available)

    @property
    def timers(self):
        return self.owner.timers if self.available else []

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.hub.listeners.append(self._changed)
        self.async_on_remove(lambda: self.hub.listeners.remove(self._changed))

    @callback
    def _changed(self, _suffix):
        self.async_write_ha_state()

    def _owner(self):
        if not self.available:
            raise ServiceValidationError("No unambiguous primary Tactula in this room")
        return self.owner

    async def async_create_timer(self, *, name, duration):
        return await self._owner().async_create_timer(name=name, duration=duration)

    async def async_pause_timer(self, timer_id):
        await self._owner().async_pause_timer(timer_id)

    async def async_unpause_timer(self, timer_id):
        await self._owner().async_unpause_timer(timer_id)

    async def async_cancel_timer(self, timer_id):
        await self._owner().async_cancel_timer(timer_id)

    async def async_finish_timer(self, timer_id):
        await self._owner().async_finish_timer(timer_id)

    async def async_remove_timer(self, timer_id):
        await self._owner().async_remove_timer(timer_id)

    async def async_add_time(self, timer_id, duration):
        await self._owner().async_add_time(timer_id, duration)

    async def async_restart_timer(self, timer_id):
        await self._owner().async_restart_timer(timer_id)
