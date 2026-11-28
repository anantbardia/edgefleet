/*
 * EdgeFleet Demo OTA Firmware — ESP32-C3 SuperMini (Onboard LED Blink on GPIO 8)
 * Deploy this compiled .bin wirelessly via the EdgeFleet Dashboard!
 */

#include "EdgeFleet.h"

// ESP32-C3 SuperMini onboard blue LED is on GPIO 8 (active-LOW: LOW = ON, HIGH = OFF)
#define LED_PIN            8
#define BLINK_INTERVAL_MS  250

unsigned long lastBlink = 0;
bool ledOn = false;

void setup() {
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, HIGH);

  // Keeps Wi-Fi, MQTT telemetry, and Wireless FOTA engine alive after OTA reboot
  EdgeFleet.begin("host", "12345678", "10.25.24.209", "esp32-c3-mini", "1.1.0");
}

void loop() {
  EdgeFleet.loop();

  // Non-blocking onboard blue LED blink (every 250ms)
  unsigned long now = millis();
  if (now - lastBlink >= BLINK_INTERVAL_MS) {
    lastBlink = now;
    ledOn = !ledOn;
    digitalWrite(LED_PIN, ledOn ? LOW : HIGH);
  }
}
