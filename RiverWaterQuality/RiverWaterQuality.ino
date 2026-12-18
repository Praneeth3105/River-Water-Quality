#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <esp_system.h>
#include <math.h>

// ========================================
// WIFI AND SERVER CONFIGURATION
// ========================================

const char* WIFI_SSID = "OnePlus Nord CE 2 Lite 5G";
const char* WIFI_PASSWORD = "AKTM@2231";

const char* SERVER_URL =
    "http://10.176.26.1:5000/api/ingest";

const char* DEVICE_KEY = "4240de6434bc5b6a92aedc3b4d2b098797aabeb7";

// ========================================
// PIN CONFIGURATION
// ========================================

#define TDS_PIN 34
#define TURBIDITY_PIN 35

// ========================================
// SENSOR CONFIGURATION
// ========================================

const float DIVIDER_FACTOR = 2.0;
const float TDS_GAIN = 1.0;
const float TEMPERATURE = 25.0;

const float CLEAR_V = 4.10;
const float CLOUDY_V = 2.00;

const bool CALIBRATED = false;

const unsigned long SAMPLE_INTERVAL = 5000;

uint32_t bootId;
uint32_t sequence = 0;

// ========================================
// WIFI CONNECTION
// ========================================

void connectWiFi() {

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.print("Connecting to Wi-Fi");

  unsigned long startTime = millis();

  while (WiFi.status() != WL_CONNECTED &&
         millis() - startTime < 20000) {

    delay(500);
    Serial.print(".");
  }

  if (WiFi.status() == WL_CONNECTED) {

    Serial.println("\nWi-Fi Connected");

    Serial.print("ESP32 IP: ");
    Serial.println(WiFi.localIP());

    Serial.print("Gateway: ");
    Serial.println(WiFi.gatewayIP());

    Serial.print("Signal strength: ");
    Serial.println(WiFi.RSSI());

  } else {

    Serial.println("\nWi-Fi connection failed");
  }
}

// ========================================
// READ FILTERED ANALOG VOLTAGE
// ========================================

float readVoltage(int pin) {

  const int samples = 25;
  uint32_t readings[samples];

  for (int i = 0; i < samples; i++) {

    readings[i] = analogReadMilliVolts(pin);
    delay(5);
  }

  // Sort readings for median filtering

  for (int i = 1; i < samples; i++) {

    uint32_t value = readings[i];
    int j = i - 1;

    while (j >= 0 && readings[j] > value) {

      readings[j + 1] = readings[j];
      j--;
    }

    readings[j + 1] = value;
  }

  return readings[samples / 2] / 1000.0;
}

// ========================================
// READ SENSORS AND SEND DATA
// ========================================

void sendSensorData() {

  if (WiFi.status() != WL_CONNECTED) {

    Serial.println("Wi-Fi disconnected");
    connectWiFi();
    return;
  }

  // Read sensor voltages

  float tdsVoltage = readVoltage(TDS_PIN);

  float turbidityADC = readVoltage(TURBIDITY_PIN);

  float turbidityVoltage =
      turbidityADC * DIVIDER_FACTOR;

  // ========================================
  // TDS CALCULATION
  // ========================================

  float compensation =
      1.0 + 0.02 * (TEMPERATURE - 25.0);

  float voltage = tdsVoltage / compensation;

  float rawTDS =
      (133.42 * voltage * voltage * voltage
       - 255.86 * voltage * voltage
       + 857.39 * voltage) * 0.5 * TDS_GAIN;

  float tdsValue =
      constrain(rawTDS, 0.0f, 1000.0f);

  // ========================================
  // RELATIVE CLOUDINESS CALCULATION
  // ========================================

  float cloudiness = constrain(
      100.0f * (CLEAR_V - turbidityVoltage)
      / (CLEAR_V - CLOUDY_V),
      0.0f,
      100.0f
  );

  // ========================================
  // SENSOR VALIDATION
  // ========================================

  bool sensorValid =
      tdsVoltage <= 2.35 &&
      rawTDS <= 1000.0 &&
      turbidityVoltage >= 0.10 &&
      turbidityVoltage <= 4.70;

  char sensorNote[120];

  if (!sensorValid) {

    snprintf(
        sensorNote,
        sizeof(sensorNote),
        "Sensor check required. Estimated turbidity AO: %.3f V",
        turbidityVoltage
    );

  } else {

    snprintf(
        sensorNote,
        sizeof(sensorNote),
        "Sensor reading received; verify calibration"
    );
  }

  // Limit transmitted voltage to the API's allowed range.
  // The original invalid voltage is preserved in sensorNote.

  float reportedTurbidityVoltage =
      constrain(turbidityVoltage, 0.0f, 5.5f);

  // ========================================
  // SERIAL MONITOR OUTPUT
  // ========================================

  Serial.println("\n==========================");

  Serial.print("TDS: ");
  Serial.print(tdsValue);
  Serial.println(" ppm");

  Serial.print("TDS Voltage: ");
  Serial.print(tdsVoltage, 3);
  Serial.println(" V");

  Serial.print("Turbidity ADC: ");
  Serial.print(turbidityADC, 3);
  Serial.println(" V");

  Serial.print("Turbidity AO: ");
  Serial.print(turbidityVoltage, 3);
  Serial.println(" V");

  Serial.print("Relative Cloudiness: ");
  Serial.print(cloudiness);
  Serial.println(" %");

  Serial.print("Sensor Status: ");
  Serial.println(sensorNote);

  // ========================================
  // CREATE JSON DATA
  // ========================================

  sequence++;

  char payload[600];

  snprintf(
      payload,
      sizeof(payload),

      "{\"sample_id\":\"%08lx-%08lx-%lu\","
      "\"tds_ppm\":%.2f,"
      "\"cloudiness_percent\":%.2f,"
      "\"tds_voltage\":%.3f,"
      "\"turbidity_voltage\":%.3f,"
      "\"sensor_valid\":%s,"
      "\"calibrated\":%s,"
      "\"sensor_note\":\"%s\"}",

      (unsigned long)(
          ESP.getEfuseMac() & 0xffffffffULL
      ),

      (unsigned long)bootId,
      (unsigned long)sequence,

      tdsValue,
      cloudiness,
      tdsVoltage,
      reportedTurbidityVoltage,

      sensorValid ? "true" : "false",
      CALIBRATED ? "true" : "false",
      sensorNote
  );

  // ========================================
  // SEND TO PYTHON SERVER
  // ========================================

  WiFiClient client;
  HTTPClient http;

  http.setTimeout(10000);

  if (!http.begin(client, SERVER_URL)) {

    Serial.println("Unable to initialize HTTP");
    return;
  }

  http.addHeader(
      "Content-Type",
      "application/json"
  );

  http.addHeader(
      "X-Device-Key",
      DEVICE_KEY
  );

  int httpCode = http.POST(String(payload));

  Serial.print("Server HTTP: ");
  Serial.println(httpCode);

  if (httpCode >= 200 && httpCode < 300) {

    Serial.println("Data sent successfully!");

  } else if (httpCode > 0) {

    Serial.println("Server rejected request:");
    Serial.println(http.getString());

  } else {

    Serial.print("Connection error: ");
    Serial.println(http.errorToString(httpCode));
  }

  http.end();

  Serial.println("==========================");
}

// ========================================
// SETUP
// ========================================

void setup() {

  Serial.begin(115200);

  analogReadResolution(12);

  analogSetPinAttenuation(TDS_PIN, ADC_11db);

  analogSetPinAttenuation(
      TURBIDITY_PIN,
      ADC_11db
  );

  bootId = esp_random();

  Serial.println("River Water Quality System");

  connectWiFi();
}

// ========================================
// MAIN LOOP
// ========================================

void loop() {

  sendSensorData();

  delay(SAMPLE_INTERVAL);
}