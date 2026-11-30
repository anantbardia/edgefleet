/*
 * ==============================================================================
 * EdgeFleet Arduino Uno (ATmega328P) — Default Firmware Sketch
 * ==============================================================================
 * 
 * Communicates with the EdgeFleet Raspberry Pi gateway via USB Serial at 115200 baud.
 * Emits newline-delimited JSON telemetry, blinks the onboard LED, and responds to queries.
 * 
 * Instructions:
 *  1. Open this file in Arduino IDE.
 *  2. Select Board: "Arduino Uno" and your serial port.
 *  3. Click Upload.
 *  4. Plug the Arduino Uno via USB cable into the Raspberry Pi.
 *     The Pi automatically ingests live telemetry into your EdgeFleet Dashboard!
 */

#define FIRMWARE_VERSION "1.0.0"
#define DEVICE_ID        "uno-001"
#define BAUD_RATE        115200
#define LED_PIN          13   // Onboard LED on Arduino Uno (Pin 13)

unsigned long last_telemetry_time = 0;
const unsigned long TELEMETRY_INTERVAL_MS = 3000;
unsigned long loop_counter = 0;

// Read internal 1.1V bandgap reference to calculate true supply voltage (VCC in mV)
long read_internal_vcc_mv() {
  #if defined(__AVR_ATmega328P__) || defined(__AVR_ATmega168__)
    ADMUX = _BV(REFS0) | _BV(MUX3) | _BV(MUX2) | _BV(MUX1);
  #else
    return 5000;
  #endif
  delay(2); // Wait for Vref to settle
  ADCSRA |= _BV(ADSC); // Start conversion
  while (bit_is_set(ADCSRA, ADSC));
  uint8_t low  = ADCL;
  uint8_t high = ADCH;
  long result = (high << 8) | low;
  result = 1125300L / result; // Calculate Vcc (in mV)
  return result;
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  Serial.begin(BAUD_RATE);
  while (!Serial && millis() < 2000); // Wait for serial connection

  // Startup boot greeting
  Serial.println();
  Serial.print("{\"event\":\"boot\",\"device_id\":\"");
  Serial.print(DEVICE_ID);
  Serial.print("\",\"version\":\"");
  Serial.print(FIRMWARE_VERSION);
  Serial.println("\",\"baud\":115200}");
}

void loop() {
  loop_counter++;
  unsigned long now = millis();

  // 1. Handle incoming serial commands from Gateway
  if (Serial.available() > 0) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    if (cmd == "PING") {
      Serial.println("{\"response\":\"PONG\"}");
    } else if (cmd == "VERSION") {
      Serial.print("{\"version\":\"");
      Serial.print(FIRMWARE_VERSION);
      Serial.println("\"}");
    } else if (cmd == "INFO") {
      Serial.print("{\"device_id\":\"");
      Serial.print(DEVICE_ID);
      Serial.print("\",\"version\":\"");
      Serial.print(FIRMWARE_VERSION);
      Serial.print("\",\"uptime_ms\":");
      Serial.print(now);
      Serial.println("}");
    }
  }

  // 2. Periodic telemetry stream to EdgeFleet Dashboard
  if (now - last_telemetry_time >= TELEMETRY_INTERVAL_MS) {
    last_telemetry_time = now;

    // Toggle onboard LED on every telemetry packet
    digitalWrite(LED_PIN, !digitalRead(LED_PIN));

    int raw_analog = analogRead(A0);
    float light_lux = (raw_analog / 1023.0f) * 800.0f;
    long vcc = read_internal_vcc_mv();

    Serial.print("{\"schema_version\":\"1.0\",\"device_id\":\"");
    Serial.print(DEVICE_ID);
    Serial.print("\",\"firmware_version\":\"");
    Serial.print(FIRMWARE_VERSION);
    Serial.print("\",\"uptime_seconds\":");
    Serial.print(now / 1000);
    Serial.print(",\"readings\":{\"light_lux\":");
    Serial.print(light_lux, 1);
    Serial.print(",\"vcc_mv\":");
    Serial.print(vcc);
    Serial.print(",\"loop_count\":");
    Serial.print(loop_counter);
    Serial.println("}}");
  }
}
