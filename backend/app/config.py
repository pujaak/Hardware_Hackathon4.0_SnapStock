import os
from pathlib import Path

# Points to the main "inventory-backend" folder regardless of where you run Python from
BASE_DIR = Path(__file__).resolve().parent.parent

# Read paths from environment variables if a server provides them; otherwise use local folders
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR / "data"))
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", BASE_DIR / "uploads"))
DB_PATH = Path(os.getenv("DB_PATH", DATA_DIR / "inventory.db"))

# Create folders automatically if they don't exist yet
DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)