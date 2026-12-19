#include "config_pins.h"

#include <WiFi.h>
#include <HTTPClient.h>
#include <SPI.h>
#include <Wire.h>
#include <MFRC522.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <ArduinoJson.h>
#include <time.h>

MFRC522 rfid(RC522_SS_PIN, RC522_RST_PIN);
Adafruit_SSD1306 display(OLED_WIDTH, OLED_HEIGHT, &Wire, -1);

String direction = DEFAULT_DIRECTION;
String previousUid;
unsigned long previousScanMs = 0;
unsigned long lastWifiAttemptMs = 0;
bool ntpStarted = false;

void showLines(const String lines[4]) {
  display.clearDisplay();
  display.setTextSize(1);
  display.setTextColor(SSD1306_WHITE);
  for (uint8_t row = 0; row < 4; row++) {
    display.setCursor(0, row * 15);
    display.println(lines[row].substring(0, 21));
  }
  display.display();
}

void showMessage(const String &message) {
  String lines[4] = {"SnapStock", message.substring(0, 21), "", ""};
  showLines(lines);
}

void ensureWifi() {
  if (WiFi.status() == WL_CONNECTED) {
    if (!ntpStarted) {
      configTime(0, 0, "pool.ntp.org", "time.nist.gov");
      ntpStarted = true;
    }
    return;
  }
  if (millis() - lastWifiAttemptMs < 5000) return;
  lastWifiAttemptMs = millis();
  Serial.println("Connecting to Wi-Fi…");
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

String readUid() {
  char formatted[32] = {0};
  size_t used = 0;
  for (byte index = 0; index < rfid.uid.size; index++) {
#if UID_USE_COLONS
    int written = snprintf(formatted + used, sizeof(formatted) - used,
                           index == 0 ? "%02X" : ":%02X", rfid.uid.uidByte[index]);
#else
    int written = snprintf(formatted + used, sizeof(formatted) - used,
                           "%02X", rfid.uid.uidByte[index]);
#endif
    if (written <= 0 || static_cast<size_t>(written) >= sizeof(formatted) - used) break;
    used += static_cast<size_t>(written);
  }
  return String(formatted);
}

void renderResponse(const String &body, int httpStatus) {
  JsonDocument response;
  DeserializationError error = deserializeJson(response, body);
  String lines[4];
  if (!error && response["oled_lines"].is<JsonArray>()) {
    JsonArrayConst rows = response["oled_lines"].as<JsonArrayConst>();
    for (uint8_t index = 0; index < 4; index++) {
      lines[index] = rows.size() > index ? String(rows[index].as<const char *>()) : "";
    }
    showLines(lines);
    return;
  }

  String fallback;
  if (!error && response["display"].is<const char *>()) {
    fallback = response["display"].as<String>();
  } else if (!error && response["message"].is<const char *>()) {
    fallback = response["message"].as<String>();
  } else if (!error && response["detail"].is<const char *>()) {
    fallback = response["detail"].as<String>();
  }
  if (fallback.isEmpty()) fallback = "HTTP " + String(httpStatus);
  showMessage(fallback);
}

void postScan(const String &uid) {
  if (WiFi.status() != WL_CONNECTED) {
    showMessage("Wi-Fi offline");
    Serial.println("Scan not sent: Wi-Fi is offline.");
    return;
  }

  time_t now = time(nullptr);
  const long long timestamp = now > 1700000000 ? static_cast<long long>(now) : 0;
  JsonDocument packet;
  packet["uid"] = uid;
  packet["direction"] = direction;
  packet["ts"] = timestamp;
  packet["device"] = RFID_DEVICE_ID;
  String payload;
  serializeJson(packet, payload);

  HTTPClient http;
  const String url = String(SERVER_BASE_URL) + "/log";
  http.begin(url);
  http.addHeader("Content-Type", "application/json");
  http.setTimeout(5000);
  const int status = http.POST(payload);
  const String response = status > 0 ? http.getString() : String();
  Serial.printf("POST /log -> %d %s\n", status, response.c_str());
  if (status > 0) renderResponse(response, status);
  else showMessage("HTTP request failed");
  http.end();
}

void readSerialCommands() {
  if (!Serial.available()) return;
  String command = Serial.readStringUntil('\n');
  command.trim();
  command.toUpperCase();
  if (command == "IN" || command == "OUT") {
    direction = command;
    showMessage("Direction: " + direction);
    Serial.println("Direction set to " + direction);
  }
}

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(25);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  lastWifiAttemptMs = millis();

  Wire.begin(OLED_SDA_PIN, OLED_SCL_PIN);
  if (display.begin(SSD1306_SWITCHCAPVCC, OLED_I2C_ADDRESS)) {
    showMessage("Starting RFID…");
  } else {
    Serial.println("SSD1306 initialization failed.");
  }

  SPI.begin(RC522_SCK_PIN, RC522_MISO_PIN, RC522_MOSI_PIN, RC522_SS_PIN);
  rfid.PCD_Init();
  Serial.println("ESP32-C5 RFID ready. Send IN or OUT to change direction.");
}

void loop() {
  ensureWifi();
  readSerialCommands();

  if (!rfid.PICC_IsNewCardPresent() || !rfid.PICC_ReadCardSerial()) {
    delay(5);
    return;
  }

  const String uid = readUid();
  const unsigned long nowMs = millis();
  const bool localBounce = uid == previousUid && nowMs - previousScanMs < 900;
  previousUid = uid;
  previousScanMs = nowMs;

  if (localBounce) {
    Serial.println("Local 900 ms duplicate suppressed.");
  } else {
    Serial.printf("RFID %s direction=%s\n", uid.c_str(), direction.c_str());
    postScan(uid);
  }

  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();
}
