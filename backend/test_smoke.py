import json
import os
import sqlite3
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]


def _request(base_url, path, *, payload=None, raw=None, headers=None, method=None):
    body = raw
    request_headers = dict(headers or {})
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(
        base_url + path,
        data=body,
        headers=request_headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            data = response.read()
            content_type = response.headers.get("content-type", "")
            return response.status, (
                json.loads(data.decode("utf-8"))
                if "application/json" in content_type
                else data
            )
    except urllib.error.HTTPError as error:
        data = error.read()
        content_type = error.headers.get("content-type", "")
        return error.code, (
            json.loads(data.decode("utf-8"))
            if "application/json" in content_type
            else data
        )


def _multipart(fields, file_name, file_content, media_type, file_field="file"):
    boundary = "snapstock-smoke-boundary"
    parts = []
    for key, value in fields.items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; filename="{file_name}"\r\n'
            f"Content-Type: {media_type}\r\n\r\n"
        ).encode("utf-8")
        + file_content
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("ascii"))
    return boundary, b"".join(parts)


def _assert_status(result, expected, label):
    status, body = result
    assert status == expected, f"{label}: expected HTTP {expected}, got {status}: {body}"
    return body


def _item_stock(base_url, tag_id):
    rows = _request(base_url, "/items")[1]
    return next(row["current_qty"] for row in rows if row["tag_id"] == tag_id)


def _capture_count(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM capture_queue").fetchone()[0]
    finally:
        conn.close()


def _create_legacy_database(path):
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE items (
                tag_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                current_qty INTEGER NOT NULL DEFAULT 0 CHECK (current_qty >= 0),
                min_qty INTEGER NOT NULL DEFAULT 5 CHECK (min_qty >= 0),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE scans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT UNIQUE,
                tag_id TEXT NOT NULL,
                action TEXT NOT NULL CHECK (action IN ('in', 'out')),
                qty INTEGER NOT NULL CHECK (qty > 0),
                device_id TEXT NOT NULL DEFAULT 'unknown',
                photo_path TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_type TEXT NOT NULL CHECK (
                    alert_type IN ('low_stock', 'stock_mismatch', 'unknown_tag')
                ),
                tag_id TEXT,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO items (tag_id, name, current_qty, min_qty)
            VALUES ('LEGACY', 'legacy stock', 5, 1);
            """
        )
        conn.commit()
    finally:
        conn.close()


def _checkerboard_jpeg():
    image = Image.new("RGB", (256, 192), "white")
    draw = ImageDraw.Draw(image)
    for y in range(0, 192, 8):
        for x in range(0, 256, 8):
            if (x // 8 + y // 8) % 2:
                draw.rectangle((x, y, x + 7, y + 7), fill="black")
    output = tempfile.SpooledTemporaryFile()
    image.save(output, format="JPEG", quality=96)
    output.seek(0)
    return output.read()


def main():
    with tempfile.TemporaryDirectory(prefix="snapstock-smoke-") as temporary:
        temp_dir = Path(temporary)
        env = os.environ.copy()
        env["DATA_DIR"] = str(temp_dir / "data")
        env["DB_PATH"] = str(temp_dir / "data" / "inventory.db")
        env["UPLOAD_DIR"] = str(temp_dir / "uploads")
        Path(env["DATA_DIR"]).mkdir(parents=True)
        _create_legacy_database(env["DB_PATH"])

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "error",
            ],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise AssertionError("uvicorn exited before becoming ready")
                try:
                    status, health = _request(base_url, "/health")
                    if status == 200:
                        break
                except (OSError, urllib.error.URLError):
                    time.sleep(0.1)
            else:
                raise AssertionError("uvicorn did not become ready")
            assert health == {"status": "ok", "service": "inventory-traceability"}

            conn = sqlite3.connect(env["DB_PATH"])
            try:
                table_names = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                assert {"items", "scans", "alerts", "capture_queue", "bom_items",
                        "automation_rules"} <= table_names
                expected_columns = {
                    "items": {
                        "sku", "category", "value", "footprint", "location", "unit",
                        "status", "last_image_url",
                    },
                    "scans": {
                        "image_sha256", "image_luma", "image_sharpness",
                        "image_qc_status", "meta_json", "debounced",
                    },
                    "alerts": {
                        "rule_code", "severity", "status", "occurrence_count",
                        "scan_id", "updated_at", "resolved_at",
                    },
                }
                for table, expected in expected_columns.items():
                    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                    assert expected <= columns, f"missing migrated columns in {table}"
                assert conn.execute("SELECT COUNT(*) FROM automation_rules").fetchone()[0] == 7
            finally:
                conn.close()

            items = _assert_status(_request(base_url, "/items"), 200, "GET /items")
            legacy_item = next(row for row in items if row["tag_id"] == "LEGACY")
            assert legacy_item["current_qty"] == 5
            assert {
                "tag_id", "name", "current_qty", "min_qty", "is_low_stock", "updated_at"
            } <= legacy_item.keys()
            assert {
                "sku", "category", "value", "footprint", "location", "unit",
                "status", "last_image_url",
            } <= legacy_item.keys()
            assert legacy_item["category"] == "component"
            assert legacy_item["status"] == "ACTIVE"
            item_response = _assert_status(
                _request(
                    base_url,
                    "/items",
                    payload={
                        "tag_id": "R1",
                        "name": "4k7",
                        "current_qty": 1,
                        "min_qty": 0,
                    },
                    method="POST",
                ),
                201,
                "POST /items",
            )
            assert item_response["item"]["tag_id"] == "R1"
            _assert_status(
                _request(
                    base_url,
                    "/items",
                    payload={
                        "tag_id": "C1",
                        "name": "100nF",
                        "current_qty": 1,
                        "min_qty": 0,
                    },
                    method="POST",
                ),
                201,
                "POST /items C1",
            )
            _assert_status(
                _request(
                    base_url,
                    "/items",
                    payload={
                        "tag_id": "Q1",
                        "name": "quarantined part",
                        "current_qty": 5,
                        "min_qty": 0,
                    },
                    method="POST",
                ),
                201,
                "POST /items Q1",
            )
            _assert_status(
                _request(
                    base_url,
                    "/items",
                    payload={
                        "tag_id": "ZERO",
                        "name": "empty part",
                        "current_qty": 0,
                        "min_qty": 0,
                    },
                    method="POST",
                ),
                201,
                "POST /items ZERO",
            )

            conn = sqlite3.connect(env["DB_PATH"])
            try:
                conn.execute("UPDATE items SET footprint = 'R_0805_2012Metric' WHERE tag_id = 'C1'")
                conn.execute("UPDATE items SET status = 'QUARANTINE' WHERE tag_id = 'Q1'")
                conn.commit()
            finally:
                conn.close()

            scan_result = _assert_status(
                _request(
                    base_url,
                    "/scan",
                    payload={
                        "tag_id": "R1",
                        "action": "out",
                        "qty": 1,
                        "event_id": "smoke-out-1",
                    },
                    method="POST",
                ),
                200,
                "POST /scan",
            )
            assert scan_result["item"]["current_qty"] == 0

            jpeg = _checkerboard_jpeg()
            boundary, bad_form = _multipart(
                {"tag_id": "R1", "action": "invalid", "qty": "1"},
                "bad.jpg",
                jpeg,
                "image/jpeg",
            )
            _assert_status(
                _request(
                    base_url,
                    "/scan/photo",
                    raw=bad_form,
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                    method="POST",
                ),
                422,
                "POST /scan/photo invalid form",
            )

            first_scan = _assert_status(
                _request(
                    base_url,
                    "/log",
                    payload={"uid": "R1", "direction": "IN", "ts": 1900000001, "device": "reader-1"},
                    method="POST",
                ),
                200,
                "POST /log first scan",
            )
            assert {"status", "name", "direction", "duplicate", "display", "debounced",
                    "scan_id", "capture_id", "oled_lines"} <= first_scan.keys()
            assert len(first_scan["oled_lines"]) == 4
            assert all(len(line) <= 21 for line in first_scan["oled_lines"])
            stock_after_first = _item_stock(base_url, "R1")
            second_scan = _assert_status(
                _request(
                    base_url,
                    "/log",
                    payload={"uid": "R1", "direction": "IN", "ts": 1900000002, "device": "reader-1"},
                    method="POST",
                ),
                200,
                "POST /log debounced scan",
            )
            assert second_scan["debounced"] is True
            assert _item_stock(base_url, "R1") == stock_after_first
            assert _capture_count(env["DB_PATH"]) == 1
            visible_scans = _assert_status(
                _request(base_url, "/scans?limit=100"), 200, "GET /scans"
            )
            assert all(row["id"] != second_scan["scan_id"] for row in visible_scans)
            first_scan_row = next(row for row in visible_scans if row["id"] == first_scan["scan_id"])
            assert {
                "image_sha256", "image_luma", "image_sharpness", "image_qc_status",
                "meta_json", "meta", "debounced",
            } <= first_scan_row.keys()
            assert first_scan_row["meta"] == {}
            assert first_scan_row["debounced"] is False

            quarantine_response = _assert_status(
                _request(
                    base_url,
                    "/log",
                    payload={"uid": "Q1", "direction": "OUT", "ts": 1900000100, "device": "reader-q"},
                    method="POST",
                ),
                423,
                "POST /log quarantine",
            )
            assert quarantine_response["reason"] == "quarantined"
            assert _item_stock(base_url, "Q1") == 5
            _assert_status(
                _request(
                    base_url,
                    "/log",
                    payload={"uid": "ZERO", "direction": "OUT", "ts": 1900000200, "device": "reader-zero"},
                    method="POST",
                ),
                409,
                "POST /log negative-stock block",
            )

            job = _assert_status(
                _request(base_url, "/trigger/poll?device_id=cam-01"),
                200,
                "GET /trigger/poll",
            )["job"]
            assert job["status"] == "CLAIMED" and job["scan_id"] == first_scan["scan_id"]
            snapshot = _assert_status(
                _request(
                    base_url,
                    f"/snapshot?scan_id={first_scan['scan_id']}&device_id=cam-01",
                    raw=jpeg,
                    headers={"Content-Type": "image/jpeg"},
                    method="POST",
                ),
                200,
                "POST /snapshot JPEG",
            )
            assert snapshot["image_qc_status"] == "OK", snapshot
            assert snapshot["image_sharpness"] >= 12
            assert snapshot["duplicate"] is False
            upload_dir = Path(env["UPLOAD_DIR"])
            file_count = len(list(upload_dir.iterdir()))
            _assert_status(
                _request(
                    base_url,
                    "/snapshot?scan_id=999999",
                    raw=jpeg,
                    headers={"Content-Type": "image/jpeg"},
                    method="POST",
                ),
                404,
                "POST /snapshot missing scan cleanup",
            )
            assert len(list(upload_dir.iterdir())) == file_count
            boundary, multipart_snapshot = _multipart(
                {"scan_id": second_scan["scan_id"]},
                "duplicate.jpg",
                jpeg,
                "image/jpeg",
                file_field="image",
            )
            duplicate_snapshot = _assert_status(
                _request(
                    base_url,
                    "/snapshot",
                    raw=multipart_snapshot,
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                    method="POST",
                ),
                200,
                "POST /snapshot multipart duplicate",
            )
            assert duplicate_snapshot["duplicate"] is True

            dark_image = Image.new("RGB", (64, 64), "black")
            dark_output = tempfile.SpooledTemporaryFile()
            dark_image.save(dark_output, format="JPEG")
            dark_output.seek(0)
            dark_qc = _assert_status(
                _request(
                    base_url,
                    f"/snapshot?scan_id={second_scan['scan_id']}",
                    raw=dark_output.read(),
                    headers={"Content-Type": "image/jpeg"},
                    method="POST",
                ),
                200,
                "POST /snapshot dark QC",
            )
            assert dark_qc["image_qc_status"] == "DARK"

            raw_rgb565 = bytearray()
            for y in range(240):
                for x in range(320):
                    raw_rgb565.extend((b"\xff\xff" if ((x // 8 + y // 8) % 2) else b"\x00\x00"))
            raw_result = _assert_status(
                _request(
                    base_url,
                    f"/snapshot?raw_width=320&raw_height=240&scan_id={first_scan['scan_id']}",
                    raw=bytes(raw_rgb565),
                    headers={"Content-Type": "application/octet-stream"},
                    method="POST",
                ),
                200,
                "POST /snapshot raw RGB565",
            )
            assert raw_result["image_url"].endswith(".jpg")
            assert raw_result["image_qc_status"] == "OK"

            manual_job = _assert_status(
                _request(
                    base_url,
                    "/trigger/manual",
                    payload={"device_id": "manual-cam", "tag_id": "R1"},
                    method="POST",
                ),
                201,
                "POST /trigger/manual",
            )["job"]
            claimed_manual = _assert_status(
                _request(base_url, "/trigger/poll?device_id=manual-cam"),
                200,
                "GET /trigger/poll manual",
            )["job"]
            assert claimed_manual["id"] == manual_job["id"]
            manual_snapshot = _assert_status(
                _request(
                    base_url,
                    f"/snapshot?capture_id={manual_job['id']}",
                    raw=jpeg,
                    headers={"Content-Type": "image/jpeg"},
                    method="POST",
                ),
                200,
                "POST /snapshot capture job",
            )
            assert manual_snapshot["capture_id"] == manual_job["id"]

            bom_csv = (
                "Designator,Value,Footprint,Quantity\n"
                "R1,4k7,,2\n"
                "C1,100nF,R_0805_2012Metric,1\n"
            ).encode("utf-8-sig")
            bom_upload = _assert_status(
                _request(
                    base_url,
                    "/bom/upload?batch_id=smoke-bom",
                    raw=bom_csv,
                    headers={"Content-Type": "text/csv"},
                    method="POST",
                ),
                201,
                "POST /bom/upload",
            )
            assert bom_upload["shortage_count"] == 1
            bom_rows = _assert_status(_request(base_url, "/bom?batch_id=smoke-bom"), 200, "GET /bom")
            resistor = next(row for row in bom_rows if row["designator"] == "R1")
            capacitor = next(row for row in bom_rows if row["designator"] == "C1")
            assert resistor["norm_value"] == "4.7k" and resistor["norm_footprint"] == ""
            assert resistor["matched_tag_id"] == "R1" and resistor["shortage_qty"] == 1
            assert capacitor["norm_value"] == "100n"
            assert capacitor["norm_footprint"] == "0805" and capacitor["matched_tag_id"] == "C1"
            _assert_status(
                _request(
                    base_url,
                    "/scan",
                    payload={"tag_id": "R1", "action": "in", "qty": 1, "event_id": "bom-restock"},
                    method="POST",
                ),
                200,
                "POST /scan BOM refresh",
            )
            refreshed = _assert_status(
                _request(base_url, "/bom?batch_id=smoke-bom"), 200, "GET /bom refreshed"
            )
            assert next(row for row in refreshed if row["designator"] == "R1")["shortage_qty"] == 0
            assert _request(base_url, "/bom/batches")[0] == 200

            alerts = _assert_status(
                _request(base_url, "/alerts?status=OPEN&severity=CRITICAL"),
                200,
                "GET /alerts filters",
            )
            assert alerts
            alert = alerts[0]
            assert {
                "id", "alert_type", "tag_id", "message", "created_at",
                "rule_code", "severity", "status", "occurrence_count",
                "scan_id", "updated_at", "resolved_at",
            } <= alert.keys()
            resolve_result = _assert_status(
                _request(
                    base_url,
                    f"/alerts/{alert['id']}/resolve",
                    payload={},
                    method="PATCH",
                ),
                200,
                "PATCH /alerts resolve",
            )
            assert resolve_result["alert"]["status"] == "RESOLVED"
            legacy_alerts = _assert_status(_request(base_url, "/alerts"), 200, "GET /alerts legacy")
            assert {
                "id", "alert_type", "tag_id", "message", "created_at",
                "rule_code", "severity", "status", "occurrence_count",
                "scan_id", "updated_at", "resolved_at",
            } <= legacy_alerts[0].keys()
            assert any(row["rule_code"] == "BOM_SHORTAGE" for row in legacy_alerts)

            patched_rule = _assert_status(
                _request(
                    base_url,
                    "/rules/DEBOUNCE_SCAN",
                    payload={"threshold": 5.0},
                    method="PATCH",
                ),
                200,
                "PATCH /rules",
            )
            assert patched_rule["threshold"] == 5.0
            status_response = _assert_status(_request(base_url, "/status"), 200, "GET /status")
            assert status_response["database_ok"] is True
            assert status_response["item_count"] == 5
            assert status_response["quarantine_count"] == 1
            assert status_response["critical_alert_count"] == 1
            assert status_response["pending_captures"] == 0
            assert status_response["latest_bom_shortage_count"] == 0
            assert len(status_response["rules"]) == 7

            conn = sqlite3.connect(env["DB_PATH"])
            try:
                queue_status = conn.execute(
                    "SELECT status FROM capture_queue WHERE id = ?", (job["id"],)
                ).fetchone()[0]
                bom_alert_status = conn.execute(
                    "SELECT status FROM alerts WHERE rule_code = 'BOM_SHORTAGE'"
                ).fetchone()[0]
                last_image_url = conn.execute(
                    "SELECT last_image_url FROM items WHERE tag_id = 'R1'"
                ).fetchone()[0]
                assert queue_status == "DONE"
                assert bom_alert_status == "RESOLVED"
                assert last_image_url == manual_snapshot["image_url"]
            finally:
                conn.close()

            print(
                "PASS test_smoke: existing routes, form 422, C5 dedupe/debounce/OLED, "
                "quarantine and stock guard, trigger/snapshot JPEG+duplicate+dark+RGB565, "
                "BOM footprintless refresh, alert resolution, rules and status"
            )
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    main()
