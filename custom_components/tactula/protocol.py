"""Bounded, dependency-free MQTT wire contract."""
from dataclasses import dataclass
import json
import re
import time
import uuid

ID = re.compile(r"[0-9a-f]{6}")
TOKEN = re.compile(r"[0-9a-f]{32}")
MAX_SECONDS = 86399
ACTIONS = {"start_id", "pause_id", "resume_id", "cancel_id", "restart_id",
           "finish_id", "add_seconds_id", "subtract_seconds_id"}


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def device_from_topic(topic, tail):
    parts = topic.split("/")
    if len(parts) == len(tail) + 2 and parts[0] == "tactula" and ID.fullmatch(parts[1]) and parts[2:] == tail:
        return parts[1]
    return None


@dataclass(frozen=True)
class Record:
    id: int
    name: str
    state: str
    remaining: int
    total: int
    original: int


@dataclass(frozen=True)
class Snapshot:
    instance: int
    enabled: bool
    records: tuple[Record, ...]
    ack: str | None = None
    ack_ok: bool = False
    ack_id: int = 0


def decode(payload):
    """Reject malformed or unknown versions atomically."""
    try:
        if not isinstance(payload, str) or len(payload.encode()) > 4096:
            return None
        data = json.loads(payload)
        if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
            return None
        instance, enabled, rows = data.get("instance"), data.get("enabled"), data.get("records")
        if not integer(instance, 1, 2**32 - 1) or type(enabled) is not bool or not isinstance(rows, list) or len(rows) > 6:
            return None
        records = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                return None
            key, name, state = row.get("id"), row.get("name"), row.get("state")
            remain, total, original = row.get("value"), row.get("total"), row.get("original")
            if (not integer(key, 1, 2**32 - 1) or key in seen or not isinstance(name, str)
                or "\x00" in name or not 1 <= len(name.encode()) <= 48
                or state not in ("running", "paused", "finished")
                or not integer(remain, 0, MAX_SECONDS)
                or not integer(total, 1, MAX_SECONDS)
                or not integer(original, 1, total) or remain > total
                or (state == "finished" and remain != 0)):
                return None
            seen.add(key)
            records.append(Record(key, name, state, remain, total, original))
        ack = data.get("ack")
        ok, ack_id = data.get("ack_ok", False), data.get("ack_id", 0)
        if ack is not None and (not isinstance(ack, str) or not TOKEN.fullmatch(ack)
                                or type(ok) is not bool or not integer(ack_id, 0, 2**32 - 1)):
            return None
        return Snapshot(instance, enabled, tuple(records), ack, ok, ack_id)
    except (ValueError, UnicodeError, TypeError, RecursionError):
        return None


def command(instance, action, target, number=0, *, token=None, now=None):
    """Return correlation token and the scoped command payload."""
    if action not in ACTIONS or not integer(instance, 1, 2**32 - 1):
        raise ValueError("Invalid command")
    if action == "start_id":
        if not isinstance(target, str):
            raise ValueError("Timer name must be text")
        target = target.strip(" \t\r\n")
        if "\x00" in target or len(target.encode()) > 48:
            raise ValueError("Timer name must fit 48 UTF-8 bytes")
    elif not integer(target, 1, 2**32 - 1):
        raise ValueError("Invalid timer run")
    if action in ("start_id", "add_seconds_id", "subtract_seconds_id"):
        if not integer(number, 1, MAX_SECONDS):
            raise ValueError("Duration must be 1–86399 whole seconds")
    elif number != 0:
        raise ValueError("Unexpected duration")
    token = token or uuid.uuid4().hex
    if not TOKEN.fullmatch(token):
        raise ValueError("Invalid request token")
    return token, json.dumps({"action": action, "text": f"{instance}:{token}:{target}",
                              "number": number, "sent_at": int(time.time() if now is None else now)},
                             ensure_ascii=False, separators=(",", ":"))
