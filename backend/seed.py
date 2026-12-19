from app.database import get_db, init_db

SAMPLE_ITEMS = [
    ("A101", "Steel Bolt M8", 20, 5),
    ("B202", "Copper Wire Spool", 8, 5),
    ("C303", "Bearing Ring 12mm", 4, 5),
]


def seed() -> None:
    init_db()
    with get_db() as conn:
        conn.executemany(
            """
            INSERT OR IGNORE INTO items (tag_id, name, current_qty, min_qty)
            VALUES (?, ?, ?, ?)
            """,
            SAMPLE_ITEMS,
        )
    print("Seed complete. Starter items are ready.")


if __name__ == "__main__":
    seed()