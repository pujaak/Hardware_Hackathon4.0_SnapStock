from contextlib import asynccontextmanager
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from app.config import UPLOAD_DIR
from app.database import get_db, init_db
from app.schemas import C5ScanIn, ItemCreate, ScanIn
from app.services.automation import (
    enqueue_capture,
    resolve_rule_alerts,
    rule_enabled,
    rule_threshold,
    upsert_alert,
    router as automation_router,
)
from app.services.bom import refresh_latest_bom_shortages, router as bom_router
from app.services.vision import router as vision_router

PROJECT_DIR = Path(__file__).resolve().parents[2]
FRONTEND_DIR = PROJECT_DIR / "frontend"
MAX_PHOTO_BYTES = 8 * 1024 * 1024
CAMERA_DEVICE_ID = os.getenv("CAMERA_DEVICE_ID", "cam-01")
IMAGE_TYPES = {
    "image/jpeg": (".jpg", lambda data: data.startswith(b"\xff\xd8\xff")),
    "image/png": (".png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/webp": (".webp", lambda data: data.startswith(b"RIFF") and data[8:12] == b"WEBP"),
}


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

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIR)), name="assets")
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
app.include_router(automation_router)
app.include_router(bom_router)
app.include_router(vision_router)


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/health")
def health_check():
    """Quick check so you (or a monitoring tool) know the server is alive."""
    return {"status": "ok", "service": "inventory-traceability"}


@app.get("/ping", include_in_schema=False)
def ping():
    return {"status": "ok"}


@app.get("/summary")
def inventory_summary():
    """Return untruncated totals for the dashboard counters."""
    with get_db() as conn:
        stock = conn.execute(
            """
            SELECT COUNT(*) AS total_items,
                   COALESCE(SUM(current_qty), 0) AS total_units,
                   COALESCE(SUM(CASE WHEN current_qty <= min_qty THEN 1 ELSE 0 END), 0)
                       AS low_stock_count
            FROM items
            """
        ).fetchone()
        movements_today = conn.execute(
            "SELECT COUNT(*) FROM scans WHERE date(created_at) = date('now') AND debounced = 0"
        ).fetchone()[0]
        total_alerts = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    return {
        **dict(stock),
        "movements_today": movements_today,
        "total_alerts": total_alerts,
    }


@app.get("/logs", include_in_schema=False)
def legacy_logs(limit: int = Query(50, ge=1, le=1000)):
    """Keep the original ESP32-C5 log response available during migration."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT s.tag_id AS uid, COALESCE(i.name, 'Unknown') AS name,
                   UPPER(s.action) AS direction, s.created_at AS timestamp,
                   s.device_id AS device
            FROM scans s
            LEFT JOIN items i ON i.tag_id = s.tag_id
            WHERE s.debounced = 0
            ORDER BY s.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/items", status_code=201)
def create_item(payload: ItemCreate):
    """Register a new RFID tag and its starting stock count."""
    try:
        with get_db(write=True) as conn:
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
                   updated_at, sku, category, value, footprint, location, unit,
                   status, last_image_url
            FROM items
            ORDER BY name ASC
            """
        ).fetchall()

    # Convert SQLite's 0/1 into proper JSON true/false
    return [{**dict(r), "is_low_stock": bool(r["is_low_stock"])} for r in rows]


def _record_scan_in_transaction(
    conn: sqlite3.Connection,
    payload: ScanIn,
    photo_path: str | None = None,
    *,
    queue_capture: bool = False,
):
    """
    Main endpoint the ESP32 calls whenever an RFID tag is scanned.
    Handles: duplicate retries, unknown tags, stock mismatch, and low-stock alerts.
    """
    if payload.event_id:
        existing = conn.execute(
            "SELECT id FROM scans WHERE event_id = ?", (payload.event_id,)
        ).fetchone()
        if existing:
            return {
                "ok": True,
                "duplicate": True,
                "scan_id": existing["id"],
                "display": "ALREADY SAVED",
            }

    item = conn.execute(
        "SELECT tag_id, name, current_qty, min_qty, status FROM items WHERE tag_id = ?",
        (payload.tag_id,),
    ).fetchone()
    if not item:
        message = f"Unknown RFID tag scanned: {payload.tag_id} by {payload.device_id}"
        conn.execute(
            "INSERT INTO alerts (alert_type, tag_id, message) VALUES (?, ?, ?)",
            ("unknown_tag", payload.tag_id, message),
        )
        return JSONResponse(
            status_code=404,
            content={
                "ok": False,
                "reason": "unknown_tag",
                "message": message,
                "display": "UNKNOWN TAG",
            },
        )

    if (item["status"] or "").upper() == "QUARANTINE":
        message = f"Quarantined item {item['name']} ({payload.tag_id}) cannot move stock."
        upsert_alert(
            conn,
            alert_type="stock_mismatch",
            rule_code="QUARANTINE_BLOCK",
            message=message,
            tag_id=payload.tag_id,
            severity="CRITICAL",
        )
        return JSONResponse(
            status_code=423,
            content={
                "ok": False,
                "reason": "quarantined",
                "message": message,
                "display": "QUARANTINED",
            },
        )

    if payload.action == "in":
        conn.execute(
            """
            UPDATE items SET current_qty = current_qty + ?, updated_at = datetime('now')
            WHERE tag_id = ?
            """,
            (payload.qty, payload.tag_id),
        )
    else:
        # The database CHECK constraint remains a final guard even if the rule is disabled.
        cur = conn.execute(
            """
            UPDATE items SET current_qty = current_qty - ?, updated_at = datetime('now')
            WHERE tag_id = ? AND current_qty >= ?
            """,
            (payload.qty, payload.tag_id, payload.qty),
        )
        if cur.rowcount == 0:
            message = (
                f"Mismatch on {item['name']} ({payload.tag_id}): tried to remove "
                f"{payload.qty}, only {item['current_qty']} left."
            )
            upsert_alert(
                conn,
                alert_type="stock_mismatch",
                rule_code="BLOCK_NEGATIVE_STOCK",
                message=message,
                tag_id=payload.tag_id,
                severity="CRITICAL",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "reason": "stock_mismatch",
                    "message": message,
                    "display": f"ERR: Only {item['current_qty']}",
                },
            )

    scan_cur = conn.execute(
        """
        INSERT INTO scans (event_id, tag_id, action, qty, device_id, photo_path)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            payload.event_id,
            payload.tag_id,
            payload.action,
            payload.qty,
            payload.device_id,
            photo_path,
        ),
    )
    updated = conn.execute(
        "SELECT tag_id, name, current_qty, min_qty FROM items WHERE tag_id = ?",
        (payload.tag_id,),
    ).fetchone()
    is_low = updated["current_qty"] <= updated["min_qty"]
    if is_low and rule_enabled(conn, "LOW_STOCK_ALERT"):
        upsert_alert(
            conn,
            alert_type="low_stock",
            rule_code="LOW_STOCK_ALERT",
            message=(
                f"Low stock: {updated['name']} ({updated['tag_id']}) has "
                f"{updated['current_qty']} left (min {updated['min_qty']})."
            ),
            tag_id=updated["tag_id"],
        )
    elif rule_enabled(conn, "AUTO_RESOLVE_ALERTS"):
        resolve_rule_alerts(conn, "LOW_STOCK_ALERT", updated["tag_id"])

    display = (
        f"LOW: {updated['current_qty']} left"
        if is_low
        else f"OK: {updated['current_qty']} left"
    )
    capture_id = None
    if queue_capture and rule_enabled(conn, "AUTO_TRIGGER_CAMERA"):
        capture_id = enqueue_capture(
            conn,
            target_device=CAMERA_DEVICE_ID,
            tag_id=updated["tag_id"],
            scan_id=scan_cur.lastrowid,
            ttl=rule_threshold(conn, "AUTO_TRIGGER_CAMERA", 30.0),
        )
    refresh_latest_bom_shortages(conn)
    return {
        "ok": True,
        "duplicate": False,
        "scan_id": scan_cur.lastrowid,
        "capture_id": capture_id,
        "item": dict(updated),
        "is_low_stock": is_low,
        "display": display,
    }


def _record_scan(payload: ScanIn, photo_path: str | None = None):
    try:
        with get_db(write=True) as conn:
            return _record_scan_in_transaction(conn, payload, photo_path)
    except sqlite3.IntegrityError:
        return {"ok": True, "duplicate": True, "display": "ALREADY SAVED"}


def _oled_lines(item_name: str, action: str, qty: int, state: str) -> list[str]:
    return [
        "SnapStock READY"[:21],
        f"ITEM: {item_name}"[:21],
        f"{action.upper()} QTY: {qty}"[:21],
        state[:21],
    ]


@app.post("/scan")
def record_scan(payload: ScanIn):
    """Record a stock movement from an RFID/device client."""
    return _record_scan(payload)


@app.post("/scan/photo")
async def record_scan_with_photo(
    tag_id: str = Form(...),
    action: str = Form(...),
    qty: int = Form(1),
    device_id: str = Form("esp32-cam"),
    event_id: str | None = Form(None),
    photo: UploadFile = File(...),
):
    """Record a movement together with a JPEG, PNG, or WebP evidence photo."""
    media_type = (photo.content_type or "").lower()
    image_type = IMAGE_TYPES.get(media_type)
    if image_type is None:
        raise HTTPException(status_code=415, detail="Photo must be JPEG, PNG, or WebP.")

    image_bytes = await photo.read(MAX_PHOTO_BYTES + 1)
    if len(image_bytes) > MAX_PHOTO_BYTES:
        raise HTTPException(status_code=413, detail="Photo exceeds the 8 MiB upload limit.")
    if not image_type[1](image_bytes):
        raise HTTPException(status_code=400, detail="Uploaded file is not a valid image of its declared type.")

    try:
        payload = ScanIn(
            tag_id=tag_id,
            action=action,
            qty=qty,
            device_id=device_id,
            event_id=event_id,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=[
                {"loc": error["loc"], "msg": error["msg"], "type": error["type"]}
                for error in exc.errors()
            ],
        ) from exc

    filename = f"{uuid4().hex}{image_type[0]}"
    file_path = UPLOAD_DIR / filename
    file_path.write_bytes(image_bytes)
    try:
        result = _record_scan(payload, f"/uploads/{filename}")
    except Exception:
        file_path.unlink(missing_ok=True)
        raise

    if isinstance(result, JSONResponse) and result.status_code >= 400:
        file_path.unlink(missing_ok=True)
    elif result.get("duplicate"):
        file_path.unlink(missing_ok=True)
    return result


@app.post("/log")
def record_c5_scan(payload: C5ScanIn):
    """Accept the legacy ESP32-C5 `{uid, direction, ts, device}` packet format."""
    event_id = None
    if payload.ts > 0:
        event_id = hashlib.sha256(
            f"{payload.uid}:{payload.device}:{payload.ts}:{payload.direction}".encode()
        ).hexdigest()
    scan = ScanIn(
            tag_id=payload.uid,
            action=payload.direction.lower(),
            qty=1,
            device_id=payload.device or "esp32-c5",
            event_id=event_id,
        )
    try:
        with get_db(write=True) as conn:
            if event_id:
                existing = conn.execute(
                    "SELECT id FROM scans WHERE event_id = ?", (event_id,)
                ).fetchone()
                if existing:
                    return {
                        "status": "ok",
                        "duplicate": True,
                        "debounced": False,
                        "direction": payload.direction,
                        "display": "ALREADY SAVED",
                        "oled_lines": _oled_lines(payload.uid, payload.direction, 1, "ALREADY SAVED"),
                    }

            debounce_seconds = rule_threshold(conn, "DEBOUNCE_SCAN", 3.0)
            if rule_enabled(conn, "DEBOUNCE_SCAN") and debounce_seconds > 0:
                recent = conn.execute(
                    """
                    SELECT id FROM scans
                    WHERE tag_id = ? AND device_id = ? AND debounced = 0
                      AND julianday('now') - julianday(created_at) <= ? / 86400.0
                    ORDER BY id DESC LIMIT 1
                    """,
                    (scan.tag_id, scan.device_id, debounce_seconds),
                ).fetchone()
                if recent:
                    item = conn.execute(
                        "SELECT name FROM items WHERE tag_id = ?", (scan.tag_id,)
                    ).fetchone()
                    item_name = item["name"] if item else payload.uid
                    cursor = conn.execute(
                        """
                        INSERT INTO scans
                            (event_id, tag_id, action, qty, device_id, debounced, meta_json)
                        VALUES (?, ?, ?, ?, ?, 1, ?)
                        """,
                        (
                            scan.event_id,
                            scan.tag_id,
                            scan.action,
                            scan.qty,
                            scan.device_id,
                            json.dumps({"debounced": True, "previous_scan_id": recent["id"]}),
                        ),
                    )
                    return {
                        "status": "ok",
                        "name": item_name,
                        "direction": payload.direction,
                        "duplicate": False,
                        "debounced": True,
                        "scan_id": cursor.lastrowid,
                        "capture_id": None,
                        "display": "DEBOUNCED",
                        "oled_lines": _oled_lines(item_name, payload.direction, 1, "DEBOUNCED"),
                    }
            result = _record_scan_in_transaction(conn, scan, queue_capture=True)
            if isinstance(result, JSONResponse):
                content = json.loads(result.body.decode("utf-8"))
                content["debounced"] = False
                content["oled_lines"] = _oled_lines(
                    content.get("message", payload.uid),
                    payload.direction,
                    1,
                    content.get("display", "BLOCKED"),
                )
                return JSONResponse(status_code=result.status_code, content=content)
            if result.get("duplicate"):
                return {
                    "status": "ok",
                    "duplicate": True,
                    "debounced": False,
                    "direction": payload.direction,
                    "display": result.get("display"),
                    "oled_lines": _oled_lines(payload.uid, payload.direction, 1, "ALREADY SAVED"),
                }
            return {
                "status": "ok",
                "name": result["item"]["name"],
                "direction": payload.direction,
                "duplicate": False,
                "debounced": False,
                "scan_id": result["scan_id"],
                "capture_id": result["capture_id"],
                "display": result.get("display"),
                "oled_lines": _oled_lines(
                    result["item"]["name"],
                    payload.direction,
                    1,
                    result.get("display", "OK"),
                ),
            }
    except sqlite3.IntegrityError:
        return {
            "status": "ok",
            "duplicate": True,
            "debounced": False,
            "direction": payload.direction,
            "display": "ALREADY SAVED",
            "oled_lines": _oled_lines(payload.uid, payload.direction, 1, "ALREADY SAVED"),
        }


@app.get("/scans")
def list_scans(limit: int = Query(50, ge=1, le=200)):
    """Return the latest scan movements, joined with the human-readable item name."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.event_id, s.tag_id,
                   COALESCE(i.name, 'Unknown') AS item_name,
                   s.action, s.qty, s.device_id, s.photo_path, s.created_at,
                   s.image_sha256, s.image_luma, s.image_sharpness,
                   s.image_qc_status, s.meta_json, s.debounced
            FROM scans s
            LEFT JOIN items i ON i.tag_id = s.tag_id
            WHERE s.debounced = 0
            ORDER BY s.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    results = []
    for row in rows:
        scan = dict(row)
        try:
            scan["meta"] = json.loads(scan["meta_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            scan["meta"] = None
        scan["debounced"] = bool(scan["debounced"])
        results.append(scan)
    return results


@app.get("/alerts")
def list_alerts(
    limit: int = Query(50, ge=1, le=200),
    status: str | None = Query(None),
    severity: str | None = Query(None),
):
    """Return the newest warnings (low stock, mismatches, unknown tags)."""
    status_filter = status.upper() if status else None
    if status_filter not in (None, "OPEN", "RESOLVED", "ALL"):
        raise HTTPException(status_code=422, detail="status must be OPEN, RESOLVED, or ALL.")
    severity_filter = severity.upper() if severity else None
    with get_db() as conn:
        clauses = []
        params = []
        if status_filter and status_filter != "ALL":
            clauses.append("status = ?")
            params.append(status_filter)
        if severity_filter:
            clauses.append("UPPER(severity) = ?")
            params.append(severity_filter)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT id, alert_type, tag_id, message, created_at,
                   rule_code, severity, status, occurrence_count, scan_id,
                   updated_at, resolved_at
            FROM alerts
            {where}
            ORDER BY id DESC
            LIMIT ?
            """,
            (*params, limit),
        ).fetchall()
    return [dict(r) for r in rows]


    