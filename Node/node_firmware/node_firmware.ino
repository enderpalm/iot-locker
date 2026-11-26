// Anti-Fanum Tax Vault - ESP32-S3 sensor node firmware
//
// Implements the ESP32 side of protocol.md section 3: UART, COBS framing,
// CRC-16/CCITT-FALSE, the reliable-frame layer, and the rules the node has to
// enforce on its own (interlock, unlock window, relock, the three alerts).
//
// The node owns:  4 servo latches, 4 reed switches, 2 HX711 load cells,
//                 2 per-slot LEDs.
// The Pi owns:    camera, PIR, BH1750, MPU6050 IMU, LED matrix, face AI.
//
// Wiring is in setup.md, step by step. The short version:
//
//   function               ESP32-S3 pin      goes to
//   ---------------------------------------------------------------------
//   UART2 TX                GPIO 1            Pi GPIO 15 (Pi RX)
//   UART2 RX                GPIO 2            Pi GPIO 14 (Pi TX)
//   HX711 slot 0  DT/SCK    GPIO 4 / 5        HX711 #1 DT / SCK
//   HX711 slot 1  DT/SCK    GPIO 6 / 7        HX711 #2 DT / SCK
//   reed c1_out             GPIO 10           reed module 1 DO
//   reed c1_in              GPIO 11           reed module 2 DO
//   reed c2_out             GPIO 12           reed module 3 DO
//   reed c2_in              GPIO 13           reed module 4 DO
//   servo c1_out            GPIO 15           servo 1 signal (orange)
//   servo c1_in             GPIO 16           servo 2 signal (orange)
//   servo c2_out            GPIO 17           servo 3 signal (orange)
//   servo c2_in             GPIO 18           servo 4 signal (orange)
//   LED slot 0              GPIO 40           slot 1 indicator LED + resistor
//   LED slot 1              GPIO 41           slot 2 indicator LED + resistor
//
// UART0 is left alone: it carries flashing and the debug log. The link to the
// Pi is UART2 on its own pins, so you can watch the log while the protocol runs.
//
// BEFORE FIRST POWER-UP: fill in DOOR and SLOT below with the numbers your
// bench tests produced, and take the bolt arms off until the angles are right.
// The servos are driven to "locked" the moment setup() finishes.
//
// Debug log goes out of UART0 at 115200. Protocol bytes never appear there.

#include <Arduino.h>
#include <Preferences.h>
#include <esp_system.h>

// Declared before the first function definition: Arduino IDE injects its
// generated prototypes there, and a type used in a signature must be known.
struct DoorCfg;
struct DoorState;
struct SlotCfg;
struct SlotState;
struct TxFrame;

// ============================================================ configuration =
// ---- firmware version, reported in HELLO ----
static const uint8_t FW_MAJOR = 0, FW_MINOR = 1, FW_PATCH = 0;
static const uint8_t PROTO_VERSION = 1;   // protocol.md section 3.4

// ---- pins ----
static const int PIN_UART_TX = 1;
static const int PIN_UART_RX = 2;
static const uint8_t PIN_LED_SLOT[2] = {40, 41};

// ---- timings, all from protocol.md section 6 ----
static const uint32_t STATE_PERIOD_MS = 100;    // STATE at 10 Hz
static const uint32_t REED_DEBOUNCE_MS = 50;
static const uint32_t DOOR_OPEN_ALERT_MS = 120000UL;
static const uint32_t ACK_TIMEOUT_MS = 100;
static const uint8_t ACK_MAX_TRIES = 5;
static const uint32_t DEFAULT_TTL_S = 60;
static const uint32_t SERVO_SETTLE_MS = 400;    // how long we power a servo per move
static const uint32_t LOADCELL_STALE_MS = 1000; // no sample for this long = fault

// ---- servo pulse range ----
static const uint32_t SERVO_HZ = 50;
static const uint8_t SERVO_BITS = 14;   // ESP32-S3 LEDC maximum; 16 makes ledcSetup fail silently
static const uint32_t SERVO_PERIOD_US = 1000000UL / SERVO_HZ;
static const uint32_t SERVO_MIN_US = 544, SERVO_MAX_US = 2400;

// ---- per-door configuration -------------------------------------------------
// Door indexes are fixed by the protocol: 0 c1_out, 1 c1_in, 2 c2_out, 3 c2_in.
// slot 0 owns doors 0 and 1, slot 1 owns doors 2 and 3.
struct DoorCfg {
  const char *name;
  uint8_t reedPin;
  uint8_t servoPin;
  uint8_t servoCh;        // LEDC channel, only used on ESP32 core 2.x
  uint8_t slot;
  bool reedActiveLow;     // true: DO low == magnet near == door closed
  int unlockedDeg;        // <<< REPLACE with the values servo_test printed
  int lockedDeg;          // <<<
};

// ponytail: unlockedDeg/lockedDeg are placeholders, the same 20/110 for all
// four doors. Each latch needs its own pair, read off tools/servo_test with the
// arm fitted ('p' prints each latch's pair as its last two numbers; see
// wiring.md section 5). Flashing as-is will stall a servo against
// its end stop. reedActiveLow is also unverified for doors 1-3; tools/reed_test
// 'c' calibrates it.
static DoorCfg DOOR[4] = {
    //  name      reed servo ch slot  reedActiveLow  unlocked locked
    {"c1_out", 10, 15, 0, 0, true, 20, 110},
    {"c1_in", 11, 16, 1, 0, true, 20, 110},
    {"c2_out", 12, 17, 2, 1, true, 20, 110},
    {"c2_in", 13, 18, 3, 1, true, 20, 110},
};
static const uint8_t NDOOR = 4;

// ---- per-slot load cell calibration ----------------------------------------
// From the bench test: 't' gives tare, 'k<grams>' gives countsPerGram.
struct SlotCfg {
  uint8_t dtPin, sckPin;
  int32_t tare;
  float countsPerGram;    // 0 disables the slot and raises its fault bit
};

// ponytail: slot 1 has no calibration yet, so countsPerGram stays 0, the slot
// reports its fault bit in STATE and the Pi leaves it out of weight_g
// (protocol.md section 3.4). Calibrate it with tools/sensor_test and fill the
// pair in. Slot 0 is a measured 5 kg cell.
static SlotCfg SLOT[2] = {
    {4, 5, -85310L, 938.029f},   // slot 0, measured 2026-11-24
    {6, 7, 0L, 0.0f},            // slot 1, not calibrated yet
};
static const uint8_t NSLOT = 2;

// ================================================================ frame types
static const uint8_t T_LINK_ACK = 0x00;
static const uint8_t T_HELLO = 0x01;
static const uint8_t T_STATE = 0x02;
static const uint8_t T_DOOR = 0x03;
static const uint8_t T_RESULT = 0x04;
static const uint8_t T_ALERT = 0x05;
static const uint8_t T_CMD = 0x81;
static const uint8_t T_LED = 0x82;
static const uint8_t T_TARE = 0x83;
static const uint8_t T_SYNC = 0x84;
static const uint8_t T_SERVO = 0x85;

// RESULT codes
static const uint8_t RC_OK = 0, RC_INTERLOCK = 1, RC_DOOR_OPEN = 2,
                     RC_FAULT = 3, RC_BAD_REQUEST = 4;
// ALERT codes
static const uint8_t AL_FORCED_DOOR = 1, AL_DOOR_LEFT_OPEN = 2,
                     AL_INTERLOCK_FAULT = 3;
static const uint8_t ALERT_NO_DOOR = 0xFF;

static bool isRType(uint8_t t) {
  return t == T_HELLO || t == T_DOOR || t == T_RESULT || t == T_ALERT ||
         t == T_CMD || t == T_LED || t == T_TARE || t == T_SYNC || t == T_SERVO;
}

static int payloadLenFor(uint8_t t) {
  switch (t) {
    case T_LINK_ACK: return 1;
    case T_HELLO:    return 5;
    case T_STATE:    return 7;
    case T_DOOR:     return 2;
    case T_RESULT:   return 4;
    case T_ALERT:    return 2;
    case T_CMD:      return 3;
    case T_LED:      return 3;
    case T_TARE:     return 1;
    case T_SYNC:     return 0;
    case T_SERVO:    return 3;
    default:         return -1;
  }
}

// ========================================================== CRC-16 and COBS =
// CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, no final XOR.
// Python's binascii.crc_hqx(data, 0xFFFF), which is what the Pi uses.
static uint16_t crc16Ccitt(const uint8_t *d, size_t n) {
  uint16_t crc = 0xFFFF;
  for (size_t i = 0; i < n; i++) {
    crc ^= (uint16_t)d[i] << 8;
    for (uint8_t b = 0; b < 8; b++)
      crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
  }
  return crc;
}

// Consistent Overhead Byte Stuffing. Returns the encoded length, or 0 if the
// output buffer is too small. The caller appends the 0x00 terminator.
static size_t cobsEncode(const uint8_t *src, size_t n, uint8_t *dst, size_t cap) {
  if (cap < n + 2) return 0;
  size_t codeIdx = 0, w = 1;
  uint8_t code = 1;
  for (size_t i = 0; i < n; i++) {
    if (src[i] == 0) {
      dst[codeIdx] = code;
      codeIdx = w++;
      code = 1;
    } else {
      dst[w++] = src[i];
      if (++code == 0xFF) {
        dst[codeIdx] = code;
        codeIdx = w++;
        code = 1;
      }
    }
  }
  dst[codeIdx] = code;
  return w;
}

static size_t cobsDecode(const uint8_t *src, size_t n, uint8_t *dst, size_t cap) {
  size_t r = 0, w = 0;
  while (r < n) {
    const uint8_t code = src[r++];
    if (code == 0) return 0;
    for (uint8_t i = 1; i < code; i++) {
      if (r >= n || w >= cap) return 0;
      dst[w++] = src[r++];
    }
    if (code != 0xFF && r < n) {
      if (w >= cap) return 0;
      dst[w++] = 0;
    }
  }
  return w;
}

// ============================================================== the UART link
static HardwareSerial &Link = Serial1;   // UART1 peripheral, own pins, not UART0

static const size_t MAX_PAYLOAD = 8;
static const size_t MAX_BODY = 2 + MAX_PAYLOAD + 2;   // type seq payload crc
static const size_t MAX_WIRE = MAX_BODY + 4;

struct TxFrame {
  uint8_t type;
  uint8_t seq;
  uint8_t len;
  uint8_t payload[MAX_PAYLOAD];
  uint8_t tries;
  uint32_t lastSendMs;
};

static const uint8_t TXQ_CAP = 16;        // protocol.md: at least 16
static TxFrame txq[TXQ_CAP];
static uint8_t txHead = 0, txCount = 0;
static uint8_t txSeq = 0;                 // last seq used, 1..255
static bool linkDown = true;
static uint32_t rxBadFrames = 0;

static uint8_t lastRxSeq = 0;             // duplicate suppression
static bool haveLastRxSeq = false;

static uint8_t rxWire[MAX_WIRE * 2];
static size_t rxLen = 0;
static bool rxOverflow = false;

static uint8_t nextSeq() {
  txSeq = (uint8_t)(txSeq >= 255 ? 1 : txSeq + 1);
  if (txSeq == 0) txSeq = 1;
  return txSeq;
}

static void writeFrame(uint8_t type, uint8_t seq, const uint8_t *payload, uint8_t len) {
  uint8_t body[MAX_BODY];
  body[0] = type;
  body[1] = seq;
  for (uint8_t i = 0; i < len; i++) body[2 + i] = payload[i];
  const uint16_t crc = crc16Ccitt(body, (size_t)(2 + len));
  body[2 + len] = (uint8_t)(crc & 0xFF);          // little-endian
  body[3 + len] = (uint8_t)(crc >> 8);

  uint8_t wire[MAX_WIRE];
  const size_t w = cobsEncode(body, (size_t)(4 + len), wire, sizeof(wire));
  if (!w) return;
  Link.write(wire, w);
  Link.write((uint8_t)0x00);
}

// U frames go out immediately and are never retried; their seq is always 0.
static void sendU(uint8_t type, const uint8_t *payload, uint8_t len) {
  writeFrame(type, 0, payload, len);
}

// R frames queue up. One is in flight at a time so events keep their order.
static bool queueR(uint8_t type, const uint8_t *payload, uint8_t len) {
  if (txCount >= TXQ_CAP || len > MAX_PAYLOAD) return false;
  TxFrame &f = txq[(txHead + txCount) % TXQ_CAP];
  f.type = type;
  f.seq = nextSeq();
  f.len = len;
  for (uint8_t i = 0; i < len; i++) f.payload[i] = payload[i];
  f.tries = 0;
  f.lastSendMs = 0;
  txCount++;
  return true;
}

static void txPump() {
  if (!txCount) return;
  TxFrame &f = txq[txHead];
  const uint32_t now = millis();
  if (f.tries == 0) {
    writeFrame(f.type, f.seq, f.payload, f.len);
    f.tries = 1;
    f.lastSendMs = now;
    return;
  }
  if (now - f.lastSendMs < ACK_TIMEOUT_MS) return;
  if (f.tries >= ACK_MAX_TRIES) {
    // Give up on this one, keep the queue, and treat the link as down. It
    // starts moving again as soon as any valid frame arrives from the Pi.
    if (!linkDown) {
      linkDown = true;
      Serial.printf("[link] down: no LINK_ACK for type 0x%02X seq %u\n", f.type, f.seq);
    }
    return;
  }
  writeFrame(f.type, f.seq, f.payload, f.len);
  f.tries++;
  f.lastSendMs = now;
}

static void onLinkAck(uint8_t ackedSeq) {
  if (!txCount) return;
  if (txq[txHead].seq != ackedSeq) return;
  txHead = (uint8_t)((txHead + 1) % TXQ_CAP);
  txCount--;
}

// ======================================================= hardware: the doors
struct DoorState {
  int rawLevel = -1;
  bool closed = false;          // debounced
  bool known = false;
  uint32_t lastEdgeMs = 0;
  bool locked = true;           // latch position we commanded
  uint32_t unlockDeadlineMs = 0;  // 0 = no unlock window running
  bool openedSinceUnlock = false;
  uint32_t openSinceMs = 0;     // 0 = closed
  bool openAlertSent = false;
  uint32_t servoOffAtMs = 0;    // 0 = servo not powered
};
static DoorState ds[4];

struct SlotState {
  int32_t ring[8] = {0};
  uint8_t ringN = 0, ringI = 0;
  uint32_t lastSampleMs = 0;
  bool fault = true;            // until the first good sample
  int16_t grams = 0;
  bool ledForced = false;
  uint8_t ledPattern = 0;       // 0 off, 1 on, 2 slow blink, 3 fast blink
  uint32_t ledUntilMs = 0;      // 0 with ledForced = until the next latch change
};
static SlotState ss[2];

// ---- servo ----
static uint32_t usToDuty(uint32_t us) {
  return (uint32_t)(((uint64_t)us * ((1UL << SERVO_BITS) - 1UL)) / SERVO_PERIOD_US);
}

static uint32_t angleToUs(int deg) {
  if (deg < 0) deg = 0;
  if (deg > 180) deg = 180;
  return SERVO_MIN_US + ((SERVO_MAX_US - SERVO_MIN_US) * (uint32_t)deg) / 180UL;
}

static void servoAttach(const DoorCfg &d) {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(d.servoPin, SERVO_HZ, SERVO_BITS);
#else
  ledcSetup(d.servoCh, SERVO_HZ, SERVO_BITS);
  ledcAttachPin(d.servoPin, d.servoCh);
#endif
}

static void servoWrite(const DoorCfg &d, int deg) {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(d.servoPin, usToDuty(angleToUs(deg)));
#else
  ledcWrite(d.servoCh, usToDuty(angleToUs(deg)));
#endif
}

static void servoRelease(const DoorCfg &d) {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcDetach(d.servoPin);
#else
  ledcDetachPin(d.servoPin);
#endif
  pinMode(d.servoPin, INPUT);
}

// Power the servo only while it moves. A latch that is holding position draws
// nothing, stays cool, and cannot buzz - and a parked SG90 has enough friction
// in its gear train to hold a bolt arm.
static void driveLatch(uint8_t i, bool lock) {
  servoAttach(DOOR[i]);
  servoWrite(DOOR[i], lock ? DOOR[i].lockedDeg : DOOR[i].unlockedDeg);
  ds[i].servoOffAtMs = millis() + SERVO_SETTLE_MS;
  ds[i].locked = lock;
}

static void servoTick() {
  const uint32_t now = millis();
  for (uint8_t i = 0; i < NDOOR; i++) {
    if (ds[i].servoOffAtMs && (int32_t)(now - ds[i].servoOffAtMs) >= 0) {
      servoRelease(DOOR[i]);
      ds[i].servoOffAtMs = 0;
    }
  }
}

// ---- HX711, non-blocking ----
static bool hxReady(const SlotCfg &c) { return digitalRead(c.dtPin) == LOW; }

static int32_t hxClockOut(const SlotCfg &c) {
  uint32_t v = 0;
  noInterrupts();
  for (uint8_t i = 0; i < 24; i++) {
    digitalWrite(c.sckPin, HIGH);
    delayMicroseconds(1);
    v = (v << 1) | (digitalRead(c.dtPin) == HIGH ? 1u : 0u);
    digitalWrite(c.sckPin, LOW);
    delayMicroseconds(1);
  }
  digitalWrite(c.sckPin, HIGH);   // 25th pulse: channel A, gain 128
  delayMicroseconds(1);
  digitalWrite(c.sckPin, LOW);
  interrupts();
  if (v & 0x800000UL) v |= 0xFF000000UL;
  return (int32_t)v;
}

static int32_t hxAverage(const SlotState &s) {
  if (!s.ringN) return 0;
  int64_t sum = 0;
  for (uint8_t i = 0; i < s.ringN; i++) sum += s.ring[i];
  return (int32_t)(sum / s.ringN);
}

static void loadCellTick() {
  const uint32_t now = millis();
  for (uint8_t k = 0; k < NSLOT; k++) {
    SlotCfg &c = SLOT[k];
    SlotState &s = ss[k];
    if (hxReady(c)) {
      const int32_t v = hxClockOut(c);
      s.ring[s.ringI] = v;
      s.ringI = (uint8_t)((s.ringI + 1) % 8);
      if (s.ringN < 8) s.ringN++;
      s.lastSampleMs = now;
    }
    const bool stale = !s.lastSampleMs || (now - s.lastSampleMs) > LOADCELL_STALE_MS;
    s.fault = stale || c.countsPerGram == 0.0f;
    if (!s.fault) {
      const float g = (float)(hxAverage(s) - c.tare) / c.countsPerGram;
      s.grams = (int16_t)constrain((long)lroundf(g), -32768L, 32767L);
    } else {
      s.grams = 0;
    }
  }
}

// ---- per-slot LED ----
static bool slotHasUnlocked(uint8_t slot) {
  for (uint8_t i = 0; i < NDOOR; i++)
    if (DOOR[i].slot == slot && !ds[i].locked) return true;
  return false;
}

static void ledTick() {
  const uint32_t now = millis();
  for (uint8_t k = 0; k < NSLOT; k++) {
    SlotState &s = ss[k];
    if (s.ledForced && s.ledUntilMs && (int32_t)(now - s.ledUntilMs) >= 0)
      s.ledForced = false;
    uint8_t pattern = s.ledForced ? s.ledPattern : (slotHasUnlocked(k) ? 1 : 0);
    bool on = false;
    switch (pattern) {
      case 1: on = true; break;
      case 2: on = ((now / 500) & 1) != 0; break;    // 1 Hz
      case 3: on = ((now / 125) & 1) != 0; break;    // 4 Hz
      default: on = false; break;
    }
    digitalWrite(PIN_LED_SLOT[k], on ? HIGH : LOW);
  }
}

static void ledLatchChanged() {
  // An LED override with hold_s 0 lasts until the next latch change.
  for (uint8_t k = 0; k < NSLOT; k++)
    if (ss[k].ledForced && ss[k].ledUntilMs == 0) ss[k].ledForced = false;
}

// ========================================================== outgoing frames =
static void sendHello() {
  const uint8_t p[5] = {PROTO_VERSION, FW_MAJOR, FW_MINOR, FW_PATCH,
                        (uint8_t)esp_reset_reason()};
  queueR(T_HELLO, p, 5);
}

static void sendState() {
  uint8_t closed = 0, locked = 0, faults = 0;
  for (uint8_t i = 0; i < NDOOR; i++) {
    if (ds[i].closed) closed |= (uint8_t)(1u << i);
    if (ds[i].locked) locked |= (uint8_t)(1u << i);
  }
  if (ss[0].fault) faults |= 0x01;
  if (ss[1].fault) faults |= 0x02;
  // ponytail: bit 2 is the servo fault and is never set. An SG90 reports no
  // position, so a latch that failed to move looks fine from here, and RESULT
  // code 3 (fault) can never be sent either. Wire a limit switch per latch if
  // the demo needs real detection.

  uint8_t p[7];
  const int16_t w1 = ss[0].grams, w2 = ss[1].grams;
  p[0] = (uint8_t)(w1 & 0xFF);
  p[1] = (uint8_t)((uint16_t)w1 >> 8);
  p[2] = (uint8_t)(w2 & 0xFF);
  p[3] = (uint8_t)((uint16_t)w2 >> 8);
  p[4] = closed;
  p[5] = locked;
  p[6] = faults;
  sendU(T_STATE, p, 7);
}

static void sendDoor(uint8_t idx, bool closed) {
  const uint8_t p[2] = {idx, (uint8_t)(closed ? 1 : 0)};
  queueR(T_DOOR, p, 2);
}

static void sendResult(uint8_t cmdSeq, uint8_t idx, bool locked, uint8_t code) {
  const uint8_t p[4] = {cmdSeq, idx, (uint8_t)(locked ? 1 : 0), code};
  queueR(T_RESULT, p, 4);
}

static void sendAlert(uint8_t alert, uint8_t idx) {
  const uint8_t p[2] = {alert, idx};
  queueR(T_ALERT, p, 2);
}

// ============================================= rules the node enforces alone
// protocol.md 3.5: unlock only when both doors of the slot are closed and the
// other latch is locked.
static int8_t partnerOf(uint8_t i) {
  for (uint8_t j = 0; j < NDOOR; j++)
    if (j != i && DOOR[j].slot == DOOR[i].slot) return (int8_t)j;
  return -1;
}

static uint8_t checkUnlockAllowed(uint8_t i) {
  if (!ds[i].closed) return RC_DOOR_OPEN;
  const int8_t p = partnerOf(i);
  if (p >= 0) {
    if (!ds[p].closed) return RC_INTERLOCK;
    if (!ds[p].locked) return RC_INTERLOCK;
  }
  return RC_OK;
}

static void doUnlock(uint8_t i, uint8_t cmdSeq, uint32_t ttlS) {
  const uint8_t code = checkUnlockAllowed(i);
  if (code != RC_OK) {
    sendResult(cmdSeq, i, ds[i].locked, code);
    return;
  }
  if (ttlS == 0) ttlS = DEFAULT_TTL_S;
  driveLatch(i, false);
  ds[i].unlockDeadlineMs = millis() + ttlS * 1000UL;
  ds[i].openedSinceUnlock = false;
  ledLatchChanged();
  sendResult(cmdSeq, i, false, RC_OK);
  Serial.printf("[latch] %s unlocked, ttl %lus\n", DOOR[i].name, (unsigned long)ttlS);
}

static void doLock(uint8_t i, uint8_t cmdSeq) {
  driveLatch(i, true);
  ds[i].unlockDeadlineMs = 0;
  ds[i].openedSinceUnlock = false;
  ledLatchChanged();
  sendResult(cmdSeq, i, true, RC_OK);
  Serial.printf("[latch] %s locked\n", DOOR[i].name);
}

// Relock by ourselves: after ttl if the door was never opened, or as soon as
// it closes again after being opened. Reported with cmd_seq 0.
static void unlockWindowTick() {
  const uint32_t now = millis();
  for (uint8_t i = 0; i < NDOOR; i++) {
    if (ds[i].locked || !ds[i].unlockDeadlineMs) continue;
    bool relock = false;
    if (ds[i].openedSinceUnlock && ds[i].closed) relock = true;
    else if (!ds[i].openedSinceUnlock && (int32_t)(now - ds[i].unlockDeadlineMs) >= 0) relock = true;
    if (!relock) continue;
    driveLatch(i, true);
    ds[i].unlockDeadlineMs = 0;
    ds[i].openedSinceUnlock = false;
    ledLatchChanged();
    sendResult(0, i, true, RC_OK);
    Serial.printf("[latch] %s relocked by itself\n", DOOR[i].name);
  }
}

static void reedTick() {
  const uint32_t now = millis();
  for (uint8_t i = 0; i < NDOOR; i++) {
    const int raw = digitalRead(DOOR[i].reedPin);
    DoorState &s = ds[i];
    if (raw != s.rawLevel) {
      s.rawLevel = raw;
      s.lastEdgeMs = now;
      continue;
    }
    if (now - s.lastEdgeMs < REED_DEBOUNCE_MS) continue;

    const bool closed = DOOR[i].reedActiveLow ? (raw == LOW) : (raw == HIGH);
    if (s.known && closed == s.closed) continue;

    const bool first = !s.known;
    s.closed = closed;
    s.known = true;
    if (first) { if (!closed) s.openSinceMs = now; continue; }

    sendDoor(i, closed);
    Serial.printf("[door] %s %s\n", DOOR[i].name, closed ? "closed" : "open");

    if (!closed) {
      s.openSinceMs = now;
      s.openAlertSent = false;
      if (s.locked) {
        sendAlert(AL_FORCED_DOOR, i);
        Serial.printf("[alert] forced_door %s\n", DOOR[i].name);
      } else {
        s.openedSinceUnlock = true;
      }
      const int8_t p = partnerOf(i);
      if (p >= 0 && ds[p].known && !ds[p].closed) {
        sendAlert(AL_INTERLOCK_FAULT, i);   // the door that opened last
        Serial.printf("[alert] interlock_fault %s\n", DOOR[i].name);
      }
    } else {
      s.openSinceMs = 0;
      s.openAlertSent = false;
    }
  }
}

static void doorLeftOpenTick() {
  const uint32_t now = millis();
  for (uint8_t i = 0; i < NDOOR; i++) {
    DoorState &s = ds[i];
    if (s.closed || !s.openSinceMs || s.openAlertSent) continue;
    if (now - s.openSinceMs < DOOR_OPEN_ALERT_MS) continue;
    s.openAlertSent = true;
    sendAlert(AL_DOOR_LEFT_OPEN, i);
    Serial.printf("[alert] door_left_open %s\n", DOOR[i].name);
  }
}

// ========================================================== incoming frames =
static void handleCmd(uint8_t seq, const uint8_t *p) {
  const uint8_t op = p[0], door = p[1], ttl = p[2];
  if (door >= NDOOR || op > 1) {
    sendResult(seq, door < NDOOR ? door : 0, true, RC_BAD_REQUEST);
    return;
  }
  if (op == 1) doUnlock(door, seq, ttl);
  else doLock(door, seq);
}

static void handleLed(const uint8_t *p) {
  const uint8_t slot = p[0], pattern = p[1], hold = p[2];
  if (slot >= NSLOT || pattern > 3) return;
  ss[slot].ledForced = true;
  ss[slot].ledPattern = pattern;
  ss[slot].ledUntilMs = hold ? (millis() + (uint32_t)hold * 1000UL) : 0;
}

static void handleTare(const uint8_t *p) {
  const uint8_t slot = p[0];
  if (slot >= NSLOT) return;
  // protocol.md: ignored unless both doors of the slot are closed.
  for (uint8_t i = 0; i < NDOOR; i++)
    if (DOOR[i].slot == slot && !ds[i].closed) {
      Serial.printf("[tare] slot %u ignored, a door is open\n", slot);
      return;
    }
  if (!ss[slot].ringN) return;
  SLOT[slot].tare = hxAverage(ss[slot]);
  Serial.printf("[tare] slot %u = %ld\n", slot, (long)SLOT[slot].tare);
}

// Live servo angle tuning & NVS persistence (protocol.md §3.4 SERVO 0x85):
// op 0 = preview angle, op 1 = save unlockedDeg, op 2 = save lockedDeg.
static void loadServoAngles() {
  Preferences prefs;
  if (!prefs.begin("vault", true)) return;
  for (uint8_t i = 0; i < NDOOR; i++) {
    char ku[3] = {'u', (char)('0' + i), '\0'};
    char kl[3] = {'l', (char)('0' + i), '\0'};
    if (prefs.isKey(ku)) {
      const uint8_t v = prefs.getUChar(ku, (uint8_t)DOOR[i].unlockedDeg);
      if (v <= 180) DOOR[i].unlockedDeg = v;
    }
    if (prefs.isKey(kl)) {
      const uint8_t v = prefs.getUChar(kl, (uint8_t)DOOR[i].lockedDeg);
      if (v <= 180) DOOR[i].lockedDeg = v;
    }
    Serial.printf("  servo %s: unlocked=%d locked=%d\n",
                  DOOR[i].name, DOOR[i].unlockedDeg, DOOR[i].lockedDeg);
  }
  prefs.end();
}

static void handleServo(const uint8_t *p) {
  const uint8_t door = p[0], op = p[1], deg = p[2];
  if (door >= NDOOR || op > 2 || deg > 180) return;
  servoAttach(DOOR[door]);
  servoWrite(DOOR[door], deg);
  ds[door].servoOffAtMs = millis() + SERVO_SETTLE_MS;
  if (op == 1 || op == 2) {
    if (op == 1) DOOR[door].unlockedDeg = deg;
    else DOOR[door].lockedDeg = deg;
    Preferences prefs;
    if (prefs.begin("vault", false)) {
      char key[3] = {(char)(op == 1 ? 'u' : 'l'), (char)('0' + door), '\0'};
      prefs.putUChar(key, deg);
      prefs.end();
    }
    Serial.printf("[servo] %s saved %s=%u deg\n", DOOR[door].name,
                  op == 1 ? "unlocked" : "locked", deg);
  } else {
    Serial.printf("[servo] %s preview=%u deg\n", DOOR[door].name, deg);
  }
}

static void handleFrame(uint8_t type, uint8_t seq, const uint8_t *payload, uint8_t len) {
  (void)len;
  if (type == T_LINK_ACK) {
    onLinkAck(payload[0]);
    return;
  }

  if (isRType(type)) {
    writeFrame(T_LINK_ACK, 0, &seq, 1);   // ack before acting, always
    // SYNC is acted on even when its seq repeats: the Pi restarted and counts
    // from 1 again, so our duplicate memory has to reset.
    if (type != T_SYNC && haveLastRxSeq && seq == lastRxSeq) return;
    lastRxSeq = seq;
    haveLastRxSeq = true;
  }

  switch (type) {
    case T_CMD:   handleCmd(seq, payload); break;
    case T_LED:   handleLed(payload); break;
    case T_TARE:  handleTare(payload); break;
    case T_SERVO: handleServo(payload); break;
    case T_SYNC:
      haveLastRxSeq = false;     // the Pi restarted
      sendHello();
      Serial.println("[link] SYNC from Pi, answering HELLO");
      break;
    default: break;              // unknown R types are acked and ignored
  }
}

static void rxPump() {
  while (Link.available()) {
    const uint8_t b = (uint8_t)Link.read();
    if (b != 0x00) {
      if (rxLen < sizeof(rxWire)) rxWire[rxLen++] = b;
      else rxOverflow = true;
      continue;
    }
    // frame boundary
    const size_t n = rxLen;
    const bool bad = rxOverflow;
    rxLen = 0;
    rxOverflow = false;
    if (bad || n < 5) { if (n) rxBadFrames++; continue; }

    uint8_t body[MAX_BODY + 8];
    const size_t m = cobsDecode(rxWire, n, body, sizeof(body));
    if (m < 4) { rxBadFrames++; continue; }

    const uint16_t want = (uint16_t)body[m - 2] | ((uint16_t)body[m - 1] << 8);
    if (crc16Ccitt(body, m - 2) != want) { rxBadFrames++; continue; }

    const uint8_t type = body[0], seq = body[1];
    const uint8_t len = (uint8_t)(m - 4);
    const int want_len = payloadLenFor(type);
    if (want_len < 0 || (uint8_t)want_len != len) { rxBadFrames++; continue; }
    if (isRType(type) && seq == 0) { rxBadFrames++; continue; }

    if (linkDown) {
      linkDown = false;
      Serial.println("[link] up");
      if (txCount) txq[txHead].tries = 0;   // resume the stalled queue
    }
    handleFrame(type, seq, body + 2, len);
  }
}

// ================================================================= self test =
// Checks the codec against the exact vectors printed in protocol.md 3.2. If
// this fails, nothing else is worth debugging.
static bool selfTest() {
  bool ok = true;

  const uint8_t check[9] = {'1', '2', '3', '4', '5', '6', '7', '8', '9'};
  const uint16_t c = crc16Ccitt(check, 9);
  Serial.printf("  CRC-16 of \"123456789\" = 0x%04X  expected 0x29B1  %s\n", c,
                c == 0x29B1 ? "OK" : "FAIL");
  ok = ok && (c == 0x29B1);

  // CMD seq 7: unlock c1_out, ttl 60 -> wire 04 81 07 01 04 3c 4f 08 00
  {
    const uint8_t body[7] = {0x81, 0x07, 0x01, 0x00, 0x3C, 0x4F, 0x08};
    const uint8_t want[8] = {0x04, 0x81, 0x07, 0x01, 0x04, 0x3C, 0x4F, 0x08};
    uint8_t got[16];
    const size_t n = cobsEncode(body, 7, got, sizeof(got));
    bool same = (n == 8);
    for (size_t i = 0; same && i < n; i++) same = got[i] == want[i];
    Serial.printf("  COBS CMD example                              %s\n", same ? "OK" : "FAIL");
    ok = ok && same;

    uint8_t back[16];
    const size_t m = cobsDecode(want, 8, back, sizeof(back));
    bool rt = (m == 7);
    for (size_t i = 0; rt && i < m; i++) rt = back[i] == body[i];
    Serial.printf("  COBS CMD round trip                           %s\n", rt ? "OK" : "FAIL");
    ok = ok && rt;
  }

  // STATE: 850 g and 0 g, all closed and locked
  {
    const uint8_t body[11] = {0x02, 0x00, 0x52, 0x03, 0x00, 0x00,
                              0x0F, 0x0F, 0x00, 0x8E, 0xA6};
    const uint8_t want[12] = {0x02, 0x02, 0x03, 0x52, 0x03, 0x01,
                              0x03, 0x0F, 0x0F, 0x03, 0x8E, 0xA6};
    uint8_t got[24];
    const size_t n = cobsEncode(body, 11, got, sizeof(got));
    bool same = (n == 12);
    for (size_t i = 0; same && i < n; i++) same = got[i] == want[i];
    Serial.printf("  COBS STATE example                            %s\n", same ? "OK" : "FAIL");
    ok = ok && same;

    const uint16_t sc = crc16Ccitt(body, 9);
    const bool crcok = sc == 0xA68E;
    Serial.printf("  STATE CRC = 0x%04X  expected 0xA68E           %s\n", sc,
                  crcok ? "OK" : "FAIL");
    ok = ok && crcok;
  }
  return ok;
}

// ================================================================= lifecycle =
static uint32_t lastStateMs = 0;

void setup() {
  Serial.begin(115200);                       // UART0: debug log only
  const uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 2000) delay(10);
  delay(100);

  Serial.println();
  Serial.println("=====================================================");
  Serial.printf(" Anti-Fanum Tax Vault node  fw %u.%u.%u  proto %u\n", FW_MAJOR,
                FW_MINOR, FW_PATCH, PROTO_VERSION);
  Serial.println("=====================================================");
  Serial.println(" codec self test (protocol.md 3.2 vectors)");
  const bool ok = selfTest();
  Serial.println(ok ? " self test PASSED" : " SELF TEST FAILED - fix the codec before wiring the Pi");

  for (uint8_t i = 0; i < NDOOR; i++) pinMode(DOOR[i].reedPin, INPUT_PULLUP);
  for (uint8_t k = 0; k < NSLOT; k++) {
    pinMode(SLOT[k].dtPin, INPUT_PULLUP);
    pinMode(SLOT[k].sckPin, OUTPUT);
    digitalWrite(SLOT[k].sckPin, LOW);
    pinMode(PIN_LED_SLOT[k], OUTPUT);
    digitalWrite(PIN_LED_SLOT[k], LOW);
  }

  // Load any NVS-memorized servo angles before locking latches on boot.
  loadServoAngles();

  // Boot locked, as protocol.md 3.5 requires. The Pi assumes this after HELLO.
  for (uint8_t i = 0; i < NDOOR; i++) driveLatch(i, true);

  Link.begin(115200, SERIAL_8N1, PIN_UART_RX, PIN_UART_TX);
  Serial.printf(" UART2 to Pi on TX %d / RX %d at 115200 8N1\n", PIN_UART_TX, PIN_UART_RX);

  sendHello();
  Serial.println(" HELLO queued, waiting for the Pi");
  Serial.println();
}

void loop() {
  rxPump();
  reedTick();
  loadCellTick();
  unlockWindowTick();
  doorLeftOpenTick();
  servoTick();
  ledTick();
  txPump();

  const uint32_t now = millis();
  if (now - lastStateMs >= STATE_PERIOD_MS) {
    lastStateMs = now;
    sendState();
  }
}
