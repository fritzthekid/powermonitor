// Nano 33 BLE Sense Rev2: advertises supply voltage (A0 via 100k/100k divider) and a sequence counter.
// Packet (manufacturer data, company id 0xFFFF): uint16 mV (LE), uint16 seq (LE), updated every 2 s.
// Build: arduino-cli compile -b arduino:mbed_nano:nano33ble nano/powermonitor  (library: ArduinoBLE)
#include <ArduinoBLE.h>

uint16_t seq = 0;

void setup() {
  Serial.begin(115200);
  analogReadResolution(12);
  if (!BLE.begin()) { Serial.println("BLE ERROR"); while (1); }
  BLE.setLocalName("powermonitor");   // flashed Nano still advertises "netzwaechter" until re-flashed
}

void loop() {
  uint32_t sum = 0;
  for (int i = 0; i < 32; i++) sum += analogRead(A0);
  uint16_t mv = sum / 32 * 6600UL / 4095;       // mV at the divider input (100k/100k)
  uint8_t d[] = { 0xFF, 0xFF, (uint8_t)mv, (uint8_t)(mv >> 8),
                  (uint8_t)seq, (uint8_t)(seq >> 8) };
  seq++;
  BLE.stopAdvertise();
  BLE.setManufacturerData(d, sizeof d);          // 0xFFFF = test company id
  BLE.advertise();
  Serial.print(mv); Serial.print(" mV, seq "); Serial.println(seq);
  delay(2000);
}
