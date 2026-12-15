"""
Device history: a timeline per device and a recent-activity feed.

Every change the app makes or sees is one row in `device_events`: first seen,
IP changes, pool moves, lock / unlock, reservations, online / offline, edits,
deletes and restores. Rows keep the device's name and MAC at the time, so
history survives a device being deleted and re-added. `actor` is who did it:
a signed-in user, "web" (no sign-in), "sync", "auto-sort" or "grace period".

Old rows are pruned after `history_days` (Settings -> Maintenance).
"""

import time

LABELS = {
    "first_seen": "first seen", "added": "added by hand", "deleted": "deleted (excluded)",
    "restored": "restored", "ip": "IP changed", "pool": "moved", "locked": "locked",
    "unlocked": "unlocked", "reserved": "reservation added", "unreserved": "reservation removed",
    "online": "came online", "offline": "went offline", "renamed": "renamed",
    "edited": "edited", "forgotten": "forgotten (prune)",
}


def init_db(db):
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS device_events (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            ts        INTEGER NOT NULL,
            device_id INTEGER,
            mac       TEXT,
            label     TEXT NOT NULL DEFAULT '',
            kind      TEXT NOT NULL,
            detail    TEXT NOT NULL DEFAULT '',
            actor     TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS device_events_mac ON device_events (mac);
        CREATE INDEX IF NOT EXISTS device_events_dev ON device_events (device_id);
        CREATE INDEX IF NOT EXISTS device_events_ts ON device_events (ts);
        """
    )


def enabled(db):
    row = db.execute("SELECT value FROM settings WHERE key='device_history'").fetchone()
    return row is None or str(row[0]).lower() in ("1", "true", "yes", "on")


def _label(d):
    return (d["name"] or d["hostname"] or d["mac"] or d["ip"] or "?")[:80]


def record(db, d, kind, detail="", actor="", on=None, ts=None):
    """One event for device row (or dict) d. on=None checks the setting."""
    if on is None:
        on = enabled(db)
    if not on:
        return
    db.execute(
        "INSERT INTO device_events (ts, device_id, mac, label, kind, detail, actor) "
        "VALUES (?,?,?,?,?,?,?)",
        (ts or int(time.time()), d["id"] if "id" in d.keys() else None, d["mac"] or None,
         _label(d), kind, str(detail)[:300], str(actor)[:60]))


def _rows(cur):
    return [{"id": r["id"], "ts": r["ts"], "device_id": r["device_id"], "mac": r["mac"],
             "label": r["label"], "kind": r["kind"], "what": LABELS.get(r["kind"], r["kind"]),
             "detail": r["detail"], "actor": r["actor"]} for r in cur.fetchall()]


def for_device(db, device_id, mac, limit=200):
    if mac:
        cur = db.execute("SELECT * FROM device_events WHERE mac=? OR device_id=? "
                         "ORDER BY ts DESC, id DESC LIMIT ?", (mac, device_id, limit))
    else:
        cur = db.execute("SELECT * FROM device_events WHERE device_id=? "
                         "ORDER BY ts DESC, id DESC LIMIT ?", (device_id, limit))
    return _rows(cur)


def recent(db, limit=150, before=None, quiet=False):
    """Newest first. quiet=True leaves out online / offline changes."""
    where, args = [], []
    if before:
        where.append("id < ?")
        args.append(int(before))
    if quiet:
        where.append("kind NOT IN ('online', 'offline')")
    sql = "SELECT * FROM device_events"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    return _rows(db.execute(sql, args + [limit]))


def prune(db, days):
    if days > 0:
        return db.execute("DELETE FROM device_events WHERE ts < ?",
                          (int(time.time()) - days * 86400,)).rowcount
    return 0
