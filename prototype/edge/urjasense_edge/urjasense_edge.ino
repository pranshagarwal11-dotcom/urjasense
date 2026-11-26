/*
 * UrjaSense edge node (ESP32)  —  prototype firmware
 * ---------------------------------------------------
 * Reads a PZEM-004T v3 clamp-on energy meter (V, A, kW, kWh, PF) and a MAX6675
 * thermocouple on the furnace, publishes one reading per minute over MQTT, and runs the
 * furnace guard LOCALLY: if a furnace cycle runs past the set time (+ grace), a relay
 * opens the heater contactor coil. The guard works with no internet.
 *
 * Status: written for the pilot kit (ESP32 + PZEM-004T v3 + MAX6675 + 1-ch relay, ~Rs 1,500).
 *         Not yet flashed on plant hardware; the same logic runs in the prototype simulator.
 *
 * Libraries (Arduino Library Manager):
 *   PZEM004Tv30 (Jakub Mandula), PubSubClient (Nick O'Leary), MAX6675 library (Adafruit)
 *
 * Wiring
 *   PZEM-004T  TX -> GPIO16 (RX2), RX -> GPIO17 (TX2), 5V, GND; CT clamp on the furnace phase
 *   MAX6675    SCK -> GPIO18, CS -> GPIO5, SO -> GPIO19
 *   Relay IN   -> GPIO26  (NC contact in series with the heater contactor coil)
 *   Reset btn  -> GPIO27 to GND (operator acknowledges / re-arms after a cut-off)
 *
 * SAFETY: the relay only interrupts the contactor COIL circuit, never the heater power.
 *         Installation must be done by a licensed electrician.
 */
#include <WiFi.h>
#include <PubSubClient.h>
#include <PZEM004Tv30.h>
#include <max6675.h>

// ---------- settings ----------
const char* WIFI_SSID   = "PLANT_WIFI";
const char* WIFI_PASS   = "change-me";
const char* MQTT_HOST   = "broker.example.com";   // e.g. a HiveMQ / Mosquitto broker
const uint16_t MQTT_PORT = 1883;
const char* PLANT_ID    = "plant01";
const char* MACHINE_ID  = "furnace1";

const float FURNACE_ON_AMPS     = 2.0;   // above this the heater is on
const uint16_t SET_CYCLE_MIN    = 10;    // heat-treatment need for this spring
const uint16_t GRACE_MIN        = 1;     // cut-off at set + grace
const uint32_t PUBLISH_EVERY_MS = 60000; // 1 reading per minute

// ---------- pins ----------
#define PZEM_RX 16
#define PZEM_TX 17
#define TC_SCK 18
#define TC_CS 5
#define TC_SO 19
#define RELAY_PIN 26
#define RESET_PIN 27

PZEM004Tv30 pzem(Serial2, PZEM_RX, PZEM_TX);
MAX6675 thermo(TC_SCK, TC_CS, TC_SO);
WiFiClient net;
PubSubClient mqtt(net);

// furnace guard state
uint32_t cycleStartMs = 0;
bool heaterOn = false, cutOff = false;

// offline buffer: last 240 readings (4 h) are kept if the network drops
struct Reading { uint32_t t; float v, a, kw, kwh, pf, temp; uint16_t cyc; bool cut; };
const int BUF_N = 240;
Reading buf[BUF_N];
int head = 0, count = 0;

void setRelay(bool allowHeater) { digitalWrite(RELAY_PIN, allowHeater ? LOW : HIGH); }

void connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  for (int i = 0; i < 20 && WiFi.status() != WL_CONNECTED; i++) delay(250);
}

bool connectMqtt() {
  if (mqtt.connected()) return true;
  if (WiFi.status() != WL_CONNECTED) return false;
  String id = String("urja-") + MACHINE_ID + "-" + String((uint32_t)ESP.getEfuseMac(), HEX);
  return mqtt.connect(id.c_str());
}

void publishAlert(const char* kind, const char* msg) {
  if (!connectMqtt()) return;
  char topic[64]; snprintf(topic, sizeof(topic), "urjasense/%s/%s/alert", PLANT_ID, MACHINE_ID);
  char payload[200]; snprintf(payload, sizeof(payload), "{\"kind\":\"%s\",\"msg\":\"%s\"}", kind, msg);
  mqtt.publish(topic, payload);
}

void furnaceGuard(float amps) {
  bool on = amps > FURNACE_ON_AMPS;
  if (on && !heaterOn) cycleStartMs = millis();          // a new batch starts
  heaterOn = on;
  if (heaterOn && !cutOff) {
    uint32_t mins = (millis() - cycleStartMs) / 60000;
    if (mins >= SET_CYCLE_MIN + GRACE_MIN) {
      cutOff = true;
      setRelay(false);                                   // open contactor coil -> heater off
      publishAlert("furnace_overrun", "Furnace cycle exceeded set time. Auto cut-off applied.");
    }
  }
  if (cutOff && digitalRead(RESET_PIN) == LOW) {          // operator loads the next batch and re-arms
    cutOff = false; heaterOn = false; setRelay(true);
  }
}

void pushReading() {
  Reading r;
  r.t = millis() / 1000;
  r.v = pzem.voltage(); r.a = pzem.current(); r.kw = pzem.power() / 1000.0;
  r.kwh = pzem.energy(); r.pf = pzem.pf(); r.temp = thermo.readCelsius();
  r.cyc = heaterOn ? (millis() - cycleStartMs) / 60000 : 0; r.cut = cutOff;
  buf[head] = r; head = (head + 1) % BUF_N; if (count < BUF_N) count++;
}

void flushBuffer() {
  if (!connectMqtt()) return;
  char topic[64]; snprintf(topic, sizeof(topic), "urjasense/%s/%s/reading", PLANT_ID, MACHINE_ID);
  while (count > 0) {
    int i = (head - count + BUF_N) % BUF_N;
    Reading& r = buf[i];
    char p[220];
    snprintf(p, sizeof(p),
      "{\"t\":%lu,\"v\":%.1f,\"a\":%.2f,\"kw\":%.3f,\"kwh\":%.3f,\"pf\":%.2f,\"temp_c\":%.1f,\"cycle_min\":%u,\"cutoff\":%s}",
      (unsigned long)r.t, r.v, r.a, r.kw, r.kwh, r.pf, r.temp, r.cyc, r.cut ? "true" : "false");
    if (!mqtt.publish(topic, p)) break;                 // try again next minute
    count--;
  }
}

void setup() {
  Serial.begin(115200);
  pinMode(RELAY_PIN, OUTPUT); setRelay(true);
  pinMode(RESET_PIN, INPUT_PULLUP);
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  connectWifi();
}

uint32_t lastPub = 0, lastGuard = 0;
void loop() {
  if (millis() - lastGuard > 2000) {                      // guard runs every 2 s, offline too
    lastGuard = millis();
    float a = pzem.current();
    if (!isnan(a)) furnaceGuard(a);
  }
  if (millis() - lastPub > PUBLISH_EVERY_MS) {
    lastPub = millis();
    pushReading();
    connectWifi();
    flushBuffer();
  }
  mqtt.loop();
}
