/*
 * ==============================================================================
 * EdgeFleet ESP32-C3 SuperMini — Version 2.0.0 (Solid LED / Hold ON Demo)
 * ==============================================================================
 * 
 * Visual Demonstration:
 *   v1.0.0: Blue LED BLINKS every 500ms.
 *   v2.0.0: Blue LED is held SOLID ON continuously to prove OTA success!
 * 
 * How to compile & deploy wirelessly via Raspberry Pi:
 *   1. Open this sketch in Arduino IDE.
 *   2. Click Sketch -> Export Compiled Binary (Ctrl + Alt + S).
 *   3. It creates a .bin file in your sketch folder (e.g. build/.../xxx.bin).
 *   4. In EdgeFleet Dashboard:
 *        - Go to Firmware Releases -> Upload Firmware.
 *        - Upload the .bin file, set version "2.0.0", and approve it.
 *        - Go to Deployments -> New Deployment -> select "esp32-c3-mini" -> Deploy!
 *   5. Watch the ESP32: The LED stops blinking and turns SOLID ON over Wi-Fi!
 */

#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <Update.h>
#include <PubSubClient.h>
#include <ESPmDNS.h>

// ── 1. CONFIGURATION ─────────────────────────────────────────────────────────
const char* WIFI_SSID     = "host";
const char* WIFI_PASSWORD = "12345678";

// Raspberry Pi Wi-Fi IP address
const char* GATEWAY_HOST  = "10.235.58.199";
const int   MQTT_PORT     = 1883;

// Notice the version is bumped to 2.0.0
const char* DEVICE_ID     = "esp32-c3-mini";
const char* VERSION       = "2.0.0";
const char* BOARD_VARIANT = "ESP32-C3";

// Onboard Blue LED on ESP32-C3 SuperMini is GPIO 8
#define LED_PIN 8

// ── 2. GLOBAL STATE ──────────────────────────────────────────────────────────
WiFiClient   wifiClient;
PubSubClient mqttClient(wifiClient);

String topicTelemetry;
String topicStatus;
String topicCommands;
String topicUpdateStatus;

bool          otaInProgress     = false;
unsigned long lastTelemetryTime = 0;
const unsigned long TELEMETRY_INTERVAL_MS = 5000;

void connectWiFi();
void connectMQTT();
void sendTelemetry();
void performOTA(String downloadUrl, String deploymentId);

// ── 3. JSON UTILITIES ────────────────────────────────────────────────────────
String extractJsonString(const String& json, const String& key) {
  String token = "\"" + key + "\"";
  int keyIdx = json.indexOf(token);
  if (keyIdx < 0) return "";
  int colonIdx = json.indexOf(":", keyIdx + token.length());
  if (colonIdx < 0) return "";
  int valStart = json.indexOf("\"", colonIdx + 1);
  if (valStart < 0) return "";
  valStart += 1;
  int valEnd = json.indexOf("\"", valStart);
  if (valEnd < 0) return "";
  return json.substring(valStart, valEnd);
}

// ── 4. MQTT STATUS & OTA PROGRESS ────────────────────────────────────────────
void emitOtaStatus(const char* depId, const char* stage, const char* status, const char* err = nullptr) {
  if (!mqttClient.connected() && WiFi.status() == WL_CONNECTED) {
    connectMQTT();
  }
  char buf[512];
  if (err) {
    snprintf(buf, sizeof(buf),
      "{\"schema_version\":\"1.0\",\"device_id\":\"%s\",\"deployment_id\":\"%s\","
      "\"stage\":\"%s\",\"status\":\"%s\",\"error\":\"%s\"}",
      DEVICE_ID, depId, stage, status, err);
  } else {
    snprintf(buf, sizeof(buf),
      "{\"schema_version\":\"1.0\",\"device_id\":\"%s\",\"deployment_id\":\"%s\","
      "\"stage\":\"%s\",\"status\":\"%s\"}",
      DEVICE_ID, depId, stage, status);
  }
  Serial.printf("[EdgeFleet OTA] %s -> %s\n", stage, status);
  mqttClient.publish(topicUpdateStatus.c_str(), buf, false);
  mqttClient.loop();
}

// ── 5. WIRELESS OTA DOWNLOAD & FLASH ENGINE ──────────────────────────────────
void performOTA(String downloadUrl, String deploymentId) {
  otaInProgress = true;
  Serial.println("\n[OTA] Starting OTA Flash...");
  emitOtaStatus(deploymentId.c_str(), "TRANSFERRING", "in_progress");

  HTTPClient http;
  http.begin(downloadUrl);
  http.setTimeout(30000);

  int httpCode = http.GET();
  if (httpCode != HTTP_CODE_OK) {
    char err[64];
    snprintf(err, sizeof(err), "HTTP GET failed, code: %d", httpCode);
    emitOtaStatus(deploymentId.c_str(), "FAILED", "failed", err);
    http.end();
    otaInProgress = false;
    return;
  }

  int contentLength = http.getSize();
  if (contentLength <= 0 || !Update.begin(contentLength, U_FLASH)) {
    emitOtaStatus(deploymentId.c_str(), "FAILED", "failed", "Insufficient space");
    http.end();
    otaInProgress = false;
    return;
  }

  emitOtaStatus(deploymentId.c_str(), "INSTALLING", "in_progress");
  WiFiClient* stream = http.getStreamPtr();
  size_t written = Update.writeStream(*stream);

  if (written != (size_t)contentLength || !Update.end()) {
    emitOtaStatus(deploymentId.c_str(), "FAILED", "failed", "Verification failed");
    Update.abort();
    http.end();
    otaInProgress = false;
    return;
  }

  http.end();
  emitOtaStatus(deploymentId.c_str(), "REBOOTING", "in_progress");
  emitOtaStatus(deploymentId.c_str(), "SUCCESS", "completed");
  mqttClient.loop();
  delay(1200);

  ESP.restart();
}

// ── 6. MQTT INBOUND DISPATCHER ───────────────────────────────────────────────
void onMqttMessage(char* topic, byte* payload, unsigned int length) {
  String message;
  message.reserve(length + 1);
  for (unsigned int i = 0; i < length; i++) message += (char)payload[i];

  if (message.indexOf("\"ota_update\"") >= 0) {
    String firmwareUrl = extractJsonString(message, "firmware_url");
    String depId       = extractJsonString(message, "deployment_id");

    if (firmwareUrl.length() > 0 && depId.length() > 0) {
      if (firmwareUrl.startsWith("/")) {
        firmwareUrl = "http://" + String(GATEWAY_HOST) + firmwareUrl;
      } else if (firmwareUrl.indexOf("://127.0.0.1") >= 0 || firmwareUrl.indexOf("://localhost") >= 0) {
        firmwareUrl.replace("://127.0.0.1", "://" + String(GATEWAY_HOST));
        firmwareUrl.replace("://localhost", "://" + String(GATEWAY_HOST));
      }
      performOTA(firmwareUrl, depId);
    }
  }
}

// ── 7. WI-FI & MQTT ──────────────────────────────────────────────────────────
void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  int attempts = 0;
  while (WiFi.status() != WL_CONNECTED && attempts < 30) {
    delay(500);
    attempts++;
  }
}

void connectMQTT() {
  if (mqttClient.connected() || WiFi.status() != WL_CONNECTED) return;
  const char* lwtPayload = "{\"status\":\"offline\"}";
  if (mqttClient.connect(DEVICE_ID, topicStatus.c_str(), 1, true, lwtPayload)) {
    mqttClient.subscribe(topicCommands.c_str(), 1);

    char statusBuf[256];
    snprintf(statusBuf, sizeof(statusBuf),
      "{\"status\":\"online\",\"uptime_seconds\":%lu,\"ip_address\":\"%s\",\"firmware_version\":\"%s\",\"board_variant\":\"%s\"}",
      millis() / 1000, WiFi.localIP().toString().c_str(), VERSION, BOARD_VARIANT);
    mqttClient.publish(topicStatus.c_str(), statusBuf, true);
  }
}

void sendTelemetry() {
  if (!mqttClient.connected()) return;
  float tempC = temperatureRead();
  long rssi = WiFi.RSSI();
  uint32_t freeHeap = ESP.getFreeHeap();
  unsigned long uptime = millis() / 1000;

  char teleBuf[384];
  snprintf(teleBuf, sizeof(teleBuf),
    "{\"device_id\":\"%s\",\"firmware_version\":\"%s\","
    "\"readings\":{\"temperature\":%.1f,\"wifi_rssi\":%ld,\"free_heap\":%u,\"uptime_seconds\":%lu,\"led_mode\":\"SOLID_HOLD_ON\"}}",
    DEVICE_ID, VERSION, tempC, rssi, freeHeap, uptime);

  mqttClient.publish(topicTelemetry.c_str(), teleBuf, false);
}

// ── 8. SETUP & LOOP ──────────────────────────────────────────────────────────
void setup() {
  // Turn and HOLD onboard blue LED permanently ON (Active LOW on SuperMini)
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW); // LOW turns blue LED solid ON on ESP32-C3 SuperMini!

  Serial.begin(115200);
  delay(500);

  topicTelemetry    = "edgefleet/v1/devices/" + String(DEVICE_ID) + "/telemetry";
  topicStatus       = "edgefleet/v1/devices/" + String(DEVICE_ID) + "/status";
  topicCommands     = "edgefleet/v1/devices/" + String(DEVICE_ID) + "/commands";
  topicUpdateStatus = "edgefleet/v1/devices/" + String(DEVICE_ID) + "/update/status";

  mqttClient.setServer(GATEWAY_HOST, MQTT_PORT);
  mqttClient.setCallback(onMqttMessage);
  mqttClient.setBufferSize(1024);
  mqttClient.setKeepAlive(60);

  connectWiFi();
  connectMQTT();
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    connectWiFi();
  }

  if (!mqttClient.connected() && WiFi.status() == WL_CONNECTED) {
    static unsigned long lastReconnect = 0;
    if (millis() - lastReconnect > 4000) {
      lastReconnect = millis();
      connectMQTT();
    }
  } else {
    mqttClient.loop();
  }

  // Ensure blue LED stays solid HELD ON at all times
  digitalWrite(LED_PIN, LOW);

  // Periodic telemetry
  if (!otaInProgress && (millis() - lastTelemetryTime > TELEMETRY_INTERVAL_MS)) {
    lastTelemetryTime = millis();
    sendTelemetry();
  }
}
