"""Projections of the stored Research map for missions and the administrator."""

def cached_coordinates(snapshot, sensor):
    rows = snapshot["sensors"].get(sensor, {})
    coordinates = {
        (row["latitude"], row["longitude"])
        for row in rows.values()
        if row is not None and row["latitude"] is not None and row["longitude"] is not None
    }
    # Contradictory Direct/Mobile locations need an explicit team override.
    return next(iter(coordinates)) if len(coordinates) == 1 else (None, None)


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
    lat, lon = cached_coordinates(snapshot, sensor)
    return {
        "status": snapshot["status"], "latestAvailable": available,
        "presentInLatestSuccess": present, "error": error, "lastSuccessAt": snapshot["last_success_at"],
        "lastSeenAt": max((row["cached_at"] for row in cached), default=None),
        "latitude": lat, "longitude": lon,
        "byMode": {
            mode: {
                "measuredAt": row["measured_at"], "raw": row["raw"], "cachedAt": row["cached_at"],
                "presentInLatestSuccess": row["present_in_latest_success"],
                "sourceFresh": row["source_fresh"], "warnings": row["warnings"],
            } if row else None for mode, row in rows.items()
        },
    }
