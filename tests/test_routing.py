import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).parents[1] / "custom_components" / "tactula"
def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

protocol = load("protocol")
routing = load("routing")

def snap(instance=1, rows=(), primary=False):
    return protocol.Snapshot(instance, True, tuple(rows), primary=primary, mirrors=True, shared=True)

def row(id, scope, name="Tea", remaining=20):
    return protocol.Record(id, name, "running", remaining, 60, 60, scope)

class RoutingTests(unittest.TestCase):
    def test_room_primary_is_unambiguous(self):
        devices = {"aaaaaa": ("bedroom", snap(primary=True)), "bbbbbb": ("bedroom", snap()),
                   "cccccc": ("office", snap())}
        self.assertEqual(routing.primary_for("bedroom", devices), "aaaaaa")
        self.assertEqual(routing.primary_for("office", devices), "cccccc")
        devices["bbbbbb"] = ("bedroom", snap(primary=True))
        self.assertIsNone(routing.primary_for("bedroom", devices))
        self.assertIsNone(routing.primary_for(None, devices))

    def test_local_room_global_and_owner_exclusion(self):
        devices = {"aaaaaa": ("bedroom", snap(3, [row(1,"local"), row(2,"room"), row(3,"global")])),
                   "bbbbbb": ("bedroom", snap()), "cccccc": ("office", snap()),
                   "dddddd": (None, snap())}
        self.assertEqual([x["key"] for x in routing.projected("bbbbbb", devices)], ["aaaaaa:3:2", "aaaaaa:3:3"])
        for receiver in ("cccccc", "dddddd"):
            self.assertEqual([x["key"] for x in routing.projected(receiver, devices)], ["aaaaaa:3:3"])
        self.assertEqual(routing.projected("aaaaaa", devices), [])
        del devices["aaaaaa"]
        self.assertEqual(routing.projected("bbbbbb", devices), [])

    def test_projection_limits_and_target_instance(self):
        devices = {"aaaaaa": ("bedroom", snap(123, [row(i,"global", "é"*24, i) for i in range(1,7)])),
                   "bbbbbb": ("office", snap(456, [row(7,"global")])),
                   "cccccc": ("hall", snap(999))}
        payload = routing.mirror_payload("cccccc", devices, now=100)
        self.assertLessEqual(len(payload.encode()), 2048)
        decoded = json.loads(payload)
        self.assertEqual(decoded["instance"],999)
        self.assertEqual(decoded["sent_at"],100)
        self.assertEqual(len(decoded["records"]),6)

    def test_decode_scope_and_reject_malformed_requests(self):
        data = {"version":1,"instance":1,"enabled":True,"default_scope":"room","primary":True,"mirrors":True,
                "records":[{"id":3,"name":"Tea","state":"running","value":25,"total":60,"original":60,"scope":"global"}],
                "request":{"id":7,"key":"bbbbbb:2:4","action":"add_seconds_id","number":60}}
        result = protocol.decode(json.dumps(data))
        self.assertTrue(result.shared)
        self.assertEqual(result.records[0].scope,"global")
        self.assertEqual(result.request,(7,"bbbbbb:2:4","add_seconds_id",60))
        data["request"]["number"]=59
        self.assertIsNone(protocol.decode(json.dumps(data)))
        del data["request"]
        data["records"][0]["scope"]="unknown"
        self.assertIsNone(protocol.decode(json.dumps(data)))

    def test_scoped_start_command(self):
        for scope in ("room","global","local"):
            token, body = protocol.command(42, f"start_{scope}_id", "Tea", 60, now=100)
            self.assertEqual(json.loads(body)["action"],f"start_{scope}_id")
            self.assertEqual(json.loads(body)["text"],f"42:{token}:Tea")
