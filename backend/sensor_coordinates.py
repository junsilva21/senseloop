"""Version coordinate changes from the Research cache and from mission use."""


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS sensor_coordinate_history (
        version INTEGER PRIMARY KEY, sensor_id TEXT NOT NULL, purpose TEXT NOT NULL,
        source TEXT NOT NULL, status TEXT NOT NULL, latitude REAL, longitude REAL,
        effective_at TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS coordinate_history_sensor_version
        ON sensor_coordinate_history(sensor_id, purpose, version DESC)""")


def record_coordinates(db, sensor, purpose, source, status, latitude, longitude, at):
    fields = (source, status, latitude, longitude)
    prior = db.execute("""SELECT version,source,status,latitude,longitude
        FROM sensor_coordinate_history WHERE sensor_id=? AND purpose=?
        ORDER BY version DESC LIMIT 1""", (sensor, purpose)).fetchone()
    if prior is not None and tuple(prior[1:]) == fields:
        return str(prior[0])
    changed = db.execute("""INSERT INTO sensor_coordinate_history
        (sensor_id,purpose,source,status,latitude,longitude,effective_at)
        VALUES (?,?,?,?,?,?,?)""", (sensor, purpose, *fields, at))
    return str(changed.lastrowid)


def coordinate_history(db, sensor, limit=50):
    if not db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                        AND name='sensor_coordinate_history'""").fetchone():
        return []
    rows = db.execute("""SELECT version,purpose,source,status,latitude,longitude,effective_at
        FROM sensor_coordinate_history WHERE sensor_id=? ORDER BY version DESC LIMIT ?""",
        (sensor, limit))
    return [
        {"coordinateVersion": str(version), "purpose": purpose, "source": source,
         "coordinateStatus": status, "latitude": lat, "longitude": lon, "effectiveAt": at}
        for version, purpose, source, status, lat, lon, at in rows
    ]
