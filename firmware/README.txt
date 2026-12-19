SnapStock dual-ESP32 firmware

Build each device separately from its matching Arduino sketch folder:

  firmware/esp32_rfid_oled/
  firmware/esp32_cam_snapshot/

Each folder contains a complete, matching-name .ino sketch and its own
config_pins.h. They are self-contained and do not include files from a parent
directory. The root-level sketches and config_pins.h are retained as source
copies; keep configuration changes synchronized if you update them.

Before flashing, edit config_pins.h in each sketch folder with the Wi-Fi
credentials and laptop IPv4 address. Confirm the TODO_CONFIRM pin assignments
against the exact boards.
Install ArduinoJson 7.x, MFRC522, Adafruit GFX, and Adafruit SSD1306 libraries.
The camera sketch also requires the ESP32 Arduino camera driver/converter.

Use an ESP32-C5 board for esp32_rfid_oled and an AI-Thinker ESP32-CAM board for
esp32_cam_snapshot. The camera firmware sends QVGA RGB565 frames, attempts
software JPEG conversion, and uses the backend's raw RGB565 fallback if needed.
