"""Integration-owned connection diagnostics for MQTT-owned Tactula hardware."""
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity import EntityCategory

from .protocol import ID


def sources(hub):
    """Discover registered firmware identities, independent of module state."""
    registry = dr.async_get(hub.hass)
    suffixes = set()
    for entry in hub.hass.config_entries.async_entries("mqtt"):
        if entry.disabled_by:
            continue
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            for domain, identifier in device.identifiers:
                if domain == "mqtt" and identifier.startswith("tactula_"):
                    suffix = identifier.removeprefix("tactula_")
                    if ID.fullmatch(suffix):
                        suffixes.add(suffix)
    for suffix in sorted(suffixes):
        if (device := hub.device(suffix)) is not None:
            yield suffix, device


def linked_device(hub, suffix, source):
    """Register a logical integration device, never take ownership of hardware."""
    registry = dr.async_get(hub.hass)
    existing = hub.legacy_device(suffix)
    name = f"{source.name_by_user or source.name or f'Tactula {suffix}'} (integration)"
    # Same scoped identifier as v0.1.0 preserves legacy device IDs and targets.
    # MQTT still owns the physical display; the via link is cross-entry.
    if existing is None:
        linked = registry.async_get_or_create(
            config_entry_id=hub.entry_id,
            identifiers={("mqtt", f"tactula_{suffix}")},
            name=name,
            via_device_id=source.id,
        )
        if linked.area_id is None and source.area_id is not None:
            linked = registry.async_update_device(linked.id, area_id=source.area_id)
        return linked
    changes = {}
    if existing.via_device_id != source.id:
        changes["via_device_id"] = source.id
    # Preserve custom names/areas; replace only the old generated legacy label.
    if not existing.name_by_user and (not existing.name or existing.name.endswith(" (legacy)")
                                      or existing.name == "Tactula"):
        changes["name"] = name
    if changes:
        return registry.async_update_device(existing.id, **changes)
    return existing


async def async_setup_entry(hass, entry, async_add_entities):
    hub = entry.runtime_data
    entities = {}

    @callback
    def scan(_event=None):
        if hub.closed:
            return
        found = set()
        for suffix, source in sources(hub):
            found.add(suffix)
            linked = linked_device(hub, suffix, source)
            if suffix not in entities:
                entity = ConnectionSensor(hub, suffix, linked)
                entities[suffix] = entity
                async_add_entities([entity])
            else:
                entities[suffix].reattach(linked)
        for suffix in entities.keys() - found:
            entities[suffix].changed(suffix)

    entry.async_on_unload(hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, scan))
    scan()


class ConnectionSensor(BinarySensorEntity):
    """Retained firmware availability, not a claim that Advanced Timers is active."""
    _attr_has_entity_name = True
    _attr_name = "Connection"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, hub, suffix, linked):
        super().__init__()
        self.hub = hub
        self.suffix = suffix
        self.device_entry = linked
        self._attr_unique_id = f"{suffix}_integration_connection"
        self.loaded = False

    @property
    def available(self):
        return self.suffix in self.hub.status_known and self.hub.device(self.suffix) is not None

    @property
    def is_on(self):
        return self.suffix in self.hub.online

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.loaded = True
        self.hub.listeners.append(self.changed)
        self.async_on_remove(lambda: self.hub.listeners.remove(self.changed))

    async def async_will_remove_from_hass(self):
        self.loaded = False
        await super().async_will_remove_from_hass()

    @callback
    def changed(self, suffix):
        if self.loaded and suffix == self.suffix:
            self.async_write_ha_state()

    @callback
    def reattach(self, linked):
        if self.device_entry is None or self.device_entry.id != linked.id:
            self.device_entry = linked
            if self.loaded and self.registry_entry is not None:
                er.async_get(self.hass).async_update_entity(self.entity_id, device_id=linked.id)
        self.changed(self.suffix)
