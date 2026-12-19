 # SnapStock
**SnapStock** is a dual-device inventory-tracking system that combines RFID scanning, an ESP32 camera, and a web dashboard. A tagged item is scanned by an ESP32-C5 RFID station, and the FastAPI backend records stock movements, detects low-stock or unknown-tag conditions, and optionally queues a second ESP32-CAM image for visual evidence.

## Problem
Small workshops and inventory teams often track stock by memory or manual registers. This creates errors, delayed updates, duplicate entries, and no evidence for physical movements. SnapStock addresses this by making an RFID scan the trigger for an immediate, timestamped, server-verified stock update.
## Target Users
- Workshop and lab managers
- Small retail or component stores
- Makerspaces and prototype teams
- Hardware or electronics inventory operators
- Educational teams learning RFID, IoT, and inventory systems
## Features
- Add inventory items with a unique RFID tag ID, name, quantity, and minimum quantity
- Record `IN` and `OUT` stock movements from an RFID device
- Reject stock removals that exceed available quantity
- Generate alerts for low stock and unknown RFID tags
- Debounce repeated physical scans
- Deduplicate retries with movement or event IDs
- Display status messages on a 128 x 64 SSD1306 OLED
- Queue and capture evidence photos with an ESP32-CAM
- Upload movement photos from a browser or phone
- Import BOM CSV data and compare components with inventory
- View live inventory totals, movement history, alerts, and automation rules
- Serve an interactive API at `/docs`


## System Overview
<img width="2156" height="1004" alt="gemini-mermaid" src="https://github.com/user-attachments/assets/75c7f1cc-7ae7-4fff-a78b-9662c19c6ae9" />

The RFID firmware sends the tag UID, movement direction, timestamp, and device ID to `POST /log`. The backend checks the UID against the item catalog, updates stock, creates alerts when needed, and queues a camera capture for accepted scans.

## Hardware
| Component | Purpose | Quantity |
|---|---|---:|
| ESP32-C5 board | RFID station and OLED controller | 1 |
| AI-Thinker ESP32-CAM (or equivalent ESP32-S CAM) | Evidence photo capture | 1 |
| MFRC522 13.56 MHz RFID reader | Reads inventory tags | 1 |
| 13.56 MHz RFID cards/tags | Identifies inventory items | As needed |
| SSD1306 128 x 64 I2C OLED | Local scan status and error feedback | 1 |
| 5 V USB power supply | Powers ESP32 boards | 2 recommended |
| Jumper wires | ESP32-to-peripheral connections | 1 set |
| Breadboard | Prototype assembly | 1 |
| Laptop or mini-PC | Runs the FastAPI server and dashboard | 1 |
| Ethernet cable or Wi-Fi network | Connects devices to the server | 1 or 2 |
> The ESP32-C5 and MFRC522 pin assignments in `firmware/config_pins.h` are marked `TODO_CONFIRM`. Confirm them against the exact ESP32-C5 board revision before use.
## Wiring
### ESP32-C5 + MFRC522
| MFRC522 pin | ESP32-C5 GPIO | Notes |
|---|---:|---|
| SDA/SS | 6 | Chip select |
| SCK | 21 | SPI clock |
| MOSI | 22 | SPI master-out |
| MISO | 23 | SPI master-in |
| RST | 7 | Reset |
| 3.3 V | 3.3 V | Do not connect to 5 V |
| GND | GND | Common ground |
### ESP32-C5 + SSD1306 OLED
| OLED pin | ESP32-C5 GPIO |
|---|---:|
| SDA | 4 |
| SCL | 5 |
| VCC | 3.3 V |
| GND | GND |

## PCB and Mechanical Files

<img width="556" height="431" alt="Screenshot 2026-12-18 102014" src="https://github.com/user-attachments/assets/569e46d1-bb61-4564-a153-e40b1af7feb9" />
<img width="445" height="415" alt="Screenshot 2026-12-18 101935" src="https://github.com/user-attachments/assets/e13403fd-8c08-4989-9fac-afaa9c14e962" />



## Firmware
Two Arduino sketches are included:
| Sketch | Board | Responsibility |
|---|---|---|
| `firmware/esp32_rfid_oled/esp32_rfid_oled.ino` | ESP32-C5 | RFID scan, direction control, OLED feedback |
| `firmware/esp32_cam_snapshot/esp32_cam_snapshot.ino` | ESP32-CAM | Poll capture jobs and upload snapshots |
Root-level copies in `firmware/` are retained as source mirrors. Keep matching sketch folders and root copies synchronized.
### Firmware Libraries
Install these Arduino libraries:
- ArduinoJson 7.x
- MFRC522
- Adafruit GFX
- Adafruit SSD1306
- ESP32 Arduino camera driver and converter
### Configure and Flash
1. Open `firmware/esp32_rfid_oled/esp32_rfid_oled.ino` in Arduino IDE.
2. Edit `firmware/esp32_rfid_oled/config_pins.h`.
3. Set `WIFI_SSID`, `WIFI_PASSWORD`, `SERVER_BASE_URL`, and the matching RFID pins.
4. Select the ESP32-C5 board and upload.
5. Open Serial Monitor at `115200` baud.
6. Send `IN` or `OUT` to change the scan direction.
7. Open `firmware/esp32_cam_snapshot/esp32_cam_snapshot.ino`.
8. Edit `firmware/esp32_cam_snapshot/config_pins.h`.
9. Confirm the AI-Thinker camera pin assignments and set the Wi-Fi/server values.
10. Select the ESP32-CAM board and upload.
11. Send `snap` over Serial to test a manual capture, or use the dashboard trigger.
Set `UID_USE_COLONS` to `1` only when configured inventory tag IDs use colon-formatted UIDs.
## Backend and Dashboard Setup
### Windows
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```
### macOS / Linux
```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```
Open:
- Dashboard: `http://localhost:8000`
- API documentation: `http://localhost:8000/docs`
- Health check: `http://localhost:8000/health`
### Seed Starter Inventory
```bash
python backend/seed.py
```
This creates starter entries for:
| Tag ID | Item | Quantity | Minimum |
|---|---|---:|---:|
| A101 | Steel Bolt M8 | 20 | 5 |
| B202 | Copper Wire Spool | 8 | 5 |
| C303 | Bearing Ring 12mm | 4 | 5 |
## Test
The isolated smoke test starts a temporary server and SQLite database:
```bash
python backend/test_smoke.py
```
It does not modify the active inventory database.
## API Summary
| Method | Path | Purpose |
|---|---|---|
| `POST` | `/log` | RFID firmware movement log |
| `POST` | `/scan` | JSON inventory scan |
| `POST` | `/scan/photo` | Movement with an image |
| `GET` | `/summary` | Dashboard totals |
| `GET` | `/items` | List inventory |
| `POST` | `/items` | Register an item |
| `GET` | `/alerts` | List inventory alerts |
| `PATCH` | `/alerts/{id}/resolve` | Resolve an alert |
| `GET` | `/status` | System health |
| `GET` | `/rules` | Automation rules |
| `PATCH` | `/rules/{rule_code}` | Update a rule |
| `GET` | `/trigger/poll` | Camera poll endpoint |
| `POST` | `/trigger/manual` | Queue a manual capture |
| `POST` | `/snapshot` | Upload a JPEG, PNG, BMP, WebP, or raw RGB565 snapshot |
| `POST` | `/bom/upload` | Import a BOM CSV |
| `GET` | `/bom/batches` | List imported BOM batches |

## Project Media
<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/23604ada-7f0a-4780-a6c6-c4efd0fb35da" />


