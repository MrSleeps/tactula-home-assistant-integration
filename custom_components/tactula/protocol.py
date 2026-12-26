"""Bounded, dependency-free MQTT wire contract."""
from dataclasses import dataclass
import json
import re
import time
import uuid

ID = re.compile(r"[0-9a-f]{6}")
TOKEN = re.compile(r"[0-9a-f]{32}")
MAX_SECONDS = 86399
SCOPES = ("local", "room", "global")
START_ACTIONS = {"start_id", "start_local_id", "start_room_id", "start_global_id"}
ACTIONS = START_ACTIONS | { "pause_id", "resume_id", "cancel_id", "restart_id",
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
    scope: str = "local"


@dataclass(frozen=True)
class Snapshot:
    instance: int
    enabled: bool
    records: tuple[Record, ...]
    ack: str | None = None
    ack_ok: bool = False
    ack_id: int = 0
    default_scope: str = "local"
    primary: bool = False
    mirrors: bool = False
    request: tuple[int, str, str, int] | None = None
    shared: bool = False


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
            scope = row.get("scope", "local")
            if scope not in SCOPES:
                return None
            records.append(Record(key, name, state, remain, total, original, scope))
        ack = data.get("ack")
        ok, ack_id = data.get("ack_ok", False), data.get("ack_id", 0)
        if ack is not None and (not isinstance(ack, str) or not TOKEN.fullmatch(ack)
                                or type(ok) is not bool or not integer(ack_id, 0, 2**32 - 1)):
            return None
        default_scope, primary, mirrors = data.get("default_scope", "local"), data.get("primary", False), data.get("mirrors", False)
        if default_scope not in SCOPES or type(primary) is not bool or type(mirrors) is not bool:
            return None
        request = data.get("request")
        parsed = None
        if request is not None:
            if not isinstance(request, dict):
                return None
            rid, key, action, number = (request.get(k) for k in ("id", "key", "action", "number"))
            if not integer(rid, 1, 2**32-1) or not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{6}:[0-9]{1,10}:[0-9]{1,10}", key):
                return None
            if action not in ("pause_id", "resume_id", "cancel_id", "restart_id", "add_seconds_id") or not integer(number, 0, 60) or number != (60 if action == "add_seconds_id" else 0):
                return None
            parsed = (rid, key, action, number)
        return Snapshot(instance, enabled, tuple(records), ack, ok, ack_id, default_scope, primary, mirrors, parsed, "default_scope" in data)
    except (ValueError, UnicodeError, TypeError, RecursionError):
        return None


def command(instance, action, target, number=0, *, token=None, now=None):
    """Return correlation token and the scoped command payload."""
    if action not in ACTIONS or not integer(instance, 1, 2**32 - 1):
        raise ValueError("Invalid command")
    if action in START_ACTIONS:
        if not isinstance(target, str):
            raise ValueError("Timer name must be text")
        target = target.strip(" \t\r\n")
        if "\x00" in target or len(target.encode()) > 48:
            raise ValueError("Timer name must fit 48 UTF-8 bytes")
    elif not integer(target, 1, 2**32 - 1):
        raise ValueError("Invalid timer run")
    if action in START_ACTIONS or action in ("add_seconds_id", "subtract_seconds_id"):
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
