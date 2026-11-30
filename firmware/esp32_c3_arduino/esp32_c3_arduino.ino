#include "EdgeFleet.h"

// ==============================================================================
// EdgeFleet ESP32-C3 SuperMini Wireless Firmware & OTA Agent
// ==============================================================================

// 1. Wi-Fi Configuration (Must be the same network the Raspberry Pi is on)
const char* WIFI_SSID     = "host";
const char* WIFI_PASSWORD = "12345678";

// 2. Raspberry Pi Gateway IP / Hostname
// Run `hostname -I` on your Raspberry Pi to see its IP (e.g. "192.168.1.50")
// You can also use "raspberrypi.local" if mDNS is active.
const char* GATEWAY_HOST  = "raspberrypi.local"; // or "192.168.X.X"

// 3. Node Identity & Baseline Firmware Version
const char* DEVICE_ID     = "esp32-c3-mini";
const char* VERSION       = "1.0.0";

// ESP32-C3 SuperMini onboard blue LED is on GPIO 8
#define LED_PIN 8

void setup() {
  pinMode(LED_PIN, OUTPUT);

  // Starts Wi-Fi, MQTT client, and the background Wireless FOTA engine
  EdgeFleet.begin(WIFI_SSID, WIFI_PASSWORD, GATEWAY_HOST, DEVICE_ID, VERSION);
}

void loop() {
  // Keeps the wireless update engine running & sends live telemetry to dashboard
  EdgeFleet.loop();

  // ── YOUR APPLICATION CODE HERE ─────────────────────────────────────────────
  // Heartbeat LED blink (toggles every 500ms)
  static unsigned long lastBlink = 0;
  if (millis() - lastBlink > 500) {
    lastBlink = millis();
    digitalWrite(LED_PIN, !digitalRead(LED_PIN));
  }
}
