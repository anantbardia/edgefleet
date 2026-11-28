/*
 * EdgeFleet Demo Firmware — Arduino Uno (External LED on Pin 9 / GPIO 9)
 * Communicates with the EdgeFleet Raspberry Pi gateway via USB Serial (115200 baud)
 * and blinks an external LED connected to Digital Pin 9 every 300ms.
 */

#define FIRMWARE_VERSION   "2.0.0"
#define DEVICE_ID          "uno-001"
#define BAUD_RATE          115200
#define LED_PIN            9
#define BLINK_INTERVAL_MS  300

unsigned long last_telemetry_time = 0;
unsigned long last_blink_time = 0;
const unsigned long TELEMETRY_INTERVAL_MS = 3000;
unsigned long loop_counter = 0;
bool led_state = false;

long read_internal_vcc_mv() {
  #if defined(__AVR_ATmega328P__) || defined(__AVR_ATmega168__)
    ADMUX = _BV(REFS0) | _BV(MUX3) | _BV(MUX2) | _BV(MUX1);
  #else
    return 5000;
  #endif
  delay(2);
  ADCSRA |= _BV(ADSC);
  while (bit_is_set(ADCSRA, ADSC));
  uint8_t low  = ADCL;
  uint8_t high = ADCH;
  long result = (high << 8) | low;
  return 1125300L / result;
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);

  Serial.begin(BAUD_RATE);
  while (!Serial && millis() < 2000);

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

  // Non-blocking external LED blink on Pin 9
  if (now - last_blink_time >= BLINK_INTERVAL_MS) {
    last_blink_time = now;
    led_state = !led_state;
    digitalWrite(LED_PIN, led_state ? HIGH : LOW);
  }

  // Handle incoming EdgeFleet gateway commands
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

  // Periodic JSON telemetry stream
  if (now - last_telemetry_time >= TELEMETRY_INTERVAL_MS) {
    last_telemetry_time = now;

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
    Serial.print(",\"led_pin9\":");
    Serial.print(led_state ? 1 : 0);
    Serial.print(",\"loop_count\":");
    Serial.print(loop_counter);
    Serial.println("}}");
  }
}
