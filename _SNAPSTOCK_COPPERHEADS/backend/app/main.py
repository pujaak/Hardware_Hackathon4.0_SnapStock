from contextlib import asynccontextmanager
import sqlite3
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.database import get_db, init_db
from app.schemas import ItemCreate, ScanIn


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Runs once when the server boots up: make sure DB tables exist
    init_db()
    yield


app = FastAPI(
    title="Factory Inventory Traceability API",
    version="1.0.0",
    lifespan=lifespan,
)

# Lets a separate HTML dashboard file call this API during hackathon demo
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def health_check():
    """Quick check so you (or a monitoring tool) know the server is alive."""
    return {"status": "ok", "service": "inventory-traceability"}


@app.post("/items", status_code=201)
def create_item(payload: ItemCreate):
    """Register a new RFID tag and its starting stock count."""
    try:
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO items (tag_id, name, current_qty, min_qty)
                VALUES (?, ?, ?, ?)
                """,
                (payload.tag_id, payload.name, payload.current_qty, payload.min_qty),
            )
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail=f"Tag {payload.tag_id} already exists.")

    return {"ok": True, "item": payload.model_dump()}


@app.get("/items")
def list_items():
    """Return every item, its live stock, and whether it is running low."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT tag_id, name, current_qty, min_qty,
                   (current_qty <= min_qty) AS is_low_stock,
                   updated_at
            FROM items
            ORDER BY name ASC
            """
        ).fetchall()

    # Convert SQLite's 0/1 into proper JSON true/false
    return [{**dict(r), "is_low_stock": bool(r["is_low_stock"])} for r in rows]


@app.post("/scan")
def record_scan(payload: ScanIn):
    """
    Main endpoint the ESP32 calls whenever an RFID tag is scanned.
    Handles: duplicate retries, unknown tags, stock mismatch, and low-stock alerts.
    """
    try:
        with get_db() as conn:
            # 1. Duplicate packet check (blocks double-counting on Wi-Fi retry)
            if payload.event_id:
                existing = conn.execute(
                    "SELECT id FROM scans WHERE event_id = ?",
                    (payload.event_id,),
                ).fetchone()
                if existing:
                    return {
                        "ok": True,
                        "duplicate": True,
                        "scan_id": existing["id"],
                        "display": "ALREADY SAVED",
                    }

            # 2. Check whether this RFID tag is registered
            item = conn.execute(
                "SELECT tag_id, name, current_qty, min_qty FROM items WHERE tag_id = ?",
                (payload.tag_id,),
            ).fetchone()
            if not item:
                msg = f"Unknown RFID tag scanned: {payload.tag_id} by {payload.device_id}"
                conn.execute(
                    "INSERT INTO alerts (alert_type, tag_id, message) VALUES (?, ?, ?)",
                    ("unknown_tag", payload.tag_id, msg),
                )
                # Returning JSONResponse (instead of raising) lets get_db() save this alert!
                return JSONResponse(
                    status_code=404,
                    content={
                        "ok": False,
                        "reason": "unknown_tag",
                        "message": msg,
                        "display": "UNKNOWN TAG",
                    },
                )

            # 3. Update stock count safely
            if payload.action == "in":
                conn.execute(
                    """
                    UPDATE items
                    SET current_qty = current_qty + ?, updated_at = datetime('now')
                    WHERE tag_id = ?
                    """,
                    (payload.qty, payload.tag_id),
                )
            else:
                # Subtract only if enough stock exists (atomic check)
                cur = conn.execute(
                    """
                    UPDATE items
                    SET current_qty = current_qty - ?, updated_at = datetime('now')
                    WHERE tag_id = ? AND current_qty >= ?
                    """,
                    (payload.qty, payload.tag_id, payload.qty),
                )
                if cur.rowcount == 0:
                    msg = (
                        f"Mismatch on {item['name']} ({payload.tag_id}): "
                        f"tried to remove {payload.qty}, only {item['current_qty']} left."
                    )
                    conn.execute(
                        "INSERT INTO alerts (alert_type, tag_id, message) VALUES (?, ?, ?)",
                        ("stock_mismatch", payload.tag_id, msg),
                    )
                    return JSONResponse(
                        status_code=409,
                        content={
                            "ok": False,
                            "reason": "stock_mismatch",
                            "message": msg,
                            "display": f"ERR: Only {item['current_qty']}",
                        },
                    )

            # 4. Record the completed movement in scan history
            scan_cur = conn.execute(
                """
                INSERT INTO scans (event_id, tag_id, action, qty, device_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                (payload.event_id, payload.tag_id, payload.action, payload.qty, payload.device_id),
            )

            # 5. Re-read the final truth from the DB and raise a low-stock alert if needed
            updated = conn.execute(
                "SELECT tag_id, name, current_qty, min_qty FROM items WHERE tag_id = ?",
                (payload.tag_id,),
            ).fetchone()

            is_low = updated["current_qty"] <= updated["min_qty"]
            if is_low:
                msg = (
                    f"Low stock: {updated['name']} ({updated['tag_id']}) "
                    f"has {updated['current_qty']} left (min {updated['min_qty']})."
                )
                conn.execute(
                    "INSERT INTO alerts (alert_type, tag_id, message) VALUES (?, ?, ?)",
                    ("low_stock", updated["tag_id"], msg),
                )

            display = (
                f"LOW: {updated['current_qty']} left"
                if is_low
                else f"OK: {updated['current_qty']} left"
            )
            return {
                "ok": True,
                "duplicate": False,
                "scan_id": scan_cur.lastrowid,
                "item": dict(updated),
                "is_low_stock": is_low,
                "display": display,
            }
    except sqlite3.IntegrityError:
        # Safety net if two identical event_id packets hit at the exact same instant
        return {"ok": True, "duplicate": True, "display": "ALREADY SAVED"}


@app.get("/scans")
def list_scans(limit: int = Query(50, ge=1, le=200)):
    """Return the latest scan movements, joined with the human-readable item name."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.event_id, s.tag_id,
                   COALESCE(i.name, 'Unknown') AS item_name,
                   s.action, s.qty, s.device_id, s.photo_path, s.created_at
            FROM scans s
            LEFT JOIN items i ON i.tag_id = s.tag_id
            ORDER BY s.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/alerts")
def list_alerts(limit: int = Query(50, ge=1, le=200)):
    """Return the newest warnings (low stock, mismatches, unknown tags)."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, alert_type, tag_id, message, created_at
            FROM alerts
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


    