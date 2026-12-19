import sqlite3
from contextlib import contextmanager

from app.config import DB_PATH


ITEM_COLUMNS = {
    "sku": "TEXT DEFAULT ''",
    "category": "TEXT DEFAULT 'component'",
    "value": "TEXT DEFAULT ''",
    "footprint": "TEXT DEFAULT ''",
    "location": "TEXT DEFAULT 'BIN-A1'",
    "unit": "TEXT DEFAULT 'pcs'",
    "status": "TEXT DEFAULT 'ACTIVE'",
    "last_image_url": "TEXT",
}
SCAN_COLUMNS = {
    "image_sha256": "TEXT",
    "image_luma": "REAL",
    "image_sharpness": "REAL",
    "image_qc_status": "TEXT DEFAULT 'NONE'",
    "meta_json": "TEXT DEFAULT '{}'",
    "debounced": "INTEGER NOT NULL DEFAULT 0",
}
ALERT_COLUMNS = {
    "rule_code": "TEXT",
    "severity": "TEXT DEFAULT 'WARN'",
    "status": "TEXT DEFAULT 'OPEN'",
    "occurrence_count": "INTEGER DEFAULT 1",
    "scan_id": "INTEGER",
    "updated_at": "TEXT",
    "resolved_at": "TEXT",
}

DEFAULT_RULES = (
    ("DEBOUNCE_SCAN", 1, 3.0, "Debounce repeat physical scans for 3 seconds per tag and device."),
    ("AUTO_TRIGGER_CAMERA", 1, 30.0, "Queue camera capture after accepted scans; capture job TTL is 30 seconds."),
    ("LOW_STOCK_ALERT", 1, 1.0, "Alert when current_qty is at or below each item's min_qty; threshold is per-item."),
    ("BLOCK_NEGATIVE_STOCK", 1, 1.0, "Block stock-out movements that would make current_qty negative."),
    ("IMAGE_QC_CHECK", 1, 12.0, "Reject neither image nor movement; flag images with Laplacian sharpness below 12."),
    ("DUPLICATE_IMAGE_CHECK", 1, 1.0, "Flag a SHA-256 image already linked to another scan."),
    ("AUTO_RESOLVE_ALERTS", 1, 1.0, "Resolve open low-stock and BOM shortage alerts when the condition clears."),
)


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        DB_PATH,
        timeout=10.0,
        check_same_thread=False,
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def get_db(write: bool = False):
    """Open a connection, using an explicit immediate transaction for writes."""
    conn = _connect()
    try:
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if write:
            conn.commit()
    except Exception:
        if write:
            conn.rollback()
        raise
    finally:
        conn.close()


def _add_missing_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for column, definition in columns.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db() -> None:
    """Create the original schema and apply additive, repeatable contract migrations."""
    conn = _connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    finally:
        conn.close()

    with get_db(write=True) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS items (
                tag_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                current_qty INTEGER NOT NULL DEFAULT 0 CHECK (current_qty >= 0),
                min_qty INTEGER NOT NULL DEFAULT 5 CHECK (min_qty >= 0),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT UNIQUE,
                tag_id TEXT NOT NULL,
                action TEXT NOT NULL CHECK (action IN ('in', 'out')),
                qty INTEGER NOT NULL CHECK (qty > 0),
                device_id TEXT NOT NULL DEFAULT 'unknown',
                photo_path TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_type TEXT NOT NULL CHECK (
                    alert_type IN ('low_stock', 'stock_mismatch', 'unknown_tag')
                ),
                tag_id TEXT,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )

        _add_missing_columns(conn, "items", ITEM_COLUMNS)
        _add_missing_columns(conn, "scans", SCAN_COLUMNS)
        _add_missing_columns(conn, "alerts", ALERT_COLUMNS)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS capture_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_device TEXT NOT NULL,
                tag_id TEXT,
                scan_id INTEGER,
                status TEXT NOT NULL DEFAULT 'PENDING',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                expires_at TEXT NOT NULL,
                completed_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bom_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id TEXT NOT NULL,
                designator TEXT NOT NULL DEFAULT '',
                part_name TEXT NOT NULL DEFAULT '',
                raw_value TEXT NOT NULL DEFAULT '',
                norm_value TEXT NOT NULL DEFAULT '',
                raw_footprint TEXT NOT NULL DEFAULT '',
                norm_footprint TEXT NOT NULL DEFAULT '',
                required_qty INTEGER NOT NULL DEFAULT 1,
                available_qty INTEGER NOT NULL DEFAULT 0,
                shortage_qty INTEGER NOT NULL DEFAULT 0,
                matched_tag_id TEXT,
                matched_sku TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(batch_id, norm_value, norm_footprint)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS automation_rules (
                rule_code TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                threshold REAL NOT NULL DEFAULT 0,
                description TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_scans_tag_created ON scans(tag_id, created_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_scans_device_tag_created ON scans(device_id, tag_id, created_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_created ON alerts(created_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_status_rule ON alerts(status, rule_code)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_capture_status_expiry ON capture_queue(status, expires_at, id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_bom_batch_shortage ON bom_items(batch_id, shortage_qty)")
        conn.executemany(
            """
            INSERT OR IGNORE INTO automation_rules
                (rule_code, enabled, threshold, description)
            VALUES (?, ?, ?, ?)
            """,
            DEFAULT_RULES,
        )
