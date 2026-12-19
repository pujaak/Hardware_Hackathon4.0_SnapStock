import sqlite3
def get_connection():
    conn = sqlite3.connect("inventory.db")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def creat_tables():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""CREATE TABLE IF NOT EXISTS products (
uid TEXT PRIMARY KEY, 
name TEXT NOT NULL)
""")
    conn.commit()
    conn.close()

# -----------------------------------

