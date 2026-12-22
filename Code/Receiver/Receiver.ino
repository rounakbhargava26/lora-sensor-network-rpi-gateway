// LoRa Climate Net - GATEWAY RADIO (Heltec WiFi LoRa 32 V3, connected to the Pi by USB)
#include <Arduino.h>
#include <Wire.h>
#include <U8g2lib.h>

#define HELTEC_NO_DISPLAY
#include <heltec_unofficial.h>

// ========== RADIO SETTINGS (must match every node) ==========
#define FREQUENCY_MHZ     866.0
#define BANDWIDTH_KHZ     125.0
#define SPREADING_FACTOR  9
#define CODING_RATE       5
#define SYNC_WORD         0x12
#define PREAMBLE_LEN      8
#define TX_POWER_DBM      14
#define NETWORK_ID        0xA7

// ========== OLED ==========
#define OLED_SDA 17
#define OLED_SCL 18
#define OLED_RST 21
#define VEXT_PIN 36

U8G2_SSD1306_128X64_NONAME_F_HW_I2C oled(U8G2_R0, OLED_RST);

volatile bool rxFlag = false;
bool radioReady = false;

void IRAM_ATTR onRadioEvent() { rxFlag = true; }

uint8_t xorSum(const uint8_t* data, size_t len) {
  uint8_t x = 0;
  for (size_t i = 0; i < len; i++) x ^= data[i];
  return x;
}

void showOLED(const char* line1, const char* line2, const char* line3, const char* status) {
  oled.clearBuffer();
  oled.setFont(u8g2_font_6x12_tf);
  oled.drawStr(0, 11, "LoRa Climate Net");
  oled.drawStr(0, 23, line1);
  oled.drawStr(0, 37, line2);
  oled.drawStr(0, 49, line3);
  oled.drawStr(0, 62, status);
  oled.sendBuffer();
}

// 5-byte ACK: NetID, Node, Seq(2), Checksum
void sendAck(uint8_t node, uint16_t seq) {
  uint8_t ack[5];
  ack[0] = NETWORK_ID;
  ack[1] = node;
  ack[2] = seq >> 8;
  ack[3] = seq & 0xFF;
  ack[4] = xorSum(ack, 4);
  delay(40);                    // let the node switch from transmit to receive
  radio.transmit(ack, 5);
}

void setup() {
  heltec_setup();
  Serial.println();
  Serial.println("LoRa Climate Net gateway radio");

  pinMode(VEXT_PIN, OUTPUT);
  digitalWrite(VEXT_PIN, LOW);
  delay(100);
  Wire.begin(OLED_SDA, OLED_SCL);
  oled.begin();
  oled.setContrast(255);
  showOLED("Waiting...", "", "", "Starting...");

  int state = radio.begin(FREQUENCY_MHZ, BANDWIDTH_KHZ, SPREADING_FACTOR,
                          CODING_RATE, SYNC_WORD, TX_POWER_DBM, PREAMBLE_LEN);
  Serial.printf("Radio init result: %d\n", state);

  if (state == RADIOLIB_ERR_NONE) {
    radio.setDio1Action(onRadioEvent);
    radio.startReceive();
    radioReady = true;
    showOLED("Waiting...", "", "", "Listening...");
  } else {
    showOLED("Radio error", "", "", "Check wiring");
  }
}

void loop() {
  heltec_loop();
  if (!radioReady) { delay(1000); return; }
  if (!rxFlag) { delay(2); return; }
  rxFlag = false;

  uint8_t buf[32];
  size_t len = radio.getPacketLength();
  int state = (len > 0 && len <= sizeof(buf)) ? radio.readData(buf, len) : -1;

  if (state == RADIOLIB_ERR_NONE) {
    float rssi = radio.getRSSI();
    float snr = radio.getSNR();

    bool valid = (len == 12) && (buf[0] == NETWORK_ID) &&
                 (xorSum(buf, 11) == buf[11]) && (buf[1] >= 1 && buf[1] <= 4);

    if (valid) {
      uint8_t node = buf[1];
      uint16_t seq = ((uint16_t)buf[2] << 8) | buf[3];
      int16_t temp10 = (int16_t)(((uint16_t)buf[4] << 8) | buf[5]);
      uint16_t hum10 = ((uint16_t)buf[6] << 8) | buf[7];
      uint16_t battMv = ((uint16_t)buf[8] << 8) | buf[9];
      uint8_t flags = buf[10];

      sendAck(node, seq);

      // One line for the Pi: DATA,node,seq,temp,hum,battery_mV,flags,rssi,snr
      Serial.printf("DATA,NODE %u,%u,%.1f,%.1f,%u,%u,%.0f,%.1f\n",
                    node, seq, temp10 / 10.0, hum10 / 10.0,
                    battMv, flags, rssi, snr);

      char l1[30], l2[30], l3[30];
      snprintf(l1, sizeof(l1), "Node %u  Seq %u", node, seq);
      if (flags & 0x01) snprintf(l2, sizeof(l2), "Sensor fault");
      else snprintf(l2, sizeof(l2), "%.1f C  %.1f %%", temp10 / 10.0, hum10 / 10.0);
      snprintf(l3, sizeof(l3), "RSSI %.0f SNR %.1f", rssi, snr);
      showOLED(l1, l2, l3, "ACK sent");
    } else {
      Serial.println("INFO,ignored packet (wrong network ID, length or checksum)");
    }
  } else {
    Serial.printf("INFO,receive error %d\n", state);
  }

  rxFlag = false;               // clear any flag raised by the ACK transmission
  radio.startReceive();
}