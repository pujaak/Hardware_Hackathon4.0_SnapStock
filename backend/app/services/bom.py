import csv
import io
import re
import uuid

from fastapi import APIRouter, HTTPException, Query, Request

from app.database import get_db
from app.services.automation import resolve_rule_alerts, rule_enabled, upsert_alert

router = APIRouter()
MAX_BOM_BYTES = 5 * 1024 * 1024
MAX_MULTIPART_OVERHEAD = 64 * 1024
FOOTPRINT_CODES = ("0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512")


def normalize_value(value: str) -> str:
    normalized = re.sub(r"\s+", "", (value or "").strip().lower()).replace("ω", "ohm")
    normalized = re.sub(r"(?<=[pnumµ])f$", "", normalized)
    match = re.fullmatch(r"(\d+)([rkm])(\d+)", normalized)
    if match:
        normalized = f"{match.group(1)}.{match.group(3)}{match.group(2)}"
    return normalized


def normalize_footprint(value: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9]", "", (value or "")).lower()
    for code in FOOTPRINT_CODES:
        if code in text:
            return code
    return text


def _catalog_items(conn):
    return conn.execute(
        """
        SELECT tag_id, name, current_qty, sku, value, footprint
        FROM items
        WHERE UPPER(COALESCE(status, 'ACTIVE')) != 'QUARANTINE'
        ORDER BY current_qty DESC, tag_id ASC
        """
    ).fetchall()


def _match_item(catalog, norm_value: str, norm_footprint: str):
    if not norm_value:
        return None
    for item in catalog:
        candidate_values = {
            normalize_value(item[column] or "")
            for column in ("value", "sku", "name")
            if item[column]
        }
        if norm_value not in candidate_values:
            continue
        item_footprint = normalize_footprint(item["footprint"] or "")
        if norm_footprint:
            if item_footprint == norm_footprint:
                return item
        else:
            # A footprintless BOM row intentionally falls back to value-only matching.
            return item
    return None


def refresh_latest_bom_shortages(conn) -> int:
    batch = conn.execute("SELECT batch_id FROM bom_items ORDER BY id DESC LIMIT 1").fetchone()
    if not batch:
        return 0

    batch_id = batch["batch_id"]
    catalog = _catalog_items(conn)
    rows = conn.execute(
        "SELECT id, norm_value, norm_footprint, required_qty FROM bom_items "
        "WHERE batch_id = ? ORDER BY id",
        (batch_id,),
    ).fetchall()
    shortage_rows = 0
    total_shortage = 0
    missing_designators = []
    for row in rows:
        match = _match_item(catalog, row["norm_value"], row["norm_footprint"])
        available = int(match["current_qty"]) if match else 0
        shortage = max(0, int(row["required_qty"]) - available)
        if shortage:
            shortage_rows += 1
            total_shortage += shortage
            designator = conn.execute(
                "SELECT designator FROM bom_items WHERE id = ?", (row["id"],)
            ).fetchone()["designator"]
            missing_designators.append(designator)
        conn.execute(
            """
            UPDATE bom_items
            SET available_qty = ?, shortage_qty = ?, matched_tag_id = ?, matched_sku = ?
            WHERE id = ?
            """,
            (
                available,
                shortage,
                match["tag_id"] if match else None,
                match["sku"] if match else None,
                row["id"],
            ),
        )

    if shortage_rows and rule_enabled(conn, "LOW_STOCK_ALERT"):
        designators = ", ".join(filter(None, missing_designators[:8]))
        message = (
            f"BOM batch {batch_id} has {shortage_rows} shortage line(s), "
            f"{total_shortage} unit(s) short"
            + (f" ({designators})" if designators else "")
            + "."
        )
        upsert_alert(
            conn,
            alert_type="low_stock",
            rule_code="BOM_SHORTAGE",
            message=message,
            severity="WARN",
        )
    elif rule_enabled(conn, "AUTO_RESOLVE_ALERTS"):
        resolve_rule_alerts(conn, "BOM_SHORTAGE")
    return shortage_rows


def _normalize_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").strip().lower())


def _cell(row: dict, *names: str, default: str = "") -> str:
    for name in names:
        key = _normalize_header(name)
        for actual, value in row.items():
            if _normalize_header(actual) == key and value is not None:
                return str(value).strip()
    return default


def _parse_rows(content: bytes) -> list[dict]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV must include a header row.")
    rows = []
    for line_number, raw in enumerate(reader, start=2):
        value = _cell(raw, "value", "raw_value", "part value")
        footprint = _cell(raw, "footprint", "raw_footprint", "package")
        name = _cell(raw, "part_name", "part name", "name", "description")
        designator = _cell(raw, "designator", "reference", "ref", "references")
        quantity_raw = _cell(raw, "required_qty", "quantity", "qty", "count", default="1")
        if not any((value, footprint, name, designator)):
            continue
        try:
            quantity = int(quantity_raw or "1")
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid quantity on CSV row {line_number}.",
            ) from exc
        if quantity < 1:
            raise HTTPException(
                status_code=422,
                detail=f"Quantity must be positive on CSV row {line_number}.",
            )
        norm_value = normalize_value(value or name)
        norm_footprint = normalize_footprint(footprint)
        if not norm_value:
            raise HTTPException(
                status_code=422,
                detail=f"CSV row {line_number} has no value or part name.",
            )
        rows.append(
            {
                "designator": designator,
                "part_name": name,
                "raw_value": value,
                "norm_value": norm_value,
                "raw_footprint": footprint,
                "norm_footprint": norm_footprint,
                "required_qty": quantity,
            }
        )
    if not rows:
        raise HTTPException(status_code=422, detail="CSV contains no usable BOM rows.")
    return rows


@router.post("/bom/upload", status_code=201)
async def upload_bom(request: Request):
    content_type = request.headers.get("content-type", "").lower()
    batch_id = request.query_params.get("batch_id")
    if "multipart/form-data" in content_type:
        declared_length = int(request.headers.get("content-length", "0") or "0")
        if declared_length > MAX_BOM_BYTES + MAX_MULTIPART_OVERHEAD:
            raise HTTPException(status_code=413, detail="BOM upload exceeds the 5 MiB limit.")
        form = await request.form()
        batch_id = batch_id or str(form.get("batch_id") or "").strip() or None
        upload = next(
            (
                value
                for key, value in form.multi_items()
                if key in {"file", "image", "bom", "csv"} and hasattr(value, "read")
            ),
            None,
        )
        if upload is None:
            raise HTTPException(status_code=422, detail="Multipart upload needs a file field.")
        content = await upload.read(MAX_BOM_BYTES + 1)
    else:
        declared_length = int(request.headers.get("content-length", "0") or "0")
        if declared_length > MAX_BOM_BYTES:
            raise HTTPException(status_code=413, detail="BOM upload exceeds the 5 MiB limit.")
        content = await request.body()

    if len(content) > MAX_BOM_BYTES:
        raise HTTPException(status_code=413, detail="BOM upload exceeds the 5 MiB limit.")
    rows = _parse_rows(content)
    batch_id = batch_id or uuid.uuid4().hex

    with get_db(write=True) as conn:
        catalog = _catalog_items(conn)
        for row in rows:
            match = _match_item(catalog, row["norm_value"], row["norm_footprint"])
            available = int(match["current_qty"]) if match else 0
            shortage = max(0, row["required_qty"] - available)
            conn.execute(
                """
                INSERT INTO bom_items
                    (batch_id, designator, part_name, raw_value, norm_value,
                     raw_footprint, norm_footprint, required_qty, available_qty,
                     shortage_qty, matched_tag_id, matched_sku)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(batch_id, norm_value, norm_footprint) DO UPDATE SET
                    designator = CASE
                        WHEN bom_items.designator = '' THEN excluded.designator
                        WHEN excluded.designator = '' THEN bom_items.designator
                        ELSE bom_items.designator || ',' || excluded.designator
                    END,
                    required_qty = bom_items.required_qty + excluded.required_qty,
                    available_qty = excluded.available_qty,
                    shortage_qty = MAX(
                        0, bom_items.required_qty + excluded.required_qty - excluded.available_qty
                    ),
                    matched_tag_id = excluded.matched_tag_id,
                    matched_sku = excluded.matched_sku
                """,
                (
                    batch_id,
                    row["designator"],
                    row["part_name"],
                    row["raw_value"],
                    row["norm_value"],
                    row["raw_footprint"],
                    row["norm_footprint"],
                    row["required_qty"],
                    available,
                    shortage,
                    match["tag_id"] if match else None,
                    match["sku"] if match else None,
                ),
            )
        shortage_count = refresh_latest_bom_shortages(conn)
        count = conn.execute(
            "SELECT COUNT(*) FROM bom_items WHERE batch_id = ?", (batch_id,)
        ).fetchone()[0]
    return {"ok": True, "batch_id": batch_id, "item_count": count, "shortage_count": shortage_count}


@router.get("/bom")
def get_bom(batch_id: str | None = Query(None)):
    with get_db() as conn:
        if batch_id is None:
            latest = conn.execute("SELECT batch_id FROM bom_items ORDER BY id DESC LIMIT 1").fetchone()
            if not latest:
                return []
            batch_id = latest["batch_id"]
        rows = conn.execute(
            """
            SELECT id, batch_id, designator, part_name, raw_value, norm_value,
                   raw_footprint, norm_footprint, required_qty, available_qty,
                   shortage_qty, matched_tag_id, matched_sku, created_at
            FROM bom_items WHERE batch_id = ? ORDER BY id
            """,
            (batch_id,),
        ).fetchall()
    return [dict(row) for row in rows]


@router.get("/bom/batches")
def list_bom_batches(limit: int = Query(50, ge=1, le=200)):
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT batch_id, MIN(created_at) AS created_at, COUNT(*) AS item_count,
                   SUM(CASE WHEN shortage_qty > 0 THEN 1 ELSE 0 END) AS shortage_count
            FROM bom_items
            GROUP BY batch_id
            ORDER BY MAX(id) DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]
