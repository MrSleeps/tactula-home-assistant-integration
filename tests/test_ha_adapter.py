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
    from custom_components.tactula.timer_list import TactulaTimerList
    from homeassistant.components.timer_list import TimerStatus
    from homeassistant.exceptions import HomeAssistantError, ServiceValidationError


@skipUnless(HA, "Home Assistant 2026.12.2 / Python 3.14 required")
class AdapterTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hub = Hub(Mock())
        self.hub.device = Mock(return_value=SimpleNamespace(id="registry-id"))
        self.hub.online.add("909dd0")
        self.topic = "tactula/909dd0/extensions/advanced-timers/state"
        self.snapshot = {"version": 1, "instance": 123, "enabled": True, "records": []}
        self.feed()
        self.entity = TactulaTimerList(self.hub, "909dd0")
        self.entity.async_write_ha_state = Mock()
        self.entity._notify = Mock()
        self.entity._loaded = True
        self.hub.listeners.append(self.entity._changed)
        self.entity._changed("909dd0")

    def feed(self, *, retain=False):
        self.hub.state(SimpleNamespace(topic=self.topic, retain=retain, payload=json.dumps(self.snapshot)))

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
