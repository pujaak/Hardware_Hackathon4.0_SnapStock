from fastapi import APIRouter, HTTPException, Query

from app.database import get_db
from app.schemas import AutomationRulePatch, ManualTriggerIn

router = APIRouter()


def rule_row(conn, rule_code: str):
    return conn.execute(
        "SELECT rule_code, enabled, threshold, description, updated_at "
        "FROM automation_rules WHERE rule_code = ?",
        (rule_code,),
    ).fetchone()


def rule_enabled(conn, rule_code: str) -> bool:
    row = rule_row(conn, rule_code)
    return bool(row and row["enabled"])


def rule_threshold(conn, rule_code: str, default: float = 0.0) -> float:
    row = rule_row(conn, rule_code)
    return float(row["threshold"]) if row else default


def rule_dict(row) -> dict:
    return {
        "rule_code": row["rule_code"],
        "enabled": bool(row["enabled"]),
        "threshold": row["threshold"],
        "description": row["description"],
        "updated_at": row["updated_at"],
    }


def upsert_alert(
    conn,
    *,
    alert_type: str,
    rule_code: str,
    message: str,
    tag_id: str | None = None,
    severity: str = "WARN",
    scan_id: int | None = None,
) -> int:
    existing = conn.execute(
        """
        SELECT id, occurrence_count FROM alerts
        WHERE rule_code = ? AND tag_id IS ? AND status = 'OPEN'
        ORDER BY id DESC LIMIT 1
        """,
        (rule_code, tag_id),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE alerts SET message = ?, severity = ?, occurrence_count = ?,
                              scan_id = COALESCE(?, scan_id), updated_at = datetime('now')
            WHERE id = ?
            """,
            (message, severity, existing["occurrence_count"] + 1, scan_id, existing["id"]),
        )
        return existing["id"]

    cursor = conn.execute(
        """
        INSERT INTO alerts
            (alert_type, tag_id, message, rule_code, severity, status,
             occurrence_count, scan_id, updated_at)
        VALUES (?, ?, ?, ?, ?, 'OPEN', 1, ?, datetime('now'))
        """,
        (alert_type, tag_id, message, rule_code, severity, scan_id),
    )
    return cursor.lastrowid


def resolve_rule_alerts(conn, rule_code: str, tag_id: str | None = None) -> int:
    if tag_id is None:
        cursor = conn.execute(
            """
            UPDATE alerts
            SET status = 'RESOLVED', resolved_at = datetime('now'), updated_at = datetime('now')
            WHERE rule_code = ? AND status = 'OPEN'
            """,
            (rule_code,),
        )
    else:
        cursor = conn.execute(
            """
            UPDATE alerts
            SET status = 'RESOLVED', resolved_at = datetime('now'), updated_at = datetime('now')
            WHERE rule_code = ? AND tag_id = ? AND status = 'OPEN'
            """,
            (rule_code, tag_id),
        )
    return cursor.rowcount


def enqueue_capture(
    conn,
    *,
    target_device: str,
    tag_id: str | None,
    scan_id: int | None,
    ttl: float,
) -> int:
    ttl_seconds = max(1, int(ttl))
    cursor = conn.execute(
        """
        INSERT INTO capture_queue
            (target_device, tag_id, scan_id, status, expires_at)
        VALUES (?, ?, ?, 'PENDING', datetime('now', ?))
        """,
        (target_device, tag_id, scan_id, f"+{ttl_seconds} seconds"),
    )
    return cursor.lastrowid


@router.get("/status")
def system_status():
    with get_db() as conn:
        conn.execute("SELECT 1").fetchone()
        item_counts = conn.execute(
            """
            SELECT COUNT(*) AS item_count,
                   SUM(CASE WHEN current_qty <= min_qty THEN 1 ELSE 0 END) AS low_stock_count,
                   SUM(CASE WHEN UPPER(status) = 'QUARANTINE' THEN 1 ELSE 0 END)
                       AS quarantine_count
            FROM items
            """
        ).fetchone()
        alert_counts = conn.execute(
            """
            SELECT SUM(CASE WHEN status = 'OPEN' THEN 1 ELSE 0 END) AS open_alert_count,
                   SUM(CASE WHEN status = 'OPEN' AND UPPER(severity) = 'CRITICAL'
                            THEN 1 ELSE 0 END) AS critical_alert_count
            FROM alerts
            """
        ).fetchone()
        scans_today = conn.execute(
            "SELECT COUNT(*) FROM scans WHERE date(created_at) = date('now')"
        ).fetchone()[0]
        pending_captures = conn.execute(
            "SELECT COUNT(*) FROM capture_queue WHERE status IN ('PENDING', 'CLAIMED')"
        ).fetchone()[0]
        latest_batch = conn.execute(
            "SELECT batch_id FROM bom_items ORDER BY id DESC LIMIT 1"
        ).fetchone()
        bom_shortages = 0
        if latest_batch:
            bom_shortages = conn.execute(
                "SELECT COUNT(*) FROM bom_items WHERE batch_id = ? AND shortage_qty > 0",
                (latest_batch["batch_id"],),
            ).fetchone()[0]
        rules = conn.execute(
            """
            SELECT rule_code, enabled, threshold, description, updated_at
            FROM automation_rules ORDER BY rule_code
            """
        ).fetchall()
    return {
        "database_ok": True,
        "item_count": item_counts["item_count"] or 0,
        "low_stock_count": item_counts["low_stock_count"] or 0,
        "quarantine_count": item_counts["quarantine_count"] or 0,
        "open_alert_count": alert_counts["open_alert_count"] or 0,
        "critical_alert_count": alert_counts["critical_alert_count"] or 0,
        "scans_today": scans_today,
        "pending_captures": pending_captures,
        "latest_bom_shortage_count": bom_shortages,
        "rules": [rule_dict(row) for row in rules],
    }


@router.patch("/alerts/{alert_id}/resolve")
@router.post("/alerts/{alert_id}/resolve", include_in_schema=False)
def resolve_alert(alert_id: int):
    with get_db(write=True) as conn:
        alert = conn.execute(
            "SELECT id, alert_type, tag_id, message, created_at, rule_code, severity, "
            "status, occurrence_count, scan_id, updated_at, resolved_at "
            "FROM alerts WHERE id = ?",
            (alert_id,),
        ).fetchone()
        if not alert:
            raise HTTPException(status_code=404, detail="Alert not found.")
        conn.execute(
            """
            UPDATE alerts SET status = 'RESOLVED', resolved_at = datetime('now'),
                              updated_at = datetime('now')
            WHERE id = ?
            """,
            (alert_id,),
        )
        updated = conn.execute(
            "SELECT id, alert_type, tag_id, message, created_at, rule_code, severity, "
            "status, occurrence_count, scan_id, updated_at, resolved_at "
            "FROM alerts WHERE id = ?",
            (alert_id,),
        ).fetchone()
    return {"ok": True, "alert": dict(updated)}


@router.get("/rules")
def list_rules():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT rule_code, enabled, threshold, description, updated_at
            FROM automation_rules ORDER BY rule_code
            """
        ).fetchall()
    return [rule_dict(row) for row in rows]


@router.patch("/rules/{rule_code}")
def patch_rule(rule_code: str, payload: AutomationRulePatch):
    updates = payload.model_dump(exclude_unset=True)
    if "enabled" in updates:
        updates["enabled"] = int(updates["enabled"])
    with get_db(write=True) as conn:
        if not rule_row(conn, rule_code):
            raise HTTPException(status_code=404, detail=f"Rule {rule_code} not found.")
        assignments = ", ".join(f"{key} = ?" for key in updates)
        conn.execute(
            f"UPDATE automation_rules SET {assignments}, updated_at = datetime('now') "
            "WHERE rule_code = ?",
            (*updates.values(), rule_code),
        )
        row = rule_row(conn, rule_code)
    return rule_dict(row)


@router.get("/trigger/poll")
def poll_trigger(device_id: str = Query("cam-01", min_length=1, max_length=64)):
    with get_db(write=True) as conn:
        conn.execute(
            """
            UPDATE capture_queue
            SET status = 'EXPIRED', completed_at = datetime('now')
            WHERE status IN ('PENDING', 'CLAIMED') AND expires_at <= datetime('now')
            """
        )
        row = conn.execute(
            """
            SELECT id FROM capture_queue
            WHERE status = 'PENDING' AND target_device = ?
              AND expires_at > datetime('now')
            ORDER BY id ASC LIMIT 1
            """,
            (device_id,),
        ).fetchone()
        if not row:
            return {"status": "idle", "job": None}
        conn.execute(
            "UPDATE capture_queue SET status = 'CLAIMED' WHERE id = ? AND status = 'PENDING'",
            (row["id"],),
        )
        job = conn.execute(
            """
            SELECT id, target_device, tag_id, scan_id, status, created_at, expires_at,
                   completed_at
            FROM capture_queue WHERE id = ?
            """,
            (row["id"],),
        ).fetchone()
    return {"status": "claimed", "job": dict(job)}


@router.post("/trigger/manual", status_code=201)
def manual_trigger(payload: ManualTriggerIn):
    with get_db(write=True) as conn:
        if payload.scan_id is not None:
            scan = conn.execute(
                "SELECT id, tag_id FROM scans WHERE id = ?", (payload.scan_id,)
            ).fetchone()
            if not scan:
                raise HTTPException(status_code=404, detail="Scan not found.")
            tag_id = payload.tag_id or scan["tag_id"]
        else:
            tag_id = payload.tag_id
        ttl = payload.ttl or rule_threshold(conn, "AUTO_TRIGGER_CAMERA", 30.0)
        capture_id = enqueue_capture(
            conn,
            target_device=payload.device_id,
            tag_id=tag_id,
            scan_id=payload.scan_id,
            ttl=ttl,
        )
        job = conn.execute(
            "SELECT id, target_device, tag_id, scan_id, status, created_at, expires_at, "
            "completed_at FROM capture_queue WHERE id = ?",
            (capture_id,),
        ).fetchone()
    return {"ok": True, "job": dict(job)}
