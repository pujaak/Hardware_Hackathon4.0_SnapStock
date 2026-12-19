SnapStock inventory
===================

Run from the project root (Windows PowerShell):

    .\venv\Scripts\Activate.ps1
    python -m pip install -r requirements.txt
    uvicorn main:app --reload --host 0.0.0.0 --port 8000

Open http://localhost:8000 for the dashboard or http://localhost:8000/docs
for the API reference. The default SQLite database is backend/data/inventory.db.
The older command `uvicorn server:app` remains supported and runs the same app.

Inventory setup
---------------

Add each product from the dashboard with a unique RFID tag ID. A normal scan
records a stock movement: `in` adds the requested quantity and `out` removes
it. Attempts to remove more than available stock are rejected and create an
alert. Low stock, unknown tags, and movement history are shown on the dashboard.

Device API
----------

* `POST /scan` accepts JSON with `tag_id`, `action` (`in` or `out`), `qty`,
  optional `device_id`, and optional unique `event_id`. Reuse the same event ID
  for retries so a device cannot count the same movement twice.
* `POST /log` accepts the earlier ESP32-C5 packet format:
  `{"uid":"TAG-ID","direction":"IN","ts":1730000000,"device":"esp32-c5"}`.
  The UID must match an item tag registered in the dashboard. `ts` and `device`
  are optional; positive timestamps deduplicate retries, and physical scans are
  debounced per tag/device using the `DEBOUNCE_SCAN` rule. Accepted events
  return four `oled_lines` strings, each no longer than 21 characters.
* `POST /scan/photo` accepts multipart form fields `tag_id`, `action`, `qty`,
  `device_id`, optional `event_id`, and a JPEG, PNG, or WebP file field named
  `photo`. Photos up to 8 MiB are stored locally and linked to the movement.
  The dashboard form supports a phone camera or selecting an image.
* `GET /status`, `GET /rules`, and `PATCH /rules/{rule_code}` expose system
  health and automation settings. `PATCH /alerts/{id}/resolve` resolves alerts.
* Cameras can poll `GET /trigger/poll?device_id=cam-01`; accepted C5 scans queue
  a capture for `cam-01`. `POST /trigger/manual` creates a manual capture job.
  `POST /snapshot` accepts multipart `file`/`image` fields or raw request bytes.
  JPEG, PNG, BMP, and WebP are accepted; raw big-endian RGB565 requires
  `raw_width` and `raw_height`. Include `scan_id` or `log_id` to attach QC and
  image metadata to a movement.
* Upload a BOM CSV with `POST /bom/upload` (multipart file field or raw CSV,
  max 5 MiB); inspect it with `GET /bom` and `GET /bom/batches`. CSV columns
  recognize designator/reference, value, footprint, and quantity. Footprintless
  rows match by normalized value alone.

The backend applies additive schema migrations at startup; it does not remove
existing inventory tables or columns. Pillow is required for snapshot decoding
and image QC. Run the isolated integration smoke test with:

    .\venv\Scripts\python.exe backend\test_smoke.py

The test starts a temporary server and uses a temporary SQLite database; it
does not migrate the active inventory database.

Images are retained as movement evidence. The system does not guess item IDs
or quantities from photos; use the associated RFID tag and enter the actual
movement quantity. Photos are stored under backend/uploads.
