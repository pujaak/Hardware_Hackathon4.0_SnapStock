#pragma once

#define WIFI_SSID "YOUR_WIFI_NAME"
#define WIFI_PASSWORD "YOUR_WIFI_PASSWORD"
#define SERVER_BASE_URL "http://YOUR_LAPTOP_IPV4:8000"

#define RFID_DEVICE_ID "esp32-c5"
#define CAM_DEVICE_ID "cam-01"
#define DEFAULT_DIRECTION "OUT"

// Existing items.tag_id samples are plain IDs (no colons); set to 1 only for colon-formatted UIDs.
#define UID_USE_COLONS 0

// ESP32-C5 RFID + SSD1306. TODO_CONFIRM these board-specific pin assignments.
#define RC522_SS_PIN 6       // TODO_CONFIRM
#define RC522_SCK_PIN 21     // TODO_CONFIRM
#define RC522_MOSI_PIN 22    // TODO_CONFIRM
#define RC522_MISO_PIN 23    // TODO_CONFIRM
#define RC522_RST_PIN 7      // TODO_CONFIRM
#define OLED_SDA_PIN 4       // TODO_CONFIRM
#define OLED_SCL_PIN 5       // TODO_CONFIRM
#define OLED_I2C_ADDRESS 0x3C
#define OLED_WIDTH 128
#define OLED_HEIGHT 64

// AI-Thinker ESP32S-CAM. TODO_CONFIRM against the specific RHYX-M21-45 revision.
#define CAM_PWDN_GPIO_NUM 32   // TODO_CONFIRM
#define CAM_RESET_GPIO_NUM -1  // TODO_CONFIRM
#define CAM_XCLK_GPIO_NUM 0    // TODO_CONFIRM
#define CAM_SIOD_GPIO_NUM 26   // TODO_CONFIRM
#define CAM_SIOC_GPIO_NUM 27   // TODO_CONFIRM
#define CAM_D7_GPIO_NUM 35     // TODO_CONFIRM
#define CAM_D6_GPIO_NUM 34     // TODO_CONFIRM
#define CAM_D5_GPIO_NUM 39     // TODO_CONFIRM
#define CAM_D4_GPIO_NUM 36     // TODO_CONFIRM
#define CAM_D3_GPIO_NUM 21     // TODO_CONFIRM
#define CAM_D2_GPIO_NUM 19     // TODO_CONFIRM
#define CAM_D1_GPIO_NUM 18     // TODO_CONFIRM
#define CAM_D0_GPIO_NUM 5      // TODO_CONFIRM
#define CAM_VSYNC_GPIO_NUM 25  // TODO_CONFIRM
#define CAM_HREF_GPIO_NUM 23   // TODO_CONFIRM
#define CAM_PCLK_GPIO_NUM 22   // TODO_CONFIRM
