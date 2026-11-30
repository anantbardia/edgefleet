/*
 * ==============================================================================
 * EdgeFleet ESP32-C3 SuperMini — Initial Flash & Wireless OTA Agent
 * ==============================================================================
 * 
 * Flash this sketch ONCE via USB cable from Arduino IDE.
 * After this initial flash, all future code updates are done 100% WIRELESSLY 
 * over Wi-Fi via your EdgeFleet Web Dashboard!
 * 
 * Required Arduino IDE Libraries:
 *  - PubSubClient (by Nick O'Leary) -> Install via Sketch > Include Library > Manage Libraries
 * 
 * Board settings:
 *  - Board: "ESP32C3 Dev Module" (or ESP32-C3)
 *  - Flash Size: 4MB
 *  - Partition Scheme: Default 4MB with spiffs / Minimal SPIFFS (Large APPS with OTA)
 */

#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <Update.h>
#include <PubSubClient.h>
#include <ESPmDNS.h>

// ── 1. CONFIGURATION (Set your network details here) ─────────────────────────
const char* WIFI_SSID     = "host";              // Wi-Fi network name
const char* WIFI_PASSWORD = "12345678";          // Wi-Fi password

// Raspberry Pi Address:
// Set to your Raspberry Pi's IP address (or "raspberrypi.local")
const char* GATEWAY_HOST  = "192.168.137.2"; // Your Raspberry Pi IP
// Raspberry Pi Address on Wi-Fi ("host"):
const char* GATEWAY_HOST  = "10.235.58.199"; // Your Raspberry Pi Wi-Fi IP
const int   MQTT_PORT     = 1883;

// Device & Version identifiers
const char* DEVICE_ID     = "esp32-c3-mini";
const char* VERSION       = "1.0.0";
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

// Forward declarations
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
  Serial.println("\n==================================================");
  Serial.println("[OTA] Starting Wireless OTA Flash...");
  Serial.printf("[OTA] Firmware URL: %s\n", downloadUrl.c_str());
  Serial.println("==================================================");

  emitOtaStatus(deploymentId.c_str(), "TRANSFERRING", "in_progress");

  HTTPClient http;
  http.begin(downloadUrl);
  http.setTimeout(30000);

  int httpCode = http.GET();
  if (httpCode != HTTP_CODE_OK) {
    char err[64];
    snprintf(err, sizeof(err), "HTTP GET failed, status code: %d", httpCode);
    Serial.printf("[OTA Error] %s\n", err);
    emitOtaStatus(deploymentId.c_str(), "FAILED", "failed", err);
    http.end();
    otaInProgress = false;
    return;
  }

  int contentLength = http.getSize();
  Serial.printf("[OTA] Firmware binary size: %d bytes\n", contentLength);

  if (contentLength <= 0 || !Update.begin(contentLength, U_FLASH)) {
    Serial.printf("[OTA Error] Partition space check failed: %s\n", Update.errorString());
    emitOtaStatus(deploymentId.c_str(), "FAILED", "failed", "Insufficient partition space");
    http.end();
    otaInProgress = false;
    return;
  }

  emitOtaStatus(deploymentId.c_str(), "INSTALLING", "in_progress");
  WiFiClient* stream = http.getStreamPtr();
  size_t written = Update.writeStream(*stream);

  Serial.printf("[OTA] Written %d of %d bytes to flash\n", written, contentLength);

  if (written != (size_t)contentLength || !Update.end()) {
    Serial.printf("[OTA Error] Flash write verification failed: %s\n", Update.errorString());
    emitOtaStatus(deploymentId.c_str(), "FAILED", "failed", "Flash write mismatch");
    Update.abort();
    http.end();
    otaInProgress = false;
    return;
  }

  http.end();
  Serial.println("[OTA Success] Flash complete! Rebooting into new firmware...");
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

  Serial.printf("[MQTT Inbound] Topic: %s\nPayload: %s\n", topic, message.c_str());

  if (message.indexOf("\"ota_update\"") >= 0) {
    String firmwareUrl = extractJsonString(message, "firmware_url");
    String depId       = extractJsonString(message, "deployment_id");

    if (firmwareUrl.length() > 0 && depId.length() > 0) {
      // Normalize relative or localhost URLs
      if (firmwareUrl.startsWith("/")) {
        firmwareUrl = "http://" + String(GATEWAY_HOST) + firmwareUrl;
      } else if (firmwareUrl.indexOf("://127.0.0.1") >= 0 || firmwareUrl.indexOf("://localhost") >= 0) {
        firmwareUrl.replace("://127.0.0.1", "://" + String(GATEWAY_HOST));
        firmwareUrl.replace("://localhost", "://" + String(GATEWAY_HOST));
      }

      Serial.printf("[Command] Triggering OTA: %s (Job ID: %s)\n", firmwareUrl.c_str(), depId.c_str());
      performOTA(firmwareUrl, depId);
    }
  }
}

// ── 7. WI-FI & MQTT CONNECTION MANAGERS ──────────────────────────────────────
void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;

  Serial.printf("[Wi-Fi] Connecting to %s", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  int attempts = 0;
  while (WiFi.status() != WL_CONNECTED && attempts < 30) {
    delay(500);
    Serial.print(".");
    attempts++;
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("\n[Wi-Fi] Connected! ESP32 IP: %s\n", WiFi.localIP().toString().c_str());

    // Resolve mDNS if GATEWAY_HOST ends in .local
    String hostStr = String(GATEWAY_HOST);
    if (hostStr.endsWith(".local")) {
      if (MDNS.begin(DEVICE_ID)) {
        String cleanHost = hostStr.substring(0, hostStr.length() - 6);
        Serial.printf("[mDNS] Querying %s.local...\n", cleanHost.c_str());
        IPAddress resolvedIP = MDNS.queryHost(cleanHost);
        if (resolvedIP != INADDR_NONE) {
          Serial.printf("[mDNS] Resolved %s.local -> %s\n", cleanHost.c_str(), resolvedIP.toString().c_str());
          mqttClient.setServer(resolvedIP, MQTT_PORT);
        }
      }
    }
  } else {
    Serial.println("\n[Wi-Fi Warning] Connection timed out. Will retry...");
  }
}

void connectMQTT() {
  if (mqttClient.connected() || WiFi.status() != WL_CONNECTED) return;

  Serial.printf("[MQTT] Connecting to EdgeFleet broker at %s:%d...\n", GATEWAY_HOST, MQTT_PORT);

  const char* lwtPayload = "{\"status\":\"offline\"}";
  if (mqttClient.connect(DEVICE_ID, topicStatus.c_str(), 1, true, lwtPayload)) {
    Serial.println("[MQTT] Connected successfully!");
    mqttClient.subscribe(topicCommands.c_str(), 1);

    char statusBuf[256];
    snprintf(statusBuf, sizeof(statusBuf),
      "{\"status\":\"online\",\"uptime_seconds\":%lu,\"ip_address\":\"%s\",\"firmware_version\":\"%s\",\"board_variant\":\"%s\"}",
      millis() / 1000, WiFi.localIP().toString().c_str(), VERSION, BOARD_VARIANT);
    mqttClient.publish(topicStatus.c_str(), statusBuf, true);
  } else {
    Serial.printf("[MQTT Error] Connection failed, rc=%d. Will retry in loop...\n", mqttClient.state());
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
    "\"readings\":{\"temperature\":%.1f,\"wifi_rssi\":%ld,\"free_heap\":%u,\"uptime_seconds\":%lu}}",
    DEVICE_ID, VERSION, tempC, rssi, freeHeap, uptime);

  mqttClient.publish(topicTelemetry.c_str(), teleBuf, false);
  Serial.printf("[Telemetry] %s\n", teleBuf);
}

// ── 8. ARDUINO SETUP & LOOP ──────────────────────────────────────────────────
void setup() {
  pinMode(LED_PIN, OUTPUT);
  Serial.begin(115200);
  delay(500);

  topicTelemetry    = "edgefleet/v1/devices/" + String(DEVICE_ID) + "/telemetry";
  topicStatus       = "edgefleet/v1/devices/" + String(DEVICE_ID) + "/status";
  topicCommands     = "edgefleet/v1/devices/" + String(DEVICE_ID) + "/commands";
  topicUpdateStatus = "edgefleet/v1/devices/" + String(DEVICE_ID) + "/update/status";

  Serial.println("\n==================================================");
  Serial.printf("  EdgeFleet Node: %s (v%s)\n", DEVICE_ID, VERSION);
  Serial.printf("  Target Gateway: %s:%d\n", GATEWAY_HOST, MQTT_PORT);
  Serial.println("==================================================");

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

  // Periodic telemetry to EdgeFleet Dashboard
  if (!otaInProgress && (millis() - lastTelemetryTime > TELEMETRY_INTERVAL_MS)) {
    lastTelemetryTime = millis();
    sendTelemetry();
  }

  // ── USER APPLICATION CODE ──────────────────────────────────────────────────
  // Heartbeat LED (toggles every 500ms)
  static unsigned long lastBlink = 0;
  if (millis() - lastBlink > 500) {
    lastBlink = millis();
    digitalWrite(LED_PIN, !digitalRead(LED_PIN));
  }
}
