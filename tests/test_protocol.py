"""Wire tests run without Home Assistant or a broker."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "tactula"))
from protocol import command, decode, device_from_topic


def fixture():
    return {"version": 1, "instance": 123, "enabled": True, "records": [
        {"id": 1, "name": "Pasta", "state": "running", "value": 899, "total": 900, "original": 900}
    ], "ack": "a" * 32, "ack_ok": True, "ack_id": 1}


class ProtocolTests(unittest.TestCase):
    def test_valid_snapshot(self):
        snap = decode(json.dumps(fixture()))
        self.assertEqual(snap.records[0].remaining, 899)
        self.assertEqual(snap.ack_id, 1)
        self.assertTrue(snap.ack_ok)

    def test_invalid_snapshots(self):
        variants = [
            {"version": 2}, {"version": True}, {"instance": 0}, {"enabled": 1},
            {"records": [fixture()["records"][0]] * 2}, {"records": None},
            {"ack": "bad"}, {"ack_ok": 1}, {"ack_id": -1},
        ]
        for change in variants:
            with self.subTest(change=change):
                self.assertIsNone(decode(json.dumps(fixture() | change)))
        for key, value in [("name", "é" * 25), ("id", True), ("state", "unknown"),
                           ("value", -1), ("value", 901), ("total", 0), ("original", 901)]:
            data = fixture()
            data["records"][0][key] = value
            self.assertIsNone(decode(json.dumps(data)))
        for payload in ("{", "[]", "x" * 4097, '{"x":"\\ud800"}', None):
            self.assertIsNone(decode(payload))

    def test_commands(self):
        token, payload = command(123, "start_id", " Pasta ", 900, token="b"*32, now=1234)
        self.assertEqual(json.loads(payload), {"action": "start_id", "text": f"123:{token}:Pasta",
                                                "number": 900, "sent_at": 1234})
        token, payload = command(123, "pause_id", 7, token="c"*32, now=2345)
        self.assertEqual(json.loads(payload)["text"], f"123:{token}:7")
        for args in [(0,"start_id","x",1),(1,"start_id","é"*25,1),(1,"start_id","x",0),
                     (1,"pause_id",0,0),(1,"pause_id",1,1),(1,"start_id","a",86400),
                     (1,"start_id","a",True),(1,"unknown",1,0)]:
            with self.assertRaises(ValueError):
                command(*args)

    def test_topics(self):
        self.assertEqual(device_from_topic("tactula/909dd0/status", ["status"]), "909dd0")
        for topic in ("tactula/bedroom/status", "tactula/909dd0/status/a", "other/909dd0/status"):
            self.assertIsNone(device_from_topic(topic, ["status"]))


if __name__ == "__main__":
    unittest.main()
