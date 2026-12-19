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