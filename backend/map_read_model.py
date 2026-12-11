"""Projections of the stored Research map for missions and the administrator."""

from collections import Counter


def coordinate_info(snapshot, sensor):
    """Consider only installation coordinates present in the last successful response."""
    current = {mode: row for mode, row in snapshot["sensors"].get(sensor, {}).items()
               if row is not None and row["present_in_latest_success"]}
    pairs = {(row["latitude"], row["longitude"]) for row in current.values()
             if row["latitude"] is not None and row["longitude"] is not None}
    pairs.discard((0, 0))
    lat = lon = None
    if not current:
        status = "MISSING"
    elif not pairs:
        status = "INVALID"
    elif len(pairs) > 1:
        status = "CONFLICT"
    else:
        status = "AVAILABLE"
        lat, lon = next(iter(pairs))
    return {"coordinateStatus": status, "latitude": lat, "longitude": lon}


def cached_coordinates(snapshot, sensor):
    info = coordinate_info(snapshot, sensor)
    return info["latitude"], info["longitude"]


def coordinate_report(snapshot):
    """Inspect all managed sensors without using a key, fetching a map or opening missions."""
    rows = [{"sensorId": sensor, **coordinate_info(snapshot, sensor)}
            for sensor in snapshot["sensors"]]
    counts = Counter(row["coordinateStatus"] for row in rows)
    return {"status": snapshot["status"], "lastSuccessAt": snapshot["last_success_at"],
            "error": snapshot["error"], "counts": dict(counts), "sensors": rows}


def sensor_map_status(snapshot, sensor):
    rows = snapshot["sensors"].get(sensor, {})
    cached = [row for row in rows.values() if row is not None]
    present = any(row["present_in_latest_success"] for row in cached)
    available = snapshot["latest_available"] and present
    error = snapshot["error"]
    if not available and error is None:
        error = {
            "SUCCESS": "MAP_SENSOR_NOT_IN_LATEST_RESPONSE",
            "IN_FLIGHT": "MAP_SYNC_IN_PROGRESS",
        }.get(snapshot["status"], "MAP_NOT_CHECKED")
    return {
        "status": snapshot["status"], "latestAvailable": available,
        "presentInLatestSuccess": present, "error": error, "lastSuccessAt": snapshot["last_success_at"],
        "lastSeenAt": max((row["cached_at"] for row in cached), default=None),
        **coordinate_info(snapshot, sensor),
        "byMode": {
            mode: {
                "measuredAt": row["measured_at"], "raw": row["raw"], "cachedAt": row["cached_at"],
                "presentInLatestSuccess": row["present_in_latest_success"],
                "sourceFresh": row["source_fresh"], "warnings": row["warnings"],
            } if row else None for mode, row in rows.items()
        },
    }
