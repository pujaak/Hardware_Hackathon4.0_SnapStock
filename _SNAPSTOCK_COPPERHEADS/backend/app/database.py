import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH


def _connect() -> sqlite3.Connection:
    # check_same_thread=False allows FastAPI's worker threads to open/close cleanly
    conn = sqlite3.connect(DB_PATH, timeout=10.0, check_same_thread=False)

    # Lets us read columns by name (row["tag_id"]) instead of guessing numbers (row[0])
    conn.row_factory = sqlite3.Row

    # Per-connection safety rules
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


@contextmanager
def get_db():
    """
    Opens a fresh DB connection for one request.
    - If everything finishes cleanly -> saves (commit).
    - If any error happens          -> undoes everything (rollback).
    - Always closes the connection when done.
    """
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Creates the tables once at startup (safe to run every time the app starts)."""
    with get_db() as conn:
        # WAL is stored permanently inside the DB file, so setting it here once is enough
        conn.execute("PRAGMA journal_mode = WAL;")

        conn.executescript(
            """
            -- Master list of factory items tied to RFID tags
            CREATE TABLE IF NOT EXISTS items (
                tag_id      TEXT PRIMARY KEY,
                name        TEXT NOT NULL,
                current_qty INTEGER NOT NULL DEFAULT 0 CHECK (current_qty >= 0),
                min_qty     INTEGER NOT NULL DEFAULT 5 CHECK (min_qty >= 0),
                updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
            );

            -- Every completed IN/OUT movement (audit trail)
            -- Notice tag_id is plain TEXT with no strict foreign key so we can even track history cleanly
            CREATE TABLE IF NOT EXISTS scans (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id    TEXT UNIQUE,          -- Optional receipt ID to block duplicate Wi-Fi retries
                tag_id      TEXT NOT NULL,
                action      TEXT NOT NULL CHECK (action IN ('in', 'out')),
                qty         INTEGER NOT NULL CHECK (qty > 0),
                device_id   TEXT NOT NULL DEFAULT 'unknown',
                photo_path  TEXT,
                created_at  TEXT NOT NULL DEFAULT (datetime('now'))
            );

            -- Automatic warnings for the dashboard
            CREATE TABLE IF NOT EXISTS alerts (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_type  TEXT NOT NULL CHECK (alert_type IN ('low_stock', 'stock_mismatch', 'unknown_tag')),
                tag_id      TEXT,
                message     TEXT NOT NULL,
                created_at  TEXT NOT NULL DEFAULT (datetime('now'))
            );

            -- Indexes work like a book's index page: fast lookups even with thousands of scans
            CREATE INDEX IF NOT EXISTS idx_scans_tag_created ON scans(tag_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_alerts_created ON alerts(created_at DESC);
            """
        )