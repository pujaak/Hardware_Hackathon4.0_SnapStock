# SnapStock

Step 4: Run it & test like the ESP32 is already plugged in
In your terminal (with (venv) active, inside inventory-backend/):

PowerShell
python seed.py
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000