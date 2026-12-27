"""Room routing and bounded, non-authoritative projections."""
import json
import time

MIRROR_LIMIT = 6


def primary_for(area, devices):
    """devices maps suffix -> (area, snapshot). Never guess between displays."""
    if not area:
        return None
    candidates = [(suffix, snap) for suffix, (room, snap) in devices.items()
                  if room == area and snap.enabled]
    primaries = [suffix for suffix, snap in candidates if snap.primary]
    if len(primaries) == 1:
        return primaries[0]
    if not primaries and len(candidates) == 1:
        return candidates[0][0]
    return None


def visible(source, destination, devices, record):
    if source == destination or source not in devices or destination not in devices:
        return False
    source_area, _ = devices[source]
    target_area, _ = devices[destination]
    return record.scope == "global" or (record.scope == "room" and source_area
                                        and source_area == target_area)


def projected(destination, devices):
    """Only remote runs; never create another authoritative timer."""
    if destination not in devices:
        return []
    rows = []
    for owner, (_, snap) in devices.items():
        for record in snap.records:
            if visible(owner, destination, devices, record):
                rows.append({"key": f"{owner}:{snap.instance}:{record.id}", "name": record.name,
                             "state": record.state, "scope": record.scope, "value": record.remaining,
                             "total": record.total, "original": record.original})
    rows.sort(key=lambda row: ({"running": 0, "paused": 1, "finished": 2}[row["state"]], row["value"], row["key"]))
    return rows[:MIRROR_LIMIT]


def mirror_payload(destination, devices, now=None):
    return json.dumps({"version": 1, "instance": devices[destination][1].instance,
                       "sent_at": int(time.time() if now is None else now),
                       "records": projected(destination, devices)},
                      ensure_ascii=False, separators=(",", ":"))
