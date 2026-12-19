"""
FastAPI + SQLite server for the ESP32-C5 RFID IN/OUT logger.

Install:  pip install fastapi uvicorn
Run:      uvicorn server:app --host 0.0.0.0 --port 8000
Docs:     http://localhost:8000/docs

Windows firewall (run once in an Administrator Command Prompt):
  netsh advfirewall firewall add rule name="RFID API" dir=in action=allow protocol=TCP localport=8000
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

DB_FILE = "inventory.db"

# Same UIDs as the ESP32 whitelist. Rename the items however you like.
TAGS = {
    "A3:F2:7D:14": "ITEM-1",
    "D9:C3:AE:29": "ITEM-2",
    "60:6D:97:58": "ITEM-3",
    "E1:C0:3A:68": "ITEM-4",
}

app = FastAPI(title="RFID IN/OUT logger")


@contextmanager
def db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS tags (uid TEXT PRIMARY KEY, name TEXT NOT NULL)")
        c.execute(
            """CREATE TABLE IF NOT EXISTS logs (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   uid TEXT NOT NULL,
                   direction TEXT NOT NULL CHECK (direction IN ('IN','OUT')),
                   timestamp TEXT NOT NULL,
                   device TEXT,
                   received_at TEXT NOT NULL
               )"""
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_logs_uid ON logs(uid, id)")
        for uid, name in TAGS.items():
            c.execute("INSERT OR IGNORE INTO tags (uid, name) VALUES (?, ?)", (uid, name))


init_db()


class LogEntry(BaseModel):
    uid: str
    direction: Literal["IN", "OUT"]
    ts: int = 0          # UTC epoch from the ESP (0 = ESP had no time, use server clock)
    device: str = ""


@app.get("/ping")
def ping():
    return {"status": "ok"}


@app.post("/log")
def add_log(entry: LogEntry):
    uid = entry.uid.strip().upper()
    now = datetime.now()
    # Use the ESP's event time if it has one (queued offline events), else receipt time
    event_time = datetime.fromtimestamp(entry.ts) if entry.ts > 1_700_000_000 else now

    with db() as c:
        tag = c.execute("SELECT name FROM tags WHERE uid = ?", (uid,)).fetchone()
        if not tag:
            raise HTTPException(status_code=403, detail=f"Unknown tag {uid}")

        last = c.execute(
            "SELECT direction FROM logs WHERE uid = ? ORDER BY id DESC LIMIT 1", (uid,)
        ).fetchone()
        if last and last["direction"] == entry.direction:
            raise HTTPException(status_code=409, detail=f"{tag['name']} is already {entry.direction}")

        c.execute(
            "INSERT INTO logs (uid, direction, timestamp, device, received_at) VALUES (?,?,?,?,?)",
            (
                uid,
                entry.direction,
                event_time.strftime("%Y-%m-%d %H:%M:%S"),
                entry.device,
                now.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
    print(f"[{event_time:%H:%M:%S}] {tag['name']} ({uid}) -> {entry.direction}  from {entry.device or '?'}")
    return {"status": "ok", "name": tag["name"], "direction": entry.direction}


@app.get("/logs")
def get_logs(limit: int = 50):
    with db() as c:
        rows = c.execute(
            """SELECT l.id, l.uid, t.name, l.direction, l.timestamp, l.device
               FROM logs l LEFT JOIN tags t ON t.uid = l.uid
               ORDER BY l.id DESC LIMIT ?""",
            (min(max(limit, 1), 1000),),
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/status")
def current_status():
    """Current state (IN/OUT) of every tag."""
    with db() as c:
        rows = c.execute(
            """SELECT t.uid, t.name,
                      (SELECT direction FROM logs WHERE uid = t.uid ORDER BY id DESC LIMIT 1) AS state,
                      (SELECT timestamp FROM logs WHERE uid = t.uid ORDER BY id DESC LIMIT 1) AS since
               FROM tags t"""
        ).fetchall()
    return [dict(r) for r in rows]