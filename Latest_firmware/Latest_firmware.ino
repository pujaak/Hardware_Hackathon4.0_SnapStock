/*
  ESP32-C5 Mini (N4) - RFID DRAWER INVENTORY (stand-alone, all data stored on the ESP32)

  FLOW (keypad + OLED):
    1. Scan a drawer tag            -> OLED shows item + current stock, yellow LEDs on
    2. Type quantity on keypad      -> '*' = backspace (on empty = cancel), 'D' = cancel
    3. Press '#'                    -> OK, now asks IN or OUT   ('*' = back to quantity)
    4. Press IN  -> stock + qty     Press OUT -> stock - qty    (green LEDs = done)
       OUT more than in stock -> red LEDs, "NOT ENOUGH", back to quantity entry
    Idle keys:  A = stock list on OLED    B = network info (IP / hotspot password)
                C = keypad test on OLED (30 s): shows which GPIOs each key/button connects
    No key for 30 s during entry -> cancelled

  DATA:
    - Stock counts saved in flash (NVS) on every change -> survive power off.
    - Every movement logged to LittleFS (/log.csv), newest 40 kept in RAM for the web page.
    - Web dashboard hosted on the ESP32:  http://<device-ip>/   or   http://inventory.local/
      live stock cards, history, add/remove/set from browser, CSV download, WiFi setup.

  WIFI:
    - Boot: try saved WiFi for 10 s. If it fails (or nothing saved) -> hotspot INV3456 / Kaju6789,
      open http://192.168.4.1 (dashboard + WiFi setup). The keypad keeps working in hotspot mode.
    - In hotspot mode, if nobody is connected for 2 min, it retries the saved WiFi by itself.
    - If home WiFi drops for 3 min, the hotspot comes up so you can still reach the dashboard.
    - Force hotspot: hold IN + OUT together while pressing reset.

  KEYPAD WIRING (header pin -> GPIO):
    pin1=15  pin2=26  pin3=27  pin4=9   (rows R1..R4)
    pin5=8   pin6=3   pin7=2   pin8=1   (columns C1..C4)
    pin9=10  extra column: IN button between pin9 & pin1, OUT button between pin9 & pin2
    If keys come out wrong/swapped, edit KEYMAP below (watch "KEY x" in the serial monitor).

  LEDS (6x WS2812B, chain order): LED1-2 RED = error, LED3-4 YELLOW = waiting for input,
                                  LED5-6 GREEN = ready (blinks after a save).  DATA PIN -> set LED_PIN below!

  Serial monitor (115200): i=info s=stock l=log p=hotspot f=erase WiFi settings R=reset stock to 1000 k=keypad test t=LED test

  Arduino IDE: Board "ESP32C5 Dev Module", Tools > USB CDC On Boot > Enabled
  Libraries: Adafruit SSD1306, Adafruit GFX, MFRC522 (miguelbalboa)
  LEDs use the ESP32 core's own RMT driver (no NeoPixel library needed). Needs ESP32 core 3.x.
*/

#include <SPI.h>
#include <Wire.h>
#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <LittleFS.h>
#include <time.h>
#include <sys/time.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <MFRC522.h>

// ===================== PINS =====================
#define RFID_SS    6
#define RFID_SCK   23
#define RFID_MOSI  24
#define RFID_MISO  25
#define RFID_RST   7

#define OLED_SDA   4
#define OLED_SCL   5
#define OLED_W     128
#define OLED_H     64
#define OLED_ROTATION 2      // 2 = rotated 180 degrees (0 = normal)

#define LED_PIN    28        // GPIO wired to the WS2812B DIN (data in)
#define LED_COUNT  6
#define LED_BRIGHTNESS 120   // 0-255

// Keypad: 4 rows x 5 columns (5th column = pin9 with IN/OUT buttons)
const uint8_t ROW_PINS[4] = {15, 26, 27, 9};       // pin1, pin2, pin3, pin4
const uint8_t COL_PINS[5] = {8, 3, 2, 1, 10};      // pin5, pin6, pin7, pin8, pin9
#define KEY_IN  'I'
#define KEY_OUT 'O'
// Remapped to match this keypad (its pin order is reversed: pins 1-4 are the columns D..1-column)
const char KEYMAP[4][5] = {
  {'D', 'C', 'B', 'A', KEY_IN },   // GPIO15 (pin1)
  {'#', '9', '6', '3', KEY_OUT},   // GPIO26 (pin2)
  {'0', '8', '5', '2', 0      },   // GPIO27 (pin3)
  {'*', '7', '4', '1', 0      },   // GPIO9  (pin4)
};
// Serial command 'k' = keypad test: prints which two GPIOs each pressed key/button connects
const uint8_t ALL_KP_PINS[9] = {15, 26, 27, 9, 8, 3, 2, 1, 10};
bool kpDebug = false;

// ===================== SETTINGS =====================
const char* AP_SSID   = "INV3456";     // hotspot name
const char* AP_PASS   = "Kaju6789";    // hotspot password (min 8 chars)
const char* MDNS_NAME = "inventory";   // http://inventory.local
const char* TZ_INFO   = "IST-5:30";    // India time, used for CSV export

const int32_t  START_QTY        = 1000;     // first boot / reset value
const int32_t  LOW_STOCK        = 100;      // dashboard shows "Low" below this
const int32_t  MAX_STOCK        = 9999999;
const uint8_t  MAX_QTY_DIGITS   = 5;        // max 99999 per entry

const uint32_t WIFI_TIMEOUT_MS    = 10000;
const uint32_t ENTRY_TIMEOUT_MS   = 30000;
const uint32_t INFO_TIMEOUT_MS    = 10000;
const uint32_t RESULT_HOLD_MS     = 2500;
const uint32_t RECONNECT_EVERY_MS = 10000;
const uint32_t AP_RETRY_IDLE_MS   = 120000;  // hotspot idle -> retry saved WiFi
const uint32_t STA_LOST_AP_MS     = 180000;  // WiFi gone this long -> start hotspot

const char*  LOG_FILE      = "/log.csv";
const char*  LOG_OLD       = "/log_old.csv";
const size_t LOG_MAX_BYTES = 32768;          // rotate when bigger (keeps ~2 files)
const int    LOG_RAM       = 40;             // entries shown on the dashboard

struct Item { const char* uid; const char* name; int32_t qty; };
Item items[] = {
  {"A3:F2:7D:14", "M4 NUTS",  0},
  {"D9:C3:AE:29", "M4 BOLT",  0},
  {"60:6D:97:58", "M2 NUTS",  0},
  {"E1:C0:3A:68", "M2 BOLTS", 0},
};
const int ITEM_COUNT = sizeof(items) / sizeof(items[0]);

// ===================== TYPES / GLOBALS =====================
enum State   { ST_IDLE, ST_QTY, ST_DIR, ST_INFO, ST_TEST };
enum LedMode { LED_OFF, LED_BOOT, LED_WAIT, LED_READY, LED_DONE, LED_ERROR };

struct Config { String ssid, pass, ip, gw, sn, dns; };

Adafruit_SSD1306  oled(OLED_W, OLED_H, &Wire, -1);
MFRC522           rfid(RFID_SS, RFID_RST);
Preferences       prefs;
WebServer         web(80);
DNSServer         dnsServer;
Config            cfg;

bool oledOk = false, rfidOk = false, booting = true;
byte oledAddr = 0x3C;

bool apActive = false, apForced = false, staTrying = false, mdnsOk = false, wasConnected = false;
uint32_t staTryStart = 0, apIdleSince = 0, staLostSince = 0, lastReconnect = 0;
String netOptions;

uint32_t seqNo = 0, rev = 1;
String logRing[LOG_RAM];
int logHead = 0, logCount = 0;

State state = ST_IDLE;
int curItem = -1, infoPage = 0;
String qtyBuf, hint;
uint32_t lastActivity = 0, holdUntil = 0, lastDraw = 0, hintUntil = 0;

LedMode ledTemp = LED_OFF;
uint32_t ledTempUntil = 0;

// ===================== SMALL HELPERS =====================
String htmlEsc(const String& s) {
  String o;
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '&') o += "&amp;";
    else if (c == '<') o += "&lt;";
    else if (c == '>') o += "&gt;";
    else if (c == '"') o += "&quot;";
    else if (c == '\'') o += "&#39;";
    else o += c;
  }
  return o;
}

String jsonEsc(const String& s) {
  String o;
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '"' || c == '\\') { o += '\\'; o += c; }
    else if ((uint8_t)c < 0x20) o += ' ';
    else o += c;
  }
  return o;
}

String fit(const String& s, unsigned int n) { return s.length() > n ? s.substring(0, n) : s; }

// UTC epoch if the clock is set (NTP or browser), otherwise 0
uint32_t nowEpoch() {
  time_t t = time(nullptr);
  return (t > 1700000000) ? (uint32_t)t : 0;
}

String fmtLocal(uint32_t e) {
  if (!e) return "";
  time_t t = e;
  struct tm tmv;
  localtime_r(&t, &tmv);
  char b[24];
  strftime(b, sizeof(b), "%Y-%m-%d %H:%M:%S", &tmv);
  return String(b);
}

// ===================== LEDS (WS2812B via RMT) =====================
rmt_data_t ledBits[LED_COUNT * 24];
bool ledRmtOk = false;
uint32_t ledLastSig = 0xFFFFFFFF;   // forces a redraw when reset

void ledsBegin() {
  // 10 MHz tick = 0.1 us per tick
  ledRmtOk = rmtInit(LED_PIN, RMT_TX_MODE, RMT_MEM_NUM_BLOCKS_1, 10000000);
  Serial.printf("LEDs on GPIO%d: %s\n", LED_PIN, ledRmtOk ? "RMT OK" : "RMT INIT FAILED");
}

// rgb[i] = {r, g, b} for each LED, 0-255 (scaled by LED_BRIGHTNESS)
void ledsShow(const uint8_t rgb[][3]) {
  if (!ledRmtOk) return;
  int n = 0;
  for (int i = 0; i < LED_COUNT; i++) {
    uint8_t grb[3] = {
      (uint8_t)((uint16_t)rgb[i][1] * LED_BRIGHTNESS / 255),
      (uint8_t)((uint16_t)rgb[i][0] * LED_BRIGHTNESS / 255),
      (uint8_t)((uint16_t)rgb[i][2] * LED_BRIGHTNESS / 255)};
    for (int c = 0; c < 3; c++) {
      for (int b = 7; b >= 0; b--) {
        bool one = grb[c] & (1 << b);
        ledBits[n].level0 = 1;
        ledBits[n].duration0 = one ? 8 : 4;   // 0.8 us / 0.4 us high
        ledBits[n].level1 = 0;
        ledBits[n].duration1 = one ? 4 : 8;   // 0.4 us / 0.8 us low
        n++;
      }
    }
  }
  rmtWrite(LED_PIN, ledBits, n, RMT_WAIT_FOR_EVER);
}

void ledsAll(uint8_t r, uint8_t y, uint8_t g) {
  uint8_t px[LED_COUNT][3] = {};
  px[0][0] = px[1][0] = r;                                     // LED1-2 red
  px[2][0] = px[3][0] = y; px[2][1] = px[3][1] = y * 150 / 255; // LED3-4 yellow
  px[4][1] = px[5][1] = g;                                     // LED5-6 green
  ledsShow(px);
}

void ledsSelfTest() {
  ledsAll(255, 0, 0);   delay(300);
  ledsAll(0, 255, 0);   delay(300);
  ledsAll(0, 0, 255);   delay(300);
  ledsAll(0, 0, 0);
  ledLastSig = 0xFFFFFFFF;
}

// ===================== LED LOGIC =====================
void ledFlash(LedMode m, uint32_t ms) { ledTemp = m; ledTempUntil = millis() + ms; }

// Base colour:  ready = GREEN,  waiting for input / booting = YELLOW
// Temporary:    error = RED (blinks),  saved OK = GREEN (blinks), then back to base
LedMode ledBase() {
  if (booting) return LED_BOOT;
  if (state == ST_QTY || state == ST_DIR) return LED_WAIT;
  return LED_READY;
}

uint8_t tri(uint32_t now, uint32_t period, uint8_t lo, uint8_t hi) {
  uint32_t p = now % period, half = period / 2;
  uint32_t v = (p < half) ? p * 255 / half : (period - p) * 255 / half;
  return lo + (uint32_t)(hi - lo) * v / 255;
}

void ledUpdate() {
  static uint32_t last = 0;
  uint32_t now = millis();
  if (now - last < 20) return;
  last = now;

  LedMode m = (now < ledTempUntil) ? ledTemp : ledBase();
  uint8_t r = 0, y = 0, g = 0;
  switch (m) {
    case LED_BOOT:   y = tri(now, 1000, 10, 255); break;
    case LED_WAIT:   y = 255; break;
    case LED_READY:  g = 255; break;
    case LED_DONE:   g = ((now / 150) % 2) ? 255 : 30; break;
    case LED_ERROR:  r = ((now / 125) % 2) ? 255 : 40; break;
    default: break;
  }
  uint32_t sig = ((uint32_t)r << 16) | ((uint32_t)y << 8) | g;
  if (sig == ledLastSig) return;
  ledLastSig = sig;

  ledsAll(r, y, g);
}

// ===================== KEYPAD =====================
void keypadInit() {
  for (int r = 0; r < 4; r++) pinMode(ROW_PINS[r], INPUT_PULLUP);
  for (int c = 0; c < 5; c++) pinMode(COL_PINS[c], INPUT);   // high-Z when not scanned
}

// returns one key, 0 = none, '?' = several keys at once
char scanRaw() {
  char found = 0;
  int count = 0;
  // keypad keys: columns pin5..pin8
  for (int c = 0; c < 4; c++) {
    pinMode(COL_PINS[c], OUTPUT);
    digitalWrite(COL_PINS[c], LOW);
    delayMicroseconds(10);
    for (int r = 0; r < 4; r++) {
      if (digitalRead(ROW_PINS[r]) == LOW && KEYMAP[r][c]) { found = KEYMAP[r][c]; count++; }
    }
    pinMode(COL_PINS[c], INPUT);
    delayMicroseconds(5);
  }
  // IN / OUT buttons on pin9 (GPIO10). OUT = contact with GPIO26 (pin2).
  // IN = contact with ANY other keypad wire, so IN works even if it is not exactly on pin1.
  for (int c = 0; c < 4; c++) pinMode(COL_PINS[c], INPUT_PULLUP);
  pinMode(COL_PINS[4], OUTPUT);
  digitalWrite(COL_PINS[4], LOW);
  delayMicroseconds(20);
  bool outHit = (digitalRead(ROW_PINS[1]) == LOW);
  bool inHit = false;
  for (int r = 0; r < 4; r++) if (r != 1 && digitalRead(ROW_PINS[r]) == LOW) inHit = true;
  for (int c = 0; c < 4; c++) if (digitalRead(COL_PINS[c]) == LOW) inHit = true;
  pinMode(COL_PINS[4], INPUT);
  for (int c = 0; c < 4; c++) pinMode(COL_PINS[c], INPUT);
  delayMicroseconds(5);
  if (outHit) { found = KEY_OUT; count++; }
  else if (inHit && count == 0) { found = KEY_IN; count = 1; }   // ignore if a keypad key is also held

  if (count > 1) return '?';
  return found;
}

// debounced, returns a key once per press
char getKey() {
  static char stable = 0, lastRaw = 0;
  static uint32_t changedAt = 0, lastScan = 0;
  if (millis() - lastScan < 5) return 0;
  lastScan = millis();
  char raw = scanRaw();
  if (raw != lastRaw) { lastRaw = raw; changedAt = millis(); return 0; }
  if (raw != stable && millis() - changedAt >= 30) {
    stable = raw;
    if (raw && raw != '?') return raw;
  }
  return 0;
}

// Test every keypad wire against every other one and print the connected pairs
String kpShort = "";   // e.g. "10-15 8-2" for the OLED test screen

void keypadDebugScan() {
  static uint32_t last = 0;
  static String lastOut = "-";
  String shortOut;
  if (millis() - last < 50) return;
  last = millis();
  String out;
  for (int i = 0; i < 9; i++) pinMode(ALL_KP_PINS[i], INPUT_PULLUP);
  for (int i = 0; i < 9; i++) {
    pinMode(ALL_KP_PINS[i], OUTPUT);
    digitalWrite(ALL_KP_PINS[i], LOW);
    delayMicroseconds(20);
    for (int j = i + 1; j < 9; j++)
      if (digitalRead(ALL_KP_PINS[j]) == LOW)
      { out += "GPIO" + String(ALL_KP_PINS[i]) + "<->GPIO" + String(ALL_KP_PINS[j]) + "  ";
        shortOut += String(ALL_KP_PINS[i]) + "-" + String(ALL_KP_PINS[j]) + " "; }
    pinMode(ALL_KP_PINS[i], INPUT_PULLUP);
    delayMicroseconds(20);
  }
  keypadInit();
  kpShort = shortOut;
  if (out != lastOut) {
    lastOut = out;
    Serial.println(out.length() ? "KEYPAD contact: " + out : "KEYPAD: released");
  }
}

bool inOutHeld() {   // IN and OUT share column 5, so both can be read together
  pinMode(COL_PINS[4], OUTPUT);
  digitalWrite(COL_PINS[4], LOW);
  delay(5);
  bool a = digitalRead(ROW_PINS[0]) == LOW;
  bool b = digitalRead(ROW_PINS[1]) == LOW;
  pinMode(COL_PINS[4], INPUT);
  return a && b;
}

// ===================== OLED =====================
void oText(int16_t x, int16_t y, uint8_t size, const String& s) {
  oled.setTextSize(size);
  oled.setCursor(x, y);
  oled.print(s);
}

void oCenter(int16_t y, uint8_t size, const String& s) {
  int w = s.length() * 6 * size;
  oText(w < OLED_W ? (OLED_W - w) / 2 : 0, y, size, s);
}

void oHeader() {
  oled.clearDisplay();
  oled.setTextColor(SSD1306_WHITE);
  oled.setTextSize(1);
  oled.setCursor(0, 0);
  if (WiFi.status() == WL_CONNECTED) oled.print(WiFi.localIP());
  else if (apActive) { oled.print("AP "); oled.print(WiFi.softAPIP()); }
  else oled.print("WiFi offline");
  oled.drawFastHLine(0, 9, OLED_W, SSD1306_WHITE);
}

void drawMessage(const String& title, const String& l1, const String& l2) {
  if (!oledOk) return;
  oHeader();
  oCenter(14, 2, fit(title, 10));
  oCenter(36, 1, fit(l1, 21));
  oCenter(48, 1, fit(l2, 21));
  oled.display();
}

int secsLeft() {
  int32_t left = (int32_t)ENTRY_TIMEOUT_MS - (int32_t)(millis() - lastActivity);
  return left > 0 ? left / 1000 + 1 : 0;
}

String footerOr(const String& normal) { return (hint.length() && millis() < hintUntil) ? hint : normal; }

void drawIdle() {
  if (!oledOk) return;
  oHeader();
  oCenter(14, 2, "READY");
  oCenter(36, 1, "Scan a drawer tag");
  oText(0, 56, 1, "A:Stock B:Net C:Test");
  oled.display();
}

void drawQty() {
  if (!oledOk) return;
  oHeader();
  oText(0, 12, 1, fit(items[curItem].name, 21));
  oText(0, 22, 1, "In stock: " + String(items[curItem].qty));
  bool blink = (millis() / 400) % 2;
  oText(0, 34, 2, "Qty:" + qtyBuf + (blink ? "_" : ""));
  oText(0, 56, 1, footerOr("#=OK  *=Del  " + String(secsLeft()) + "s"));
  oled.display();
}

void drawDir() {
  if (!oledOk) return;
  oHeader();
  oText(0, 12, 1, fit(items[curItem].name, 21));
  oText(0, 22, 2, "Qty:" + qtyBuf);
  oText(0, 42, 1, "IN=Add  OUT=Remove");
  oText(0, 56, 1, footerOr("*=Back  " + String(secsLeft()) + "s"));
  oled.display();
}

void drawInfo() {
  if (!oledOk) return;
  oHeader();
  if (infoPage == 0) {
    for (int i = 0; i < ITEM_COUNT && i < 4; i++) {
      String q = String(items[i].qty);
      if (items[i].qty < LOW_STOCK) q = "!" + q;
      oText(0, 13 + i * 11, 1, fit(items[i].name, 13));
      oText(OLED_W - q.length() * 6, 13 + i * 11, 1, q);
    }
  } else if (WiFi.status() == WL_CONNECTED) {
    oText(0, 13, 1, fit("WiFi: " + WiFi.SSID(), 21));
    oText(0, 24, 1, "IP: " + WiFi.localIP().toString());
    oText(0, 35, 1, String(MDNS_NAME) + ".local");
    oText(0, 46, 1, "Signal: " + String(WiFi.RSSI()) + " dBm");
  } else {
    oText(0, 13, 1, String("Hotspot: ") + AP_SSID);
    oText(0, 24, 1, String("Pass: ") + AP_PASS);
    oText(0, 35, 1, "Open 192.168.4.1");
    oText(0, 46, 1, fit("Saved: " + (cfg.ssid.length() ? cfg.ssid : String("none")), 21));
  }
  oText(0, 56, 1, "A/B=page  any=back");
  oled.display();
}

uint32_t testStart = 0;
const uint32_t TEST_MS = 30000;

void drawTest() {
  if (!oledOk) return;
  oHeader();
  oText(0, 12, 1, "KEYPAD TEST");
  oText(0, 22, 1, "Press a key/button:");
  String s = kpShort.length() ? kpShort : String("(nothing)");
  oText(0, 34, 1, fit(s, 21));
  if (s.length() > 21) oText(0, 44, 1, fit(s.substring(21), 21));
  int left = (int)((TEST_MS - (millis() - testStart)) / 1000) + 1;
  oText(0, 56, 1, "IN should be 10-15 " + String(left));
  oled.display();
}

void drawCurrent() {
  lastDraw = millis();
  switch (state) {
    case ST_IDLE: drawIdle(); break;
    case ST_QTY:  drawQty();  break;
    case ST_DIR:  drawDir();  break;
    case ST_INFO: drawInfo(); break;
    case ST_TEST: drawTest(); break;
  }
}

void refreshScreen() {
  uint32_t now = millis();
  if (holdUntil) {
    if (now < holdUntil) return;
    holdUntil = 0;
    lastDraw = 0;
  }
  uint32_t every = (state == ST_QTY || state == ST_DIR || state == ST_TEST) ? 200 : 1000;
  if (now - lastDraw >= every) drawCurrent();
}

void showHold(const String& t, const String& l1, const String& l2, LedMode led, uint32_t ms) {
  drawMessage(t, l1, l2);
  ledFlash(led, ms);
  holdUntil = millis() + ms;
}

// ===================== CONFIG (flash) =====================
void loadConfig() {
  prefs.begin("cfg", false);
  cfg.ssid = prefs.getString("ssid", "");
  cfg.pass = prefs.getString("pass", "");
  cfg.ip   = prefs.getString("ip", "");
  cfg.gw   = prefs.getString("gw", "");
  cfg.sn   = prefs.getString("sn", "255.255.255.0");
  cfg.dns  = prefs.getString("dns", "");
  prefs.end();
}

void saveConfig() {
  prefs.begin("cfg", false);
  prefs.putString("ssid", cfg.ssid);
  prefs.putString("pass", cfg.pass);
  prefs.putString("ip", cfg.ip);
  prefs.putString("gw", cfg.gw);
  prefs.putString("sn", cfg.sn);
  prefs.putString("dns", cfg.dns);
  prefs.end();
}

// ===================== INVENTORY (flash) =====================
String stockKey(int i) {           // "q" + UID without colons, e.g. qA3F27D14
  String k = "q";
  for (const char* p = items[i].uid; *p; p++) if (*p != ':') k += *p;
  return k;
}

void loadStock() {
  prefs.begin("inv", false);
  for (int i = 0; i < ITEM_COUNT; i++) items[i].qty = prefs.getInt(stockKey(i).c_str(), START_QTY);
  seqNo = prefs.getUInt("seq", 0);
  prefs.end();
}

void saveStock(int i) {
  prefs.begin("inv", false);
  prefs.putInt(stockKey(i).c_str(), items[i].qty);
  prefs.putUInt("seq", seqNo);
  prefs.end();
}

void ringPush(const String& line) {
  logRing[logHead] = line;
  logHead = (logHead + 1) % LOG_RAM;
  if (logCount < LOG_RAM) logCount++;
}

void ringLoadFile(const char* path) {
  File f = LittleFS.open(path, "r");
  if (!f) return;
  while (f.available()) {
    String l = f.readStringUntil('\n');
    l.trim();
    if (l.length()) ringPush(l);
  }
  f.close();
}

// line: seq,epoch,uid,name,action,qty,stock_after,source
void appendLog(int i, const char* action, int32_t q, const char* src) {
  String line = String(seqNo) + "," + String(nowEpoch()) + "," + items[i].uid + "," + items[i].name + "," +
                action + "," + String(q) + "," + String(items[i].qty) + "," + src;
  File f = LittleFS.open(LOG_FILE, "a");
  if (f) {
    f.println(line);
    size_t sz = f.size();
    f.close();
    if (sz > LOG_MAX_BYTES) {
      LittleFS.remove(LOG_OLD);
      LittleFS.rename(LOG_FILE, LOG_OLD);
    }
  } else {
    Serial.println("Cannot write log file");
  }
  ringPush(line);
  Serial.println("LOG " + line);
}

bool applyMove(int i, bool in, int32_t q, const char* src, String& err) {
  if (q <= 0) { err = "Quantity must be more than 0"; return false; }
  if (in && items[i].qty + q > MAX_STOCK) { err = "Over max stock"; return false; }
  if (!in && q > items[i].qty) { err = "Only " + String(items[i].qty) + " in stock"; return false; }
  items[i].qty += in ? q : -q;
  seqNo++;
  saveStock(i);
  appendLog(i, in ? "IN" : "OUT", q, src);
  rev++;
  return true;
}

bool setStock(int i, int32_t newQty, const char* src) {
  if (newQty < 0 || newQty > MAX_STOCK) return false;
  int32_t delta = newQty - items[i].qty;
  items[i].qty = newQty;
  seqNo++;
  saveStock(i);
  appendLog(i, "SET", delta, src);
  rev++;
  return true;
}

void resetAll(const char* src) {
  for (int i = 0; i < ITEM_COUNT; i++) setStock(i, START_QTY, src);
}

void clearLog() {
  LittleFS.remove(LOG_FILE);
  LittleFS.remove(LOG_OLD);
  for (int i = 0; i < LOG_RAM; i++) logRing[i] = "";
  logHead = logCount = 0;
  rev++;
}

// ===================== KEYPAD FLOW =====================
void setHint(const String& s) {
  hint = s;
  hintUntil = millis() + 2000;
  ledFlash(LED_ERROR, 400);
  lastDraw = 0;
}

void startFlow(int idx) {
  curItem = idx;
  qtyBuf = "";
  hint = "";
  state = ST_QTY;
  lastActivity = millis();
  holdUntil = 0;
  Serial.printf("Drawer %s (stock %ld)\n", items[idx].name, (long)items[idx].qty);
  drawCurrent();
}

void cancelFlow(const char* why) {
  Serial.printf("Cancelled: %s\n", why);
  state = ST_IDLE;
  curItem = -1;
  qtyBuf = "";
  showHold("CANCELLED", why, "", LED_ERROR, 1500);
}

void commit(bool in) {
  int32_t q = qtyBuf.toInt();
  String err;
  if (applyMove(curItem, in, q, "keypad", err)) {
    int i = curItem;
    state = ST_IDLE;
    curItem = -1;
    qtyBuf = "";
    showHold(String(in ? "IN +" : "OUT -") + String(q), items[i].name,
             "Stock: " + String(items[i].qty), LED_DONE, RESULT_HOLD_MS);
  } else {
    // stay in the flow so the quantity can be corrected
    state = ST_QTY;
    lastActivity = millis();
    showHold(in ? "ERROR" : "NOT ENOUGH", err, items[curItem].name, LED_ERROR, 2000);
  }
}

void handleKey(char k) {
  Serial.printf("KEY %c\n", k);
  lastActivity = millis();
  holdUntil = 0;

  switch (state) {
    case ST_IDLE:
    case ST_INFO:
      if (k == 'C' && state == ST_IDLE) {
        state = ST_TEST;
        testStart = millis();
        Serial.println("Keypad test on OLED for 30 s");
        drawCurrent();
      } else if (k == 'A' || k == 'B') {
        state = ST_INFO;
        infoPage = (k == 'A') ? 0 : 1;
        drawCurrent();
      } else if (state == ST_INFO) {
        state = ST_IDLE;
        drawCurrent();
      } else if (k == KEY_IN || k == KEY_OUT || isdigit(k) || k == '#') {
        showHold("NO DRAWER", "Scan a drawer tag", "first", LED_ERROR, 1500);
      }
      break;

    case ST_QTY:
      if (isdigit(k)) {
        if (qtyBuf == "0") qtyBuf = "";
        if (qtyBuf.length() < MAX_QTY_DIGITS) qtyBuf += k;
        else setHint("Max " + String(MAX_QTY_DIGITS) + " digits");
      } else if (k == '*') {
        if (qtyBuf.length()) qtyBuf.remove(qtyBuf.length() - 1);
        else { cancelFlow("Back pressed"); return; }
      } else if (k == '#') {
        if (qtyBuf.toInt() <= 0) setHint("Enter qty first");
        else { state = ST_DIR; hint = ""; }
      } else if (k == KEY_IN || k == KEY_OUT) {
        setHint("Press # first");
      } else if (k == 'D') {
        cancelFlow("Cancelled"); return;
      }
      drawCurrent();
      break;

    case ST_DIR:
      if (k == KEY_IN || k == KEY_OUT) { commit(k == KEY_IN); return; }
      if (k == '*') { state = ST_QTY; hint = ""; }
      else if (k == 'D') { cancelFlow("Cancelled"); return; }
      else setHint("Press IN or OUT");
      drawCurrent();
      break;

    default: break;
  }
}

void handleTimeouts() {
  if ((state == ST_QTY || state == ST_DIR) && millis() - lastActivity > ENTRY_TIMEOUT_MS) cancelFlow("Timed out");
  if (state == ST_INFO && millis() - lastActivity > INFO_TIMEOUT_MS) { state = ST_IDLE; lastDraw = 0; }
  if (state == ST_TEST && millis() - testStart > TEST_MS) { state = ST_IDLE; lastDraw = 0; }
}

// ===================== RFID =====================
String uidToString() {
  String uid = "";
  for (byte i = 0; i < rfid.uid.size; i++) {
    if (rfid.uid.uidByte[i] < 0x10) uid += "0";
    uid += String(rfid.uid.uidByte[i], HEX);
    if (i + 1 < rfid.uid.size) uid += ":";
  }
  uid.toUpperCase();
  return uid;
}

int findItem(const String& uid) {
  for (int i = 0; i < ITEM_COUNT; i++) if (uid.equalsIgnoreCase(items[i].uid)) return i;
  return -1;
}

void handleTag() {
  static uint32_t lastPoll = 0;
  if (!rfidOk || millis() - lastPoll < 60) return;
  lastPoll = millis();
  if (!rfid.PICC_IsNewCardPresent() || !rfid.PICC_ReadCardSerial()) return;
  String uid = uidToString();
  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();
  Serial.println("CARD UID: " + uid);

  int idx = findItem(uid);
  bool inFlow = (state == ST_QTY || state == ST_DIR);
  if (idx < 0) {
    if (inFlow) { setHint("Unknown tag"); return; }
    state = ST_IDLE;
    showHold("UNKNOWN", uid, "Not a drawer tag", LED_ERROR, RESULT_HOLD_MS);
    return;
  }
  if (inFlow && idx == curItem) { lastActivity = millis(); return; }
  startFlow(idx);
}

// ===================== WIFI =====================
void applyStaticIP() {
  if (!cfg.ip.length()) { Serial.println("Using DHCP"); return; }
  IPAddress ip, gw, sn, d;
  if (ip.fromString(cfg.ip) && gw.fromString(cfg.gw) && sn.fromString(cfg.sn)) {
    if (!d.fromString(cfg.dns)) d = gw;
    if (WiFi.config(ip, gw, sn, d)) Serial.printf("Using FIXED IP %s\n", cfg.ip.c_str());
    else Serial.println("WiFi.config FAILED -> DHCP");
  } else {
    Serial.println("Fixed-IP fields invalid -> DHCP");
  }
}

bool connectWiFi() {
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  applyStaticIP();
  Serial.printf("Connecting to '%s' ", cfg.ssid.c_str());
  WiFi.begin(cfg.ssid.c_str(), cfg.pass.c_str());

  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < WIFI_TIMEOUT_MS) {
    delay(100);
    Serial.print('.');
    ledUpdate();
    int left = (WIFI_TIMEOUT_MS - (millis() - start)) / 1000 + 1;
    drawMessage("WiFi...", fit(cfg.ssid, 21), "Timeout " + String(left) + "s");
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) return true;
  Serial.printf("WiFi FAILED (status %d)\n", WiFi.status());
  return false;
}

void scanNetworks() {
  int n = WiFi.scanNetworks();
  netOptions = "";
  for (int i = 0; i < n; i++) netOptions += "<option value='" + htmlEsc(WiFi.SSID(i)) + "'>";
  WiFi.scanDelete();
}

void onWiFiUp() {
  Serial.printf("WiFi UP  IP=%s  GW=%s  RSSI=%d\n", WiFi.localIP().toString().c_str(),
                WiFi.gatewayIP().toString().c_str(), WiFi.RSSI());
  configTzTime(TZ_INFO, "pool.ntp.org", "time.google.com");
  if (!mdnsOk) {
    mdnsOk = MDNS.begin(MDNS_NAME);
    if (mdnsOk) MDNS.addService("http", "tcp", 80);
    Serial.println(mdnsOk ? "mDNS: http://inventory.local" : "mDNS failed");
  }
}

void startAP(bool forced) {
  Serial.println("=== Starting setup hotspot ===");
  drawMessage("HOTSPOT", "Starting...", "");
  apForced = forced;
  if (mdnsOk) { MDNS.end(); mdnsOk = false; }
  WiFi.disconnect(true);
  WiFi.mode(WIFI_AP_STA);
  delay(100);
  scanNetworks();
  WiFi.softAP(AP_SSID, AP_PASS);
  delay(300);
  dnsServer.start(53, "*", WiFi.softAPIP());
  apActive = true;
  staTrying = false;
  wasConnected = false;
  apIdleSince = millis();
  lastDraw = 0;
  Serial.printf("Hotspot '%s' pass '%s' -> http://%s\n", AP_SSID, AP_PASS, WiFi.softAPIP().toString().c_str());
}

void stopAP() {
  dnsServer.stop();
  WiFi.softAPdisconnect(true);
  WiFi.mode(WIFI_STA);
  apActive = false;
  apForced = false;
}

void maintainWiFi() {
  uint32_t now = millis();
  bool up = (WiFi.status() == WL_CONNECTED);

  if (apActive) {
    dnsServer.processNextRequest();
    if (staTrying) {
      if (up) {
        Serial.println("Saved WiFi is back - closing hotspot");
        stopAP();
        wasConnected = true;
        onWiFiUp();
        lastDraw = 0;
      } else if (now - staTryStart > WIFI_TIMEOUT_MS) {
        Serial.println("Saved WiFi still not available");
        WiFi.disconnect();
        staTrying = false;
        apIdleSince = now;
      }
      return;
    }
    if (WiFi.softAPgetStationNum() > 0) apIdleSince = now;
    else if (!apForced && cfg.ssid.length() && now - apIdleSince > AP_RETRY_IDLE_MS) {
      Serial.println("Hotspot idle - retrying saved WiFi");
      staTrying = true;
      staTryStart = now;
      applyStaticIP();
      WiFi.begin(cfg.ssid.c_str(), cfg.pass.c_str());
    }
    return;
  }

  if (up && !wasConnected) { onWiFiUp(); staLostSince = 0; lastDraw = 0; }
  if (!up && wasConnected) { Serial.println("WiFi LOST"); staLostSince = now; lastDraw = 0; }
  wasConnected = up;
  if (!up) {
    if (now - lastReconnect > RECONNECT_EVERY_MS) {
      lastReconnect = now;
      Serial.println("Reconnecting WiFi...");
      WiFi.reconnect();
    }
    if (staLostSince && now - staLostSince > STA_LOST_AP_MS && state == ST_IDLE) {
      Serial.println("WiFi down too long - starting hotspot");
      startAP(false);
    }
  }
}

// ===================== WEB: DASHBOARD PAGE =====================
// Dashboard page (plain C strings so Arduino IDE 1.8 can preprocess it)
const char INDEX_HTML[] PROGMEM =
  "<!doctype html><html lang=en><head><meta charset=utf-8>\n"
  "<meta name=viewport content=\"width=device-width,initial-scale=1\"><title>Drawer Inventory</title>\n"
  "<style>\n"
  ":root{--bg:#f3f4f6;--card:#fff;--ink:#111827;--mute:#6b7280;--line:#e5e7eb;--ok:#15803d;--okbg:#dcfce7;--warn:#b45309;--warnbg:#fef3c7;--bad:#b91c1c;--badbg:#fee2e2;--acc:#2563eb}\n"
  "@media(prefers-color-scheme:dark){:root{--bg:#0e1014;--card:#171a21;--ink:#e8eaf0;--mute:#9aa1ad;--line:#2a2f3a;--okbg:#0f2e1b;--warnbg:#3a2a0b;--badbg:#3b1212;--ok:#22c55e;--warn:#f59e0b;--bad:#ef4444;--acc:#60a5fa}}\n"
  "*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,-apple-system,\"Segoe UI\",Roboto,sans-serif;background:var(--bg);color:var(--ink)}\n"
  "header{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:14px 20px;background:var(--card);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}\n"
  "h1{font-size:18px;margin:0}h2{font-size:15px;margin:0}\n"
  ".st{color:var(--mute);font-size:13px;display:flex;align-items:center;gap:6px}\n"
  ".dot{width:9px;height:9px;border-radius:50%;background:var(--ok)}.dot.off{background:var(--bad)}\n"
  "main{max-width:1000px;margin:0 auto;padding:18px;display:grid;gap:14px}\n"
  ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px}\n"
  ".card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px}\n"
  ".item .top{display:flex;justify-content:space-between;align-items:center;gap:8px}\n"
  ".item .name{font-weight:650}.uid{color:var(--mute);font:12px ui-monospace,Menlo,monospace}\n"
  ".qty{font-size:42px;font-weight:750;letter-spacing:-1px;margin:6px 0 8px;font-variant-numeric:tabular-nums}\n"
  ".bar{height:6px;border-radius:3px;background:var(--line);overflow:hidden}.bar i{display:block;height:100%;background:var(--ok);transition:width .4s}\n"
  ".low .bar i{background:var(--warn)}.empty .bar i{background:var(--bad)}\n"
  ".badge{font-size:12px;font-weight:650;padding:2px 9px;border-radius:99px;background:var(--okbg);color:var(--ok)}\n"
  ".low .badge{background:var(--warnbg);color:var(--warn)}.empty .badge{background:var(--badbg);color:var(--bad)}\n"
  ".flash{animation:fl 1.4s}@keyframes fl{0%{box-shadow:0 0 0 3px var(--acc)}100%{box-shadow:0 0 0 0 transparent}}\n"
  ".kp{display:flex;align-items:center;gap:10px;color:var(--mute)}\n"
  ".head{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;gap:10px}\n"
  "a{color:var(--acc);text-decoration:none;font-weight:600}\n"
  "table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line);white-space:nowrap}\n"
  "th{color:var(--mute);font-size:12px;text-transform:uppercase;letter-spacing:.03em;font-weight:600}\n"
  "td.n{text-align:right;font-variant-numeric:tabular-nums}\n"
  ".IN{color:var(--ok);font-weight:650}.OUT{color:var(--bad);font-weight:650}.SET{color:var(--acc);font-weight:650}\n"
  ".row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}\n"
  "select,input,button{font:inherit;padding:9px 12px;border-radius:9px;border:1px solid var(--line);background:var(--card);color:var(--ink)}\n"
  "button{cursor:pointer;font-weight:600}button.g{background:var(--ok);border-color:var(--ok);color:#fff}\n"
  "button.r{background:var(--bad);border-color:var(--bad);color:#fff}button.b{background:var(--acc);border-color:var(--acc);color:#fff}\n"
  "summary{cursor:pointer;font-weight:650}details[open] summary{margin-bottom:12px}\n"
  ".muted{color:var(--mute);font-size:13px}.kv{display:grid;grid-template-columns:auto 1fr;gap:4px 14px;font-size:14px}\n"
  "#toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);padding:10px 16px;border-radius:10px;background:#111827;color:#fff;opacity:0;transition:.25s;pointer-events:none;z-index:9}\n"
  "#toast.show{opacity:1}\n"
  "</style></head><body>\n"
  "<header><h1>Drawer Inventory</h1><div class=st><span id=dot class=dot></span><span id=net>connecting...</span></div></header>\n"
  "<main>\n"
  "<div class=grid id=items></div>\n"
  "<div class=\"card kp\"><span>&#9000;</span><span id=kp>Keypad: ...</span></div>\n"
  "<section class=card><div class=head><h2>Recent activity</h2><a href=/log.csv>Download CSV</a></div>\n"
  "<div style=overflow-x:auto><table><thead><tr><th>Time<th>Item<th>Action<th class=n>Qty<th class=n>Stock after<th>From</thead>\n"
  "<tbody id=log><tr><td colspan=6 class=muted>Loading...</td></tr></tbody></table></div></section>\n"
  "<details class=card><summary>Adjust stock from here</summary>\n"
  "<div class=row><select id=ai></select><input id=aq type=number min=1 placeholder=Qty style=width:110px>\n"
  "<button class=g onclick=\"mv('IN')\">+ Add (IN)</button><button class=r onclick=\"mv('OUT')\">&minus; Remove (OUT)</button></div>\n"
  "<div class=row style=margin-top:10px><input id=sq type=number min=0 placeholder=\"Exact count\" style=width:150px>\n"
  "<button class=b onclick=setq()>Set exact count</button><span class=muted>for stock-take corrections</span></div>\n"
  "<div class=row style=margin-top:16px><button onclick=resetAll() id=rb>Reset all</button><button onclick=clearLog()>Clear history</button></div>\n"
  "</details>\n"
  "<details class=card><summary>Device</summary><div class=kv id=dev></div>\n"
  "<p class=row style=margin-top:12px><a href=/setup>WiFi settings</a></p></details>\n"
  "</main><div id=toast></div>\n"
  "<script>\n"
  "const $=i=>document.getElementById(i);let rev=-1,timeSent=false,prev={},start=1000;\n"
  "const esc=s=>String(s).replace(/[&<>\"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c]));\n"
  "function fmtT(e){if(!e)return'<span class=muted>time not set</span>';return new Date(e*1000).toLocaleString([],{day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit',second:'2-digit'})}\n"
  "function upt(s){const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);return(d?d+'d ':'')+h+'h '+m+'m'}\n"
  "function toast(t,bad){const e=$('toast');e.textContent=t;e.style.background=bad?'#b91c1c':'#111827';e.classList.add('show');clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove('show'),2600)}\n"
  "async function post(u,d){try{const r=await fetch(u,{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams(d)});const j=await r.json();if(!j.ok)toast(j.err||'Failed',true);else if(j.msg)toast(j.msg);poll();return j}catch(e){toast('Device not reachable',true)}}\n"
  "async function poll(){try{const r=await fetch('/api/state',{cache:'no-store'});render(await r.json());$('dot').className='dot'}catch(e){$('dot').className='dot off';$('net').textContent='device not reachable'}}\n"
  "function render(s){\n"
  " start=s.start;$('rb').textContent='Reset all to '+s.start;\n"
  " if(!s.epoch&&!timeSent){timeSent=true;post('/api/settime',{t:Math.floor(Date.now()/1000)})}\n"
  " const n=s.net;$('net').textContent=n.mode=='STA'?(n.ssid+' \\u00b7 '+n.ip+' \\u00b7 '+n.rssi+' dBm'):('Hotspot '+n.ssid+' \\u00b7 '+n.ip);\n"
  " $('kp').textContent=s.kp;\n"
  " $('dev').innerHTML=`<span class=muted>Address</span><span>http://${esc(n.ip)}/ ${n.mode=='STA'?'&nbsp;or&nbsp; http://'+esc(n.host)+'.local/':''}</span>\n"
  " <span class=muted>Uptime</span><span>${upt(s.up)}</span><span class=muted>Clock</span><span>${s.epoch?fmtT(s.epoch):'not set'}</span>\n"
  " <span class=muted>Free memory</span><span>${Math.round(s.heap/1024)} KB</span><span class=muted>Low-stock alert</span><span>below ${s.low}</span>`;\n"
  " if(s.rev===rev)return;rev=s.rev;\n"
  " $('items').innerHTML=s.items.map((it,i)=>{const c=it.q==0?'empty':it.q<s.low?'low':'';const b=it.q==0?'Out of stock':it.q<s.low?'Low':'In stock';\n"
  "  const w=Math.min(100,it.q/Math.max(s.start,it.q||1)*100);\n"
  "  return `<div class=\"card item ${c}\" id=it${i}><div class=top><span class=name>${esc(it.n)}</span><span class=badge>${b}</span></div>\n"
  "  <div class=qty>${it.q.toLocaleString()}</div><div class=bar><i style=\"width:${w}%\"></i></div><div class=uid style=margin-top:8px>${esc(it.u)}</div></div>`}).join('');\n"
  " s.items.forEach((it,i)=>{if(prev[i]!==undefined&&prev[i]!==it.q)$('it'+i).classList.add('flash');prev[i]=it.q});\n"
  " const sel=$('ai');if(sel.options.length!=s.items.length)sel.innerHTML=s.items.map((it,i)=>`<option value=${i}>${esc(it.n)}</option>`).join('');\n"
  " $('log').innerHTML=s.log.length?s.log.map(e=>{const[sq,ep,u,nm,a,q,af,src]=e;\n"
  "  const qs=a=='IN'?'+'+q:a=='OUT'?'\\u2212'+q:(q>=0?'+'+q:'\\u2212'+(-q));\n"
  "  return `<tr><td>${fmtT(ep)}<td>${esc(nm)}<td class=${a}>${a}<td class=n>${qs}<td class=n>${af.toLocaleString()}<td class=muted>${esc(src)}</tr>`}).join('')\n"
  "  :'<tr><td colspan=6 class=muted>No activity yet</td></tr>';\n"
  "}\n"
  "function mv(d){const q=+$('aq').value;if(!(q>0))return toast('Enter a quantity',true);post('/api/move',{item:$('ai').value,dir:d,qty:q}).then(j=>{if(j&&j.ok)$('aq').value=''})}\n"
  "function setq(){const v=$('sq').value;if(v===''||+v<0)return toast('Enter the exact count',true);const nm=$('ai').selectedOptions[0].text;\n"
  " if(confirm('Set '+nm+' to '+v+'?'))post('/api/set',{item:$('ai').value,qty:v}).then(j=>{if(j&&j.ok)$('sq').value=''})}\n"
  "function resetAll(){if(confirm('Reset ALL drawers to '+start+'? Current counts will be replaced.'))post('/api/reset',{})}\n"
  "function clearLog(){if(confirm('Delete all history? Stock counts are kept.'))post('/api/clearlog',{})}\n"
  "poll();setInterval(poll,2000);\n"
  "</script></body></html>";

// ===================== WEB: HANDLERS =====================
void sendJson(const String& s) {
  web.sendHeader("Cache-Control", "no-store");
  web.send(200, "application/json", s);
}
String okJson(const String& m) { return "{\"ok\":true,\"msg\":\"" + jsonEsc(m) + "\"}"; }
String errJson(const String& e) { return "{\"ok\":false,\"err\":\"" + jsonEsc(e) + "\"}"; }

int argItem() {
  if (!web.hasArg("item")) return -1;
  long i = web.arg("item").toInt();
  return (i >= 0 && i < ITEM_COUNT) ? (int)i : -1;
}

String kpStatus() {
  if (state == ST_QTY)
    return String("Keypad: entering quantity for ") + items[curItem].name +
           (qtyBuf.length() ? String(" (") + qtyBuf + ")" : String(""));
  if (state == ST_DIR)
    return String("Keypad: ") + items[curItem].name + " x" + qtyBuf + " - waiting for IN / OUT";
  return "Keypad: ready - scan a drawer tag";
}

String logLineToJson(const String& line) {
  String f[8];
  int from = 0;
  for (int k = 0; k < 8; k++) {
    if (k < 7) {
      int c = line.indexOf(',', from);
      if (c < 0) return "";
      f[k] = line.substring(from, c);
      from = c + 1;
    } else {
      f[k] = line.substring(from);
    }
  }
  return "[" + String(f[0].toInt()) + "," + String((uint32_t)strtoul(f[1].c_str(), nullptr, 10)) +
         ",\"" + jsonEsc(f[2]) + "\",\"" + jsonEsc(f[3]) + "\",\"" + jsonEsc(f[4]) + "\"," +
         String(f[5].toInt()) + "," + String(f[6].toInt()) + ",\"" + jsonEsc(f[7]) + "\"]";
}

void handleState() {
  String j;
  j.reserve(6000);
  j += "{\"rev\":";   j += rev;
  j += ",\"start\":"; j += START_QTY;
  j += ",\"low\":";   j += LOW_STOCK;
  j += ",\"epoch\":"; j += nowEpoch();
  j += ",\"up\":";    j += (uint32_t)(millis() / 1000);
  j += ",\"heap\":";  j += (uint32_t)ESP.getFreeHeap();
  j += ",\"kp\":\"";  j += jsonEsc(kpStatus()); j += "\"";
  j += ",\"net\":{\"mode\":\""; j += apActive ? "AP" : "STA";
  j += "\",\"ssid\":\""; j += jsonEsc(apActive ? String(AP_SSID) : WiFi.SSID());
  j += "\",\"ip\":\"";   j += apActive ? WiFi.softAPIP().toString() : WiFi.localIP().toString();
  j += "\",\"rssi\":";   j += apActive ? 0 : WiFi.RSSI();
  j += ",\"host\":\"";   j += MDNS_NAME; j += "\"}";
  j += ",\"items\":[";
  for (int i = 0; i < ITEM_COUNT; i++) {
    if (i) j += ',';
    j += "{\"n\":\""; j += jsonEsc(items[i].name);
    j += "\",\"u\":\""; j += items[i].uid;
    j += "\",\"q\":"; j += items[i].qty; j += "}";
  }
  j += "],\"log\":[";
  bool first = true;
  for (int k = 0; k < logCount; k++) {
    int idx = (logHead - 1 - k + LOG_RAM) % LOG_RAM;
    String e = logLineToJson(logRing[idx]);
    if (!e.length()) continue;
    if (!first) j += ',';
    first = false;
    j += e;
  }
  j += "]}";
  sendJson(j);
}

void showWebEvent(const String& title, int i) {
  ledFlash(LED_DONE, RESULT_HOLD_MS);
  if (state == ST_IDLE || state == ST_INFO) {
    state = ST_IDLE;
    showHold(title, String("(web) ") + items[i].name, "Stock: " + String(items[i].qty), LED_DONE, RESULT_HOLD_MS);
  }
}

void handleMove() {
  int i = argItem();
  String dir = web.arg("dir");
  long q = web.arg("qty").toInt();
  if (i < 0) return sendJson(errJson("Unknown item"));
  if (dir != "IN" && dir != "OUT") return sendJson(errJson("Bad direction"));
  if (q <= 0 || q > MAX_STOCK) return sendJson(errJson("Enter a valid quantity"));
  bool in = (dir == "IN");
  String err;
  if (!applyMove(i, in, q, "web", err)) { ledFlash(LED_ERROR, 1500); return sendJson(errJson(err)); }
  showWebEvent(String(in ? "IN +" : "OUT -") + String(q), i);
  sendJson(okJson(String(in ? "Added " : "Removed ") + String(q) + (in ? " to " : " from ") +
                  items[i].name + " - now " + String(items[i].qty)));
}

void handleSet() {
  int i = argItem();
  long q = web.arg("qty").toInt();
  if (i < 0) return sendJson(errJson("Unknown item"));
  if (!web.hasArg("qty") || q < 0 || q > MAX_STOCK) return sendJson(errJson("Enter a valid count"));
  setStock(i, q, "web");
  showWebEvent("SET", i);
  sendJson(okJson(String(items[i].name) + " set to " + String(items[i].qty)));
}

void handleReset() {
  resetAll("web");
  ledFlash(LED_DONE, RESULT_HOLD_MS);
  sendJson(okJson("All drawers reset to " + String(START_QTY)));
}

void handleClearLog() {
  clearLog();
  sendJson(okJson("History cleared"));
}

void handleSetTime() {
  uint32_t t = strtoul(web.arg("t").c_str(), nullptr, 10);
  if (nowEpoch() == 0 && t > 1700000000UL) {
    struct timeval tv = { (time_t)t, 0 };
    settimeofday(&tv, nullptr);
    Serial.printf("Clock set from browser: %s\n", fmtLocal(t).c_str());
  }
  sendJson("{\"ok\":true}");
}

void streamCsv(const char* path) {
  File f = LittleFS.open(path, "r");
  if (!f) return;
  while (f.available()) {
    String l = f.readStringUntil('\n');
    l.trim();
    if (!l.length()) continue;
    int c1 = l.indexOf(','), c2 = l.indexOf(',', c1 + 1);
    if (c1 < 0 || c2 < 0) continue;
    uint32_t e = strtoul(l.substring(c1 + 1, c2).c_str(), nullptr, 10);
    // seq,local_time,uid,item,action,qty,stock_after,source
    web.sendContent(l.substring(0, c1) + "," + fmtLocal(e) + l.substring(c2) + "\n");
  }
  f.close();
}

void handleCsv() {
  web.sendHeader("Content-Disposition", "attachment; filename=inventory_log.csv");
  web.setContentLength(CONTENT_LENGTH_UNKNOWN);
  web.send(200, "text/csv", "");
  web.sendContent("seq,time,uid,item,action,qty,stock_after,source\n");
  streamCsv(LOG_OLD);
  streamCsv(LOG_FILE);
  web.sendContent("");
}

// ---- WiFi setup page ----
String field(const char* name, const char* label, const String& val, const char* type) {
  return String("<label>") + label + "</label><input name='" + name + "' type='" + type +
         "' value='" + htmlEsc(val) + "'>";
}

void handleSetup() {
  if (web.hasArg("scan")) scanNetworks();
  String h = F("<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
               "<title>WiFi setup</title><style>"
               "body{font-family:system-ui,sans-serif;max-width:440px;margin:20px auto;padding:0 14px;background:#f3f4f6;color:#111827}"
               "form{background:#fff;border:1px solid #e5e7eb;border-radius:14px;padding:16px}"
               "input,button{width:100%;padding:10px;margin:4px 0 12px;box-sizing:border-box;font-size:16px;border:1px solid #d1d5db;border-radius:9px}"
               "button{background:#2563eb;color:#fff;border:0;font-weight:600}label{font-weight:600;font-size:14px}"
               "small{color:#6b7280}h3{margin:18px 0 6px}a{color:#2563eb;font-weight:600;text-decoration:none}</style></head><body>"
               "<p><a href='/'>&larr; Back to inventory</a></p><h2>WiFi settings</h2><form method=POST action=/save><h3>WiFi</h3>");
  h += "<label>WiFi name (SSID)</label><input name='ssid' list='nets' value='" + htmlEsc(cfg.ssid) +
       "' required><datalist id='nets'>" + netOptions + "</datalist>";
  h += "<small><a href='/setup?scan=1'>Scan for networks</a></small><br><br>";
  h += field("pass", "WiFi password (blank = keep current)", "", "password");
  h += "<h3>Fixed IP (optional)</h3><small>Leave blank to use DHCP. Pick an address outside your router's DHCP range.</small><br><br>";
  h += field("ip", "Device IP", cfg.ip, "text");
  h += field("gw", "Gateway (router)", cfg.gw, "text");
  h += field("sn", "Subnet mask", cfg.sn, "text");
  h += field("dns", "DNS (blank = gateway)", cfg.dns, "text");
  h += "<button type=submit>Save &amp; restart</button></form>"
       "<p><small>Stock counts and history are kept when WiFi settings change.</small></p></body></html>";
  web.send(200, "text/html", h);
}

void handleSave() {
  String ssid = web.arg("ssid"); ssid.trim();
  String pass = web.arg("pass");
  String ip   = web.arg("ip");   ip.trim();
  String gw   = web.arg("gw");   gw.trim();
  String sn   = web.arg("sn");   sn.trim();
  String dn   = web.arg("dns");  dn.trim();

  String err;
  IPAddress t;
  if (!ssid.length()) err = "WiFi name is required.";
  else if (ip.length() && !(t.fromString(ip) && t.fromString(gw) && t.fromString(sn)))
    err = "Fixed IP needs a valid IP, gateway and subnet mask.";
  else if (dn.length() && !t.fromString(dn)) err = "DNS is not a valid IP.";
  if (err.length()) {
    web.send(400, "text/html", "<p>" + htmlEsc(err) + "</p><p><a href='/setup'>Back</a></p>");
    return;
  }
  if (!pass.length() && ssid == cfg.ssid) pass = cfg.pass;

  cfg.ssid = ssid; cfg.pass = pass; cfg.ip = ip; cfg.gw = gw;
  cfg.sn = sn.length() ? sn : "255.255.255.0"; cfg.dns = dn;
  saveConfig();
  Serial.println("Config saved, restarting");
  web.send(200, "text/html", "<h3>Saved. Restarting...</h3><p>Reconnect your phone/PC to your normal WiFi, "
                             "then open http://inventory.local or the IP shown on the OLED (press B).</p>");
  delay(1500);
  ESP.restart();
}

void setupWeb() {
  web.on("/", HTTP_GET, []() { web.send(200, "text/html", INDEX_HTML); });
  web.on("/api/state", HTTP_GET, handleState);
  web.on("/api/move", HTTP_POST, handleMove);
  web.on("/api/set", HTTP_POST, handleSet);
  web.on("/api/reset", HTTP_POST, handleReset);
  web.on("/api/clearlog", HTTP_POST, handleClearLog);
  web.on("/api/settime", HTTP_POST, handleSetTime);
  web.on("/log.csv", HTTP_GET, handleCsv);
  web.on("/setup", HTTP_GET, handleSetup);
  web.on("/save", HTTP_POST, handleSave);
  web.onNotFound([]() {
    if (apActive) {   // captive portal: send phones to the dashboard
      web.sendHeader("Location", "http://" + WiFi.softAPIP().toString() + "/", true);
      web.send(302, "text/plain", "");
    } else {
      web.send(404, "text/plain", "Not found");
    }
  });
  web.begin();
}

// ===================== SERIAL =====================
void printInfo() {
  Serial.println("------ INFO ------");
  Serial.printf("Mode        : %s\n", apActive ? "HOTSPOT" : "WiFi client");
  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("SSID        : %s  RSSI %d dBm  ch %d\n", WiFi.SSID().c_str(), WiFi.RSSI(), WiFi.channel());
    Serial.printf("IP          : %s  (http://%s.local)\n", WiFi.localIP().toString().c_str(), MDNS_NAME);
    Serial.printf("Gateway     : %s\n", WiFi.gatewayIP().toString().c_str());
  }
  if (apActive) Serial.printf("Hotspot     : %s / %s  http://%s\n", AP_SSID, AP_PASS, WiFi.softAPIP().toString().c_str());
  Serial.printf("MAC         : %s\n", WiFi.macAddress().c_str());
  Serial.printf("IP config   : %s\n", cfg.ip.length() ? "FIXED IP (saved)" : "DHCP");
  Serial.printf("Clock       : %s\n", nowEpoch() ? fmtLocal(nowEpoch()).c_str() : "not set");
  Serial.printf("OLED        : %s   RFID: %s\n", oledOk ? "OK" : "FAIL", rfidOk ? "OK" : "FAIL");
  Serial.printf("Free heap   : %u\n", (unsigned)ESP.getFreeHeap());
  Serial.println("------------------");
}

void printStock() {
  Serial.println("------ STOCK ------");
  for (int i = 0; i < ITEM_COUNT; i++)
    Serial.printf("%-12s %-12s %ld\n", items[i].name, items[i].uid, (long)items[i].qty);
  Serial.println("-------------------");
}

void handleSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    switch (c) {
      case 'i': printInfo(); break;
      case 's': printStock(); break;
      case 'l':
        Serial.println("--- last log entries (oldest first) ---");
        for (int k = logCount - 1; k >= 0; k--) Serial.println(logRing[(logHead - 1 - k + LOG_RAM) % LOG_RAM]);
        Serial.println("--- end ---");
        break;
      case 'p': if (!apActive) startAP(true); break;
      case 'f':
        prefs.begin("cfg", false); prefs.clear(); prefs.end();
        Serial.println("WiFi settings erased (stock kept), restarting");
        delay(500);
        ESP.restart();
        break;
      case 'R':
        resetAll("serial");
        Serial.println("All stock reset");
        printStock();
        break;
      case 't':
        Serial.println("LED test: red, yellow, green");
        ledsSelfTest();
        break;
      case 'k':
        kpDebug = !kpDebug;
        Serial.println(kpDebug ? "Keypad test ON - press keys/buttons, 'k' again to stop" : "Keypad test OFF");
        break;
      case 'h': case '?':
        Serial.println("i=info s=stock l=log p=hotspot f=erase WiFi R=reset stock k=keypad test t=LED test");
        break;
      default: break;
    }
  }
}

// ===================== SETUP / LOOP =====================
void setup() {
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 3000) delay(10);
  Serial.println("\n--- ESP32-C5 RFID drawer inventory ---");
  Serial.println("Serial: i=info s=stock l=log p=hotspot f=erase WiFi R=reset stock");

  setenv("TZ", TZ_INFO, 1);
  tzset();

  keypadInit();
  ledsBegin();
  ledsSelfTest();   // red -> yellow -> green at power-on

  if (!LittleFS.begin(true)) Serial.println("LittleFS mount FAILED");
  loadConfig();
  loadStock();
  ringLoadFile(LOG_OLD);
  ringLoadFile(LOG_FILE);
  printStock();

  // I2C / OLED
  Wire.begin(OLED_SDA, OLED_SCL);
  bool found = false;
  for (byte a = 1; a < 127; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) {
      Serial.printf("I2C found: 0x%02X\n", a);
      if (a == 0x3C || a == 0x3D) oledAddr = a;
      found = true;
    }
  }
  if (!found) Serial.println("I2C FAIL: nothing found");
  oledOk = oled.begin(SSD1306_SWITCHCAPVCC, oledAddr);
  if (oledOk) oled.setRotation(OLED_ROTATION);
  Serial.println(oledOk ? "OLED OK" : "OLED FAIL");
  drawMessage("BOOTING", "Drawer inventory", "");
  ledUpdate();

  // SPI / RFID
  SPI.begin(RFID_SCK, RFID_MISO, RFID_MOSI, RFID_SS);
  rfid.PCD_Init();
  byte ver = rfid.PCD_ReadRegister(MFRC522::VersionReg);
  rfidOk = !(ver == 0x00 || ver == 0xFF);
  Serial.printf("RFID VersionReg: 0x%02X (%s)\n", ver, rfidOk ? "OK" : "FAIL - check wiring");
  if (!rfidOk) { drawMessage("RFID FAIL", "Check wiring", ""); ledFlash(LED_ERROR, 1500); delay(1500); }

  // Network
  bool forceAP = inOutHeld();
  if (forceAP) Serial.println("IN + OUT held -> hotspot");
  bool staOk = false;
  if (!forceAP && cfg.ssid.length()) staOk = connectWiFi();
  if (staOk) { wasConnected = true; onWiFiUp(); }
  else {
    if (!forceAP) Serial.println(cfg.ssid.length() ? "WiFi failed -> hotspot" : "No saved WiFi -> hotspot");
    startAP(forceAP);
  }
  setupWeb();
  printInfo();

  booting = false;
  if (staOk) showHold("ONLINE", WiFi.localIP().toString(), String(MDNS_NAME) + ".local", LED_DONE, 2500);
  else       showHold("HOTSPOT", String("WiFi ") + AP_SSID, String("Pass ") + AP_PASS, LED_ERROR, 2500);
}

void loop() {
  handleSerial();
  maintainWiFi();
  web.handleClient();
  handleTag();
  if (kpDebug || state == ST_TEST) keypadDebugScan();
  else {
    char k = getKey();
    if (k) handleKey(k);
  }
  handleTimeouts();
  refreshScreen();
  ledUpdate();
}
