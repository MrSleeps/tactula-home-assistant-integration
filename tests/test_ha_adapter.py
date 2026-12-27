"""HA adapter tests with actual core types and an in-process mocked MQTT broker."""
import asyncio
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch

try:
    import homeassistant  # noqa: F401
except ImportError:
    HA = False
else:
    HA = True
    from custom_components.tactula.hub import Hub
    from custom_components.tactula.timer_list import SatelliteTimerList, TactulaTimerList, async_setup_entry
    from homeassistant.helpers.entity_platform import EntityPlatform
    from homeassistant.components.timer_list import TimerStatus
    from homeassistant.exceptions import HomeAssistantError, ServiceValidationError


@skipUnless(HA, "Home Assistant 2026.12.2 / Python 3.14 required")
class AdapterTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hub = Hub(Mock(), "tactula-entry")
        self.hub.device = Mock(return_value=SimpleNamespace(id="registry-id"))
        self.hub.online.add("909dd0")
        self.topic = "tactula/909dd0/extensions/advanced-timers/state"
        self.snapshot = {"version": 1, "instance": 123, "enabled": True, "records": []}
        self.feed()
        self.entity = TactulaTimerList(self.hub, "909dd0", self.hub.device("909dd0"))
        self.entity.async_write_ha_state = Mock()
        self.entity._notify = Mock()
        self.entity._loaded = True
        self.hub.listeners.append(self.entity._changed)
        self.entity._changed("909dd0")

    def feed(self, *, retain=False):
        self.hub.state(SimpleNamespace(topic=self.topic, retain=retain, payload=json.dumps(self.snapshot)))

    async def test_satellite_alias_features_and_delegation(self):
        self.hub.entities["909dd0"] = self.entity
        self.hub.room_owner = Mock(return_value="909dd0")
        alias = SatelliteTimerList(self.hub, SimpleNamespace(id="dot-id"))
        self.assertEqual(alias.supported_features, self.entity.supported_features)
        self.assertTrue(alias.available)
        self.entity.async_create_timer = AsyncMock(return_value="123:1")
        self.assertEqual(await alias.async_create_timer(name="Tea", duration=timedelta(seconds=60)), "123:1")
        self.entity.async_create_timer.assert_awaited_once_with(name="Tea", duration=timedelta(seconds=60))

    async def test_start_and_pause_confirmed(self):
        async def publish(_hass, topic, payload, **kwargs):
            self.assertEqual(topic, "tactula/909dd0/extensions/advanced-timers/set")
            self.assertFalse(kwargs["retain"])
            data = json.loads(payload)
            instance, token, target = data["text"].split(":", 2)
            self.assertEqual(instance, "123")
            if data["action"] == "start_id":
                self.snapshot["records"] = [{"id": 1, "name": target, "state": "running",
                                              "value": 60, "total": 60, "original": 60}]
            else:
                self.assertEqual(data["action"], "pause_id")
                self.snapshot["records"][0]["state"] = "paused"
            self.snapshot.update(ack=token, ack_ok=True, ack_id=1)
            self.feed()
        with patch("custom_components.tactula.hub.mqtt.is_connected", return_value=True), \
             patch("custom_components.tactula.hub.mqtt.async_publish", side_effect=publish):
            key = await self.entity.async_create_timer(name="Tea", duration=timedelta(seconds=60))
            self.assertEqual(key, "123:1")
            self.assertEqual(self.entity.timers[0].status, TimerStatus.ACTIVE)
            await self.entity.async_pause_timer(key)
            self.assertEqual(self.entity.timers[0].status, TimerStatus.PAUSED)

    async def test_rejected_disabled_and_offline(self):
        async def reject(_hass, _topic, payload, **kwargs):
            token = json.loads(payload)["text"].split(":")[1]
            self.snapshot.update(ack=token, ack_ok=False, ack_id=0)
            self.feed()
        with patch("custom_components.tactula.hub.mqtt.is_connected", return_value=True), \
             patch("custom_components.tactula.hub.mqtt.async_publish", side_effect=reject):
            with self.assertRaises(ServiceValidationError):
                await self.entity.async_create_timer(name="Tea", duration=timedelta(seconds=60))
            self.snapshot["enabled"] = False
            self.feed()
            with self.assertRaises(ServiceValidationError):
                await self.entity.async_create_timer(name="Tea", duration=timedelta(seconds=60))
        self.hub.status(SimpleNamespace(topic="tactula/909dd0/status", payload="offline"))
        self.assertFalse(self.entity.available)
        self.assertEqual(self.entity.timers, [])

    async def test_timeout_and_retained_state(self):
        self.snapshot["instance"] = 456
        self.feed(retain=True)
        self.assertEqual(self.hub.fresh("909dd0").instance, 123)
        with patch("custom_components.tactula.hub.mqtt.is_connected", return_value=True), \
             patch("custom_components.tactula.hub.mqtt.async_publish", new_callable=AsyncMock), \
             patch("custom_components.tactula.hub.COMMAND_TIMEOUT", 0.01):
            with self.assertRaises(HomeAssistantError):
                await self.entity.async_create_timer(name="Tea", duration=timedelta(seconds=60))
        self.assertFalse(self.hub.pending)


@skipUnless(HA, "Home Assistant 2026.12.2 / Python 3.14 required")
class IdentityTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = Mock()
        self.hass.config_entries.async_entries.return_value = [
            SimpleNamespace(entry_id="mqtt-entry", disabled_by=None)
        ]
        self.hub = Hub(self.hass, "tactula-entry")
        self.bedroom = SimpleNamespace(id="bedroom", disabled_by=None, name="Firmware Bedroom",
                                       name_by_user="Bedroom Tactula", area_id="bedroom-area")
        self.office = SimpleNamespace(id="office", disabled_by=None, name="Office Tactula",
                                      name_by_user=None, area_id="office-area")
        self.legacy = SimpleNamespace(id="legacy", disabled_by=None, name="Tactula",
                                      name_by_user=None, area_id=None)
        self.entries = {
            (("mqtt", "tactula_eec3f7"), "mqtt-entry"): self.bedroom,
            (("mqtt", "tactula_909dd0"), "mqtt-entry"): self.office,
            (("mqtt", "tactula_eec3f7"), "tactula-entry"): self.legacy,
        }
        self.registry = Mock()
        self.registry.async_get_device_by_identifier.side_effect = lambda key, entry: self.entries.get((key, entry))
        self.registry_patch = patch("custom_components.tactula.hub.dr.async_get", return_value=self.registry)
        self.registry_patch.start()
        self.addCleanup(self.registry_patch.stop)

    def state(self, suffix):
        self.hub.state(SimpleNamespace(
            topic=f"tactula/{suffix}/extensions/advanced-timers/state",
            retain=False, payload=json.dumps({"version": 1, "instance": 123, "enabled": True, "records": []})
        ))

    def online(self, suffix):
        self.hub.status(SimpleNamespace(topic=f"tactula/{suffix}/status", payload="online"))

    async def test_reuses_exact_mqtt_device_and_keeps_overrides(self):
        entity = TactulaTimerList(self.hub, "eec3f7", self.hub.device("eec3f7"))
        self.assertIsNone(entity.device_info)
        # Exercise HA's actual device selection method, not a fake merge.
        attached = EntityPlatform._async_get_entity_device(Mock(), entity, "tactula-entry", None)
        self.assertIs(attached, self.bedroom)
        self.assertEqual(attached.name_by_user, "Bedroom Tactula")
        self.assertEqual(attached.area_id, "bedroom-area")
        self.assertEqual(entity.unique_id, "eec3f7_advanced_timers")
        self.registry.async_get_or_create_from_info.assert_not_called()
        self.registry.async_update_device.assert_not_called()

    async def test_discovery_orders_and_multiple_devices(self):
        entry = Mock(runtime_data=self.hub, options={})
        add = Mock()
        await async_setup_entry(self.hass, entry, add)
        del self.entries[(("mqtt", "tactula_eec3f7"), "mqtt-entry")]
        self.state("eec3f7")
        self.online("eec3f7")
        self.assertIsNone(self.hub.fresh("eec3f7"))
        add.assert_not_called()
        self.entries[(("mqtt", "tactula_eec3f7"), "mqtt-entry")] = self.bedroom
        self.hub.expire(None)
        self.online("909dd0")
        self.state("909dd0")
        self.state("eec3f7")
        self.assertEqual(add.call_count, 2)
        self.assertIs(self.hub.entities["eec3f7"].device_entry, self.bedroom)
        self.assertIs(self.hub.entities["909dd0"].device_entry, self.office)
        self.assertNotEqual(self.hub.entities["eec3f7"].unique_id, self.hub.entities["909dd0"].unique_id)

    async def test_old_action_targets_and_absent_or_disabled_source(self):
        self.assertTrue(self.hub.matches_device_id("eec3f7", "bedroom"))
        self.assertTrue(self.hub.matches_device_id("eec3f7", "legacy"))
        self.assertFalse(self.hub.matches_device_id("909dd0", "legacy"))
        self.bedroom.disabled_by = "user"
        self.assertIsNone(self.hub.device("eec3f7"))
        self.assertFalse(self.hub.matches_device_id("eec3f7", "legacy"))

    async def test_legacy_label_preserves_user_metadata(self):
        with patch("custom_components.tactula.hub.er.async_get"), \
             patch("custom_components.tactula.hub.er.async_entries_for_device", return_value=[]):
            self.hub.label_legacy_device("eec3f7")
            self.registry.async_update_device.assert_called_once_with("legacy", name="Bedroom Tactula (legacy)")
            self.registry.async_update_device.reset_mock()
            self.legacy.name_by_user = "My custom name"
            self.legacy.area_id = "custom-area"
            self.hub.label_legacy_device("eec3f7")
            self.registry.async_update_device.assert_not_called()
            self.registry.async_remove_device.assert_not_called()

    async def test_reattach_registry_entity_after_mqtt_recreation(self):
        self.online("eec3f7")
        self.state("eec3f7")
        entity = TactulaTimerList(self.hub, "eec3f7", self.bedroom)
        entity.hass = self.hass
        entity.entity_id = "timer_list.tactula_advanced_timers"
        entity.registry_entry = SimpleNamespace(device_id="legacy")
        entity._loaded = True
        entity.async_write_ha_state = Mock()
        entity._notify = Mock()
        with patch("custom_components.tactula.timer_list.er.async_get") as registry:
            entity._changed("eec3f7")
            registry.return_value.async_update_entity.assert_called_once_with(
                "timer_list.tactula_advanced_timers", device_id="bedroom")
        self.registry.async_update_device.assert_not_called()

    async def test_all_mqtt_devices_discovered_without_timer_module(self):
        from custom_components.tactula.binary_sensor import async_setup_entry as setup_connection

        extra = SimpleNamespace(id="p4", disabled_by=None, name="Big display",
                                name_by_user=None, area_id=None)
        printer = SimpleNamespace(id="printer", disabled_by=None, name="Printer",
                                  name_by_user=None, area_id=None)
        pairs = {"eec3f7": self.bedroom, "909dd0": self.office,
                 "ee710d": extra, "f6b3fc": printer}
        for suffix, device in pairs.items():
            device.identifiers = {("mqtt", f"tactula_{suffix}")}
            self.entries[(("mqtt", f"tactula_{suffix}"), "mqtt-entry")] = device
        unrelated = SimpleNamespace(identifiers={("mqtt", "tactula_not_a_device")})
        self.legacy.via_device_id = None
        self.legacy.name_by_user = "Keep legacy name"
        self.legacy.area_id = "keep-area"
        registered = []
        def create(**kwargs):
            identifier = next(iter(kwargs["identifiers"]))
            linked = SimpleNamespace(id=f"linked-{identifier[1]}", area_id=None,
                                     via_device_id=kwargs["via_device_id"],
                                     name=kwargs["name"], name_by_user=None)
            self.entries[(identifier, "tactula-entry")] = linked
            registered.append(linked)
            return linked
        def update(device_id, **changes):
            device = next(d for d in self.entries.values() if d.id == device_id)
            for key, value in changes.items():
                setattr(device, key, value)
            return device
        self.registry.async_get_or_create.side_effect = create
        self.registry.async_update_device.side_effect = update
        add = Mock()
        entry = Mock(runtime_data=self.hub)
        self.online("eec3f7")  # status before platform setup
        self.online("abcdef")  # status without a registered device is not discovery
        with patch("custom_components.tactula.binary_sensor.dr.async_entries_for_config_entry",
                   return_value=[*pairs.values(), unrelated]):
            await setup_connection(self.hass, entry, add)
            scan = self.hass.bus.async_listen.call_args.args[1]
            scan()
            self.assertEqual(add.call_count, 4)
            self.assertEqual(len(registered), 3)
            self.assertEqual(self.legacy.via_device_id, self.bedroom.id)
            self.assertEqual(self.legacy.name_by_user, "Keep legacy name")
            self.assertEqual(self.legacy.area_id, "keep-area")
            self.assertEqual(self.bedroom.name_by_user, "Bedroom Tactula")
            self.assertEqual(self.bedroom.area_id, "bedroom-area")
            entities = {call.args[0][0].suffix: call.args[0][0] for call in add.call_args_list}
            self.assertIs(entities["eec3f7"].device_entry, self.legacy)
            self.assertTrue(entities["eec3f7"].available)
            self.assertTrue(entities["eec3f7"].is_on)
            self.assertFalse(entities["909dd0"].available)
            self.assertFalse(self.hub.entities)
            self.online("909dd0")
            self.assertTrue(entities["909dd0"].is_on)
            self.hub.status(SimpleNamespace(topic="tactula/909dd0/status", payload="offline"))
            self.assertTrue(entities["909dd0"].available)
            self.assertFalse(entities["909dd0"].is_on)
            self.hub.connection(False)
            self.assertFalse(entities["eec3f7"].available)
            # MQTT registry appears after platform setup; existing sensors aren't duplicated.
            late = SimpleNamespace(id="late", disabled_by=None, name="Late display",
                                  name_by_user=None, area_id=None,
                                  identifiers={("mqtt", "tactula_123456")})
            self.entries[(("mqtt", "tactula_123456"), "mqtt-entry")] = late
            with patch("custom_components.tactula.binary_sensor.dr.async_entries_for_config_entry",
                       return_value=[*pairs.values(), late]):
                scan()
                self.assertEqual(add.call_count, 5)
            self.registry.async_remove_device.assert_not_called()

    async def test_discovery_rejects_ambiguous_and_disabled_sources(self):
        from custom_components.tactula.binary_sensor import sources

        self.bedroom.identifiers = {("mqtt", "tactula_eec3f7")}
        self.office.identifiers = {("mqtt", "tactula_909dd0")}
        self.office.disabled_by = "user"
        self.hass.config_entries.async_entries.return_value.append(
            SimpleNamespace(entry_id="other-mqtt", disabled_by=None))
        self.entries[(("mqtt", "tactula_eec3f7"), "other-mqtt")] = SimpleNamespace(
            id="duplicate", disabled_by=None)
        with patch("custom_components.tactula.binary_sensor.dr.async_entries_for_config_entry",
                   return_value=[self.bedroom, self.office]):
            self.assertEqual(list(sources(self.hub)), [])
