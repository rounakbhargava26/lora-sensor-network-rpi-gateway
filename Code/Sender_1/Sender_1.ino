#include <Arduino.h>
#include <Wire.h>
#include <U8g2lib.h>
#include <DHT.h>

#define HELTEC_NO_DISPLAY
#include <heltec_unofficial.h>

// ========== NODE SETTINGS ==========
#define NODE_ID        1        // 1..4  (change per node)
#define DHT_PIN        4
#define DHT_TYPE       DHT11
#define MAINS_POWERED  true     // true: battery field = 0. false: reads board battery

// ========== RADIO SETTINGS (must be identical on all radios) ==========
#define FREQUENCY_MHZ     866.0   // India licence-free band 865-867 MHz
#define BANDWIDTH_KHZ     125.0
#define SPREADING_FACTOR  9
#define CODING_RATE       5       // 4/5
#define SYNC_WORD         0x12
#define PREAMBLE_LEN      8
#define TX_POWER_DBM      14
#define NETWORK_ID        0xA7    // packets with another ID are ignored

// ========== TIMING ==========
#define REPORT_INTERVAL_MS 60000UL
#define MAX_JITTER_MS      3000
#define DHT_TRIES          3
#define DHT_RETRY_GAP_MS   2000
#define ACK_TIMEOUT_MS     1000
#define MAX_RETRIES        2
#define LOW_BATTERY_MV     3300

// ========== FLAGS (byte 10) ==========
#define FLAG_SENSOR_FAULT 0x01
#define FLAG_LOW_BATTERY  0x02
#define FLAG_RETRY        0x04

// ========== OLED ==========
#define OLED_SDA 17
#define OLED_SCL 18
#define OLED_RST 21
#define VEXT_PIN 36

U8G2_SSD1306_128X64_NONAME_F_HW_I2C oled(U8G2_R0, OLED_RST);
DHT dht(DHT_PIN, DHT_TYPE);

volatile bool rxFlag = false;
bool radioReady = false;
uint16_t sequenceNumber = 0;
unsigned long baseTime = 0;
unsigned long nextSendTime = 0;

void IRAM_ATTR onRadioEvent() { rxFlag = true; }

uint8_t xorSum(const uint8_t* data, size_t len) {
  uint8_t x = 0;
  for (size_t i = 0; i < len; i++) x ^= data[i];
  return x;
}

void showOLED(float t, float h, const char* status) {
  char line1[30], line2[30], line3[30];
  snprintf(line1, sizeof(line1), "Node %d  Seq %u", NODE_ID, sequenceNumber);
  if (isnan(t)) snprintf(line2, sizeof(line2), "Temp: --");
  else snprintf(line2, sizeof(line2), "Temp: %.1f C", t);
  if (isnan(h)) snprintf(line3, sizeof(line3), "Humidity: --");
  else snprintf(line3, sizeof(line3), "Humidity: %.1f %%", h);

  oled.clearBuffer();
  oled.setFont(u8g2_font_6x12_tf);
  oled.drawStr(0, 11, "LoRa Climate Net");
  oled.drawStr(0, 23, line1);
  oled.drawStr(0, 37, line2);
  oled.drawStr(0, 49, line3);
  oled.drawStr(0, 62, status);
  oled.sendBuffer();
}

// Read the DHT up to DHT_TRIES times, 2 s apart.
bool readSensor(float &t, float &h) {
  for (int i = 0; i < DHT_TRIES; i++) {
    h = dht.readHumidity();
    t = dht.readTemperature();
    if (!isnan(t) && !isnan(h)) return true;
    Serial.println("DHT read failed, retrying...");
    if (i < DHT_TRIES - 1) delay(DHT_RETRY_GAP_MS);
  }
  return false;
}

uint16_t readBatteryMv() {
#if MAINS_POWERED
  return 0;
#else
  return (uint16_t)(heltec_vbat() * 1000.0);
#endif
}

// 12-byte packet: NetID, Node, Seq(2), Temp(2), Hum(2), Batt(2), Flags, Checksum
void buildPacket(uint8_t* p, uint16_t seq, int16_t temp10, uint16_t hum10,
                 uint16_t battMv, uint8_t flags) {
  p[0] = NETWORK_ID;
  p[1] = NODE_ID;
  p[2] = seq >> 8;       p[3] = seq & 0xFF;
  p[4] = (uint16_t)temp10 >> 8;  p[5] = (uint16_t)temp10 & 0xFF;
  p[6] = hum10 >> 8;     p[7] = hum10 & 0xFF;
  p[8] = battMv >> 8;    p[9] = battMv & 0xFF;
  p[10] = flags;
  p[11] = xorSum(p, 11);
}

// Listen before talk: channel activity detection, up to 5 tries.
void waitForQuietChannel() {
  for (int i = 0; i < 5; i++) {
    int s = radio.scanChannel();
    if (s != RADIOLIB_LORA_DETECTED) return;
    delay(random(50, 300));
  }
}

// Wait up to ACK_TIMEOUT_MS for a valid 5-byte ACK carrying our sequence number.
bool waitForAck(uint16_t seq) {
  rxFlag = false;
  radio.startReceive();
  unsigned long end = millis() + ACK_TIMEOUT_MS;
  while (millis() < end) {
    if (rxFlag) {
      rxFlag = false;
      uint8_t ack[16];
      size_t len = radio.getPacketLength();
      if (len == 5 && radio.readData(ack, 5) == RADIOLIB_ERR_NONE) {
        uint16_t ackSeq = ((uint16_t)ack[2] << 8) | ack[3];
        if (ack[0] == NETWORK_ID && ack[1] == NODE_ID &&
            xorSum(ack, 4) == ack[4] && ackSeq == seq) {
          return true;
        }
      }
      radio.startReceive();
    }
    delay(2);
  }
  return false;
}

// Send with up to MAX_RETRIES retries after a random backoff.
bool sendWithRetry(uint8_t* packet, uint16_t seq, int &attemptsUsed) {
  for (int attempt = 0; attempt <= MAX_RETRIES; attempt++) {
    attemptsUsed = attempt + 1;

    if (attempt > 0) {
      packet[10] |= FLAG_RETRY;
      packet[11] = xorSum(packet, 11);
      delay(random(300, 1200));   // random backoff
    }

    waitForQuietChannel();
    int state = radio.transmit(packet, 12);
    Serial.printf("TX attempt %d, state %d\n", attemptsUsed, state);

    if (state == RADIOLIB_ERR_NONE && waitForAck(seq)) return true;
  }
  return false;
}

void setup() {
  heltec_setup();
  Serial.println();
  Serial.printf("LoRa Climate Net sensor node %d\n", NODE_ID);

  pinMode(VEXT_PIN, OUTPUT);
  digitalWrite(VEXT_PIN, LOW);
  delay(100);
  Wire.begin(OLED_SDA, OLED_SCL);
  oled.begin();
  oled.setContrast(255);
  showOLED(NAN, NAN, "Starting...");

  dht.begin();
  delay(2000);

  int state = radio.begin(FREQUENCY_MHZ, BANDWIDTH_KHZ, SPREADING_FACTOR,
                          CODING_RATE, SYNC_WORD, TX_POWER_DBM, PREAMBLE_LEN);
  Serial.printf("Radio init result: %d\n", state);

  if (state == RADIOLIB_ERR_NONE) {
    radio.setDio1Action(onRadioEvent);
    radioReady = true;
    showOLED(NAN, NAN, "LoRa ready");
  } else {
    showOLED(NAN, NAN, "Radio error");
  }

  randomSeed(esp_random());
  baseTime = millis() + random(1000, 6000);
  nextSendTime = baseTime;
}

void loop() {
  heltec_loop();

  if (!radioReady) { delay(1000); return; }
  if ((long)(millis() - nextSendTime) < 0) { delay(20); return; }

  float t = NAN, h = NAN;
  bool ok = readSensor(t, h);

  uint16_t battMv = readBatteryMv();
  uint8_t flags = 0;
  int16_t temp10 = 0;
  uint16_t hum10 = 0;

  if (ok) {
    temp10 = (int16_t)lroundf(t * 10.0f);
    hum10 = (uint16_t)lroundf(h * 10.0f);
  } else {
    flags |= FLAG_SENSOR_FAULT;   // send a fault packet instead of staying silent
  }
  if (!MAINS_POWERED && battMv < LOW_BATTERY_MV) flags |= FLAG_LOW_BATTERY;

  uint8_t packet[12];
  buildPacket(packet, sequenceNumber, temp10, hum10, battMv, flags);

  showOLED(t, h, ok ? "Sending..." : "Sensor fault");
  int attempts = 0;
  bool acked = sendWithRetry(packet, sequenceNumber, attempts);

  char status[30];
  if (acked) snprintf(status, sizeof(status), "ACK ok (try %d)", attempts);
  else snprintf(status, sizeof(status), "NO ACK");
  Serial.printf("Seq %u: %s\n", sequenceNumber, status);
  showOLED(t, h, status);

  sequenceNumber++;                       // new reading, new sequence number
  baseTime += REPORT_INTERVAL_MS;         // drift-free 60 s schedule
  nextSendTime = baseTime + random(0, MAX_JITTER_MS + 1);
}