#include "config_pins.h"

#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <esp_camera.h>
#include <img_converters.h>
#include <stdlib.h>

unsigned long lastPollMs = 0;
unsigned long lastWifiAttemptMs = 0;
bool cameraReady = false;

void ensureWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  if (millis() - lastWifiAttemptMs < 5000) return;
  lastWifiAttemptMs = millis();
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

bool initializeCamera() {
  camera_config_t config;
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = CAM_D0_GPIO_NUM;
  config.pin_d1 = CAM_D1_GPIO_NUM;
  config.pin_d2 = CAM_D2_GPIO_NUM;
  config.pin_d3 = CAM_D3_GPIO_NUM;
  config.pin_d4 = CAM_D4_GPIO_NUM;
  config.pin_d5 = CAM_D5_GPIO_NUM;
  config.pin_d6 = CAM_D6_GPIO_NUM;
  config.pin_d7 = CAM_D7_GPIO_NUM;
  config.pin_xclk = CAM_XCLK_GPIO_NUM;
  config.pin_pclk = CAM_PCLK_GPIO_NUM;
  config.pin_vsync = CAM_VSYNC_GPIO_NUM;
  config.pin_href = CAM_HREF_GPIO_NUM;
  config.pin_sccb_sda = CAM_SIOD_GPIO_NUM;
  config.pin_sccb_scl = CAM_SIOC_GPIO_NUM;
  config.pin_pwdn = CAM_PWDN_GPIO_NUM;
  config.pin_reset = CAM_RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_RGB565;
  config.frame_size = FRAMESIZE_QVGA;
  config.jpeg_quality = 12;

  const bool hasPsram = psramFound();
  config.fb_count = hasPsram ? 2 : 1;
  config.fb_location = hasPsram ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  config.grab_mode = hasPsram ? CAMERA_GRAB_LATEST : CAMERA_GRAB_WHEN_EMPTY;

  const esp_err_t result = esp_camera_init(&config);
  if (result != ESP_OK) {
    Serial.printf("Camera init failed: 0x%x\n", result);
    return false;
  }
  Serial.printf("Camera ready: QVGA RGB565, PSRAM=%s, fb_count=%u\n",
                hasPsram ? "yes" : "no", config.fb_count);
  return true;
}

String snapshotUrl(int scanId, int captureId, bool raw565) {
  String url = String(SERVER_BASE_URL) + "/snapshot?device_id=" + CAM_DEVICE_ID;
  if (scanId > 0) url += "&scan_id=" + String(scanId);
  if (captureId > 0) url += "&capture_id=" + String(captureId);
  if (raw565) url += "&raw_width=320&raw_height=240";
  return url;
}

int postImage(const String &url, const char *contentType, const uint8_t *bytes, size_t length) {
  HTTPClient http;
  http.setTimeout(10000);
  if (!http.begin(url)) {
    Serial.println("Could not initialize snapshot HTTP request.");
    return -1;
  }
  http.addHeader("Content-Type", contentType);
  const int status = http.sendRequest("POST", const_cast<uint8_t *>(bytes), length);
  Serial.printf("POST /snapshot -> %d %s\n", status,
                status > 0 ? http.getString().c_str() : "request failed");
  http.end();
  return status;
}

bool captureAndPost(int scanId, int captureId) {
  if (!cameraReady) {
    Serial.println("Cannot capture: camera is not initialized.");
    return false;
  }
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("Cannot capture: Wi-Fi is offline.");
    return false;
  }

  camera_fb_t *warmup = esp_camera_fb_get();
  if (warmup) esp_camera_fb_return(warmup);
  else Serial.println("Warmup frame unavailable; attempting capture.");

  camera_fb_t *frame = esp_camera_fb_get();
  if (!frame) {
    Serial.println("Camera frame capture failed.");
    return false;
  }

  uint8_t *jpgBuf = nullptr;
  size_t jpgLen = 0;
  const bool converted = frame2jpg(frame, 80, &jpgBuf, &jpgLen);
  int status = -1;
  if (converted && jpgBuf && jpgLen > 0) {
    const String url = snapshotUrl(scanId, captureId, false);
    status = postImage(url, "image/jpeg", jpgBuf, jpgLen);
  } else {
    Serial.println("frame2jpg failed; sending raw RGB565 fallback.");
    const String url = snapshotUrl(scanId, captureId, true);
    status = postImage(url, "application/octet-stream", frame->buf, frame->len);
  }

  if (jpgBuf) free(jpgBuf);
  esp_camera_fb_return(frame);
  return status >= 200 && status < 300;
}

void pollTriggerQueue() {
  if (WiFi.status() != WL_CONNECTED) return;
  const String url = String(SERVER_BASE_URL) + "/trigger/poll?device_id=" + CAM_DEVICE_ID;
  HTTPClient http;
  http.setTimeout(4000);
  if (!http.begin(url)) return;
  const int status = http.GET();
  if (status <= 0) {
    Serial.printf("GET /trigger/poll failed: %d\n", status);
    http.end();
    return;
  }

  const String body = http.getString();
  http.end();
  JsonDocument response;
  const DeserializationError error = deserializeJson(response, body);
  if (error) {
    Serial.printf("Invalid trigger response: %s\n", error.c_str());
    return;
  }

  const char *state = response["status"] | "idle";
  JsonVariantConst job = response["job"];
  if (strcmp(state, "claimed") != 0 || job.isNull()) return;

  // Backend poll shape: {status:"claimed",job:{id,target_device,tag_id,scan_id,status,created_at,expires_at,completed_at}}.
  const int captureId = job["id"] | 0;
  const int scanId = job["scan_id"] | 0;
  Serial.printf("Claimed capture job %d for scan %d.\n", captureId, scanId);
  captureAndPost(scanId, captureId);
}

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(25);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  lastWifiAttemptMs = millis();
  cameraReady = initializeCamera();
  Serial.println("ESP32 camera worker ready. Send 'snap' for manual capture.");
}

void loop() {
  ensureWifi();
  if (Serial.available()) {
    String command = Serial.readStringUntil('\n');
    command.trim();
    command.toLowerCase();
    if (command == "snap") captureAndPost(0, 0);
  }
  if (millis() - lastPollMs >= 600) {
    lastPollMs = millis();
    pollTriggerQueue();
  }
  delay(3);
}
