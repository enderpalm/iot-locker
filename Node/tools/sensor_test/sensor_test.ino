// All-sensor bring-up test - The Anti-Fanum Tax Vault, ESP32-S3 sensor node
//
// Built for a half-wired bench. Every device is probed before it is used, a
// missing one is reported and then skipped, and nothing here blocks waiting for
// hardware that is not there. Plug something in mid-session and press 'd' to
// probe again.
//
// No external libraries. Wire.h and math.h ship with the ESP32 board package,
// and the HX711, MPU6050, BH1750 and PCA9685 are driven through their own
// registers, so this compiles as soon as the board package is installed.
//
// Arduino IDE settings
//   Board            : ESP32S3 Dev Module
//   USB CDC On Boot  : Enabled  if the cable goes into the socket marked USB
//                      Disabled if it goes into the one marked UART
//   Upload Speed     : 921600
//   Serial Monitor   : 115200 baud
//
//   Arduino IDE needs the folder and the sketch to share a name, so keep this
//   file at sensor_test/sensor_test.ino.
//
// Covered
//   reed switch x4   GPIO, LM393 modules        -> doors[]   in Gateway/node.py
//   HX711 x2         bit-banged                 -> weight_g  in Gateway/node.py
//   MPU6050          I2C 0x68                   -> tilt_deg, shake
//   PCA9685          I2C 0x40, detect only      -> locks[]   (no output driven)
//   BH1750           I2C 0x23 or 0x5C           normally on the Pi
//   PIR              GPIO                       normally on the Pi
//
// BH1750 and the PIR belong to the Gateway in the final build. They are here so
// they can be bench-checked on the ESP32 before the Pi is ready; leave them
// unwired and they simply report absent.
//
// Serial output is ASCII on purpose: Arduino IDE's monitor and most serial
// terminals mangle UTF-8. The Thai walkthrough lives in README.md.

#include <Arduino.h>
#include <Wire.h>
#include <math.h>

// These forward declarations are load-bearing, not tidiness. Arduino IDE
// generates a prototype for every function in a .ino and injects the whole set
// immediately above the file's FIRST function definition. Any type named in a
// signature must therefore be declared above that point, or the injected
// prototypes fail to compile with "error: 'Scale' does not name a type" -
// reported against the real definition's line, which is a misleading place to
// go looking. A declaration is enough here: a reference parameter does not need
// the complete type.
struct Door;
struct ReedChan;
struct Scale;
struct I2cDev;

// ---------------------------------------------------------------- pin map ----
// Same assignment as reed_test, plus the PIR. ESP32-S3 pins avoided on purpose:
// 0/45/46 strapping, 19/20 native USB, 26-32 flash, 33-37 octal PSRAM,
// 43/44 UART0, 48 on-board RGB LED.
static const uint8_t PIN_SDA = 8;
static const uint8_t PIN_SCL = 9;
static const uint8_t PIN_HX_L_DT = 4, PIN_HX_L_SCK = 5;
static const uint8_t PIN_HX_R_DT = 6, PIN_HX_R_SCK = 7;
static const uint8_t PIN_PIR = 21;

static const uint8_t ADDR_MPU = 0x68;
static const uint8_t ADDR_PCA = 0x40;
static const uint8_t ADDR_BH_LOW = 0x23, ADDR_BH_HIGH = 0x5C;

// ------------------------------------------------------------------ presence -
// presenceName() lives further down, next to the other helpers, so that no
// function is defined above the struct definitions. See the note by the
// includes for why that ordering matters in a .ino.
enum Presence : uint8_t { ABSENT = 0, PRESENT = 1, UNSURE = 2 };

// --------------------------------------------------------------------- reed --
struct Door {
  const char *tag;
  const char *mqtt;
  uint8_t pin;
  uint8_t cabinet;  // 0 = L (C1), 1 = R (C2)
};
static const Door DOORS[] = {
    {"FL", "c1_out", 10, 0},
    {"BL", "c1_in", 11, 0},
    {"FR", "c2_out", 12, 1},
    {"BR", "c2_in", 13, 1},
};
static constexpr size_t NDOOR = sizeof(DOORS) / sizeof(DOORS[0]);

struct ReedChan {
  int raw = -1;
  bool closed = false;
  bool seen = false;      // has this channel ever changed? proves it is wired
  bool activeLow = true;  // DO low == magnet near == door closed
  uint32_t lastEdgeMs = 0;
  uint32_t changes = 0;
};
static ReedChan reed[NDOOR];
static uint32_t reedDebounceMs = 8;

// ------------------------------------------------------------------- HX711 ---
// Constructors rather than default member initialisers: ESP32 core 2.x builds
// with gnu++11, where a struct carrying default member initialisers is no
// longer an aggregate and cannot be brace-initialised.
struct Scale {
  const char *tag;
  uint8_t dt, sck;
  Presence present;
  const char *why;
  int32_t raw;
  int32_t tare;
  float countsPerGram;  // 0 = uncalibrated, report raw counts only
  int32_t ring[8];
  uint8_t ringN, ringI;
  uint32_t reads;
  uint32_t lastReadMs;

  Scale(const char *t, uint8_t dtPin, uint8_t sckPin)
      : tag(t), dt(dtPin), sck(sckPin), present(UNSURE), why("not probed"),
        raw(0), tare(0), countsPerGram(0.0f), ring(), ringN(0), ringI(0),
        reads(0), lastReadMs(0) {}
};
static Scale scales[2] = {Scale("L", PIN_HX_L_DT, PIN_HX_L_SCK),
                          Scale("R", PIN_HX_R_DT, PIN_HX_R_SCK)};

// ------------------------------------------------------------------- I2C -----
struct I2cDev {
  const char *tag;
  uint8_t addr;
  Presence present;
  const char *why;

  I2cDev(const char *t, uint8_t a)
      : tag(t), addr(a), present(UNSURE), why("not probed") {}
};
static I2cDev mpu("MPU6050", ADDR_MPU);
static I2cDev pca("PCA9685", ADDR_PCA);
static I2cDev bh("BH1750", ADDR_BH_LOW);

static uint8_t mpuWhoAmI = 0;
static uint8_t pcaMode1 = 0;
static float accel[3] = {0, 0, 0};       // g
static float refUp[3] = {0, 0, 1};       // "upright" reference vector
static float tiltDeg = 0, accMag = 0;
static float shakePeak = 0;
static bool shakeNow = false;
static uint32_t shakeWindowMs = 0;
static float lux = 0;

// --------------------------------------------------------------------- PIR ----
static Presence pirPresent = UNSURE;
static const char *pirWhy = "not probed";
static uint32_t pirPulses = 0;
static bool pirLast = false;

// ------------------------------------------------------------------- output ---
static bool monitorOn = false;
static uint32_t lastMonitorMs = 0;
static const uint32_t MONITOR_EVERY_MS = 1000;

static const char *presenceName(Presence p) {
  switch (p) {
    case PRESENT: return "PRESENT";
    case ABSENT:  return "absent ";
    default:      return "UNSURE ";
  }
}

static void stamp() {
  const uint32_t ms = millis();
  char b[20];
  snprintf(b, sizeof(b), "[%7lu.%03lu] ", (unsigned long)(ms / 1000),
           (unsigned long)(ms % 1000));
  Serial.print(b);
}

static void rule() {
  Serial.println("  ------------------------------------------------------------------------");
}

// =============================================================== I2C helpers =
static bool i2cPing(uint8_t addr) {
  Wire.beginTransmission(addr);
  return Wire.endTransmission() == 0;
}

static bool i2cWrite8(uint8_t addr, uint8_t reg, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

static bool i2cRead(uint8_t addr, uint8_t reg, uint8_t *buf, size_t n) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  const size_t got = Wire.requestFrom((int)addr, (int)n, (int)true);
  if (got != n) return false;
  for (size_t i = 0; i < n; i++) buf[i] = (uint8_t)Wire.read();
  return true;
}

static void i2cScan() {
  Serial.println();
  Serial.println("  I2C scan on SDA 8 / SCL 9");
  uint8_t found = 0;
  for (uint8_t a = 0x08; a < 0x78; a++) {
    if (!i2cPing(a)) continue;
    found++;
    Serial.print("    0x");
    if (a < 16) Serial.print('0');
    Serial.print(a, HEX);
    if (a == ADDR_MPU) Serial.print("   MPU6050 (or MPU6500 / MPU9250 clone)");
    else if (a == ADDR_PCA) Serial.print("   PCA9685");
    else if (a == ADDR_BH_LOW || a == ADDR_BH_HIGH) Serial.print("   BH1750");
    else if (a == 0x70) Serial.print("   PCA9685 all-call address");
    else Serial.print("   unexpected - check the address jumpers");
    Serial.println();
  }
  if (!found) {
    Serial.println("    nothing answered. In order: is anything wired to 8/9 yet,");
    Serial.println("    are SDA and SCL swapped, is each module's VCC on 3V3,");
    Serial.println("    and does the bus have 4.7k pull-ups to 3V3?");
    Serial.println("    The ESP32's internal pull-ups are weak - fine for a short");
    Serial.println("    bench lead, not for the wiring inside the locker.");
  }
  Serial.println();
}

// ==================================================================== HX711 ==
// The HX711 pulls DOUT low when a conversion is ready, roughly every 100 ms at
// its default 10 SPS. Nothing is ever waited on in the main loop: it is only
// clocked out when it says it is ready.
static bool hxReady(const Scale &s) { return digitalRead(s.dt) == LOW; }

static int32_t hxClockOut(const Scale &s) {
  uint32_t v = 0;
  noInterrupts();
  for (uint8_t i = 0; i < 24; i++) {
    digitalWrite(s.sck, HIGH);
    delayMicroseconds(1);
    v = (v << 1) | (digitalRead(s.dt) == HIGH ? 1u : 0u);
    digitalWrite(s.sck, LOW);
    delayMicroseconds(1);
  }
  digitalWrite(s.sck, HIGH);  // 25th pulse: channel A, gain 128
  delayMicroseconds(1);
  digitalWrite(s.sck, LOW);
  interrupts();
  if (v & 0x800000UL) v |= 0xFF000000UL;  // sign-extend 24 bit to 32
  return (int32_t)v;
}

static void hxPush(Scale &s, int32_t v) {
  s.raw = v;
  s.ring[s.ringI] = v;
  s.ringI = (uint8_t)((s.ringI + 1) % 8);
  if (s.ringN < 8) s.ringN++;
  s.reads++;
  s.lastReadMs = millis();
}

static int32_t hxAverage(const Scale &s) {
  if (!s.ringN) return 0;
  int64_t sum = 0;
  for (uint8_t i = 0; i < s.ringN; i++) sum += s.ring[i];
  return (int32_t)(sum / s.ringN);
}

static void hxProbe(Scale &s) {
  s.present = ABSENT;
  s.ringN = s.ringI = 0;
  const uint32_t t0 = millis();
  while (!hxReady(s)) {
    if (millis() - t0 > 400) {
      s.why = "DOUT stayed HIGH - no module, or its VCC/GND is not connected";
      return;
    }
    delay(2);
  }
  const int32_t v = hxClockOut(s);
  if (v == (int32_t)0xFF800000 || v == 0x7FFFFF || v == -1) {
    s.present = UNSURE;
    s.why = "answers but saturated - check the load cell leads E+/E-/A+/A-";
    hxPush(s, v);
    return;
  }
  s.present = PRESENT;
  s.why = "DOUT went ready and clocked out a sane value";
  hxPush(s, v);
}

static void hxPoll() {
  for (Scale &s : scales) {
    if (s.present == ABSENT) continue;
    if (hxReady(s)) hxPush(s, hxClockOut(s));
  }
}

static bool hxGrams(const Scale &s, float &g) {
  if (s.present == ABSENT || s.countsPerGram == 0.0f) return false;
  g = (float)(hxAverage(s) - s.tare) / s.countsPerGram;
  return true;
}

// =================================================================== MPU6050 =
static void mpuProbe() {
  if (!i2cPing(mpu.addr)) {
    mpu.present = ABSENT;
    mpu.why = "no answer at 0x68 - check AD0 is low, and VCC on 3V3";
    return;
  }
  uint8_t who = 0;
  if (!i2cRead(mpu.addr, 0x75, &who, 1)) {
    mpu.present = UNSURE;
    mpu.why = "address answers but WHO_AM_I would not read";
    return;
  }
  mpuWhoAmI = who;
  i2cWrite8(mpu.addr, 0x6B, 0x00);  // PWR_MGMT_1: wake, internal clock
  i2cWrite8(mpu.addr, 0x1C, 0x00);  // ACCEL_CONFIG: +/- 2 g
  delay(10);
  mpu.present = PRESENT;
  switch (who) {
    case 0x68: mpu.why = "WHO_AM_I 0x68, genuine MPU6050"; break;
    case 0x70: mpu.why = "WHO_AM_I 0x70, MPU6500 - pin-compatible, fine here"; break;
    case 0x71: mpu.why = "WHO_AM_I 0x71, MPU9250 - pin-compatible, fine here"; break;
    case 0x73: mpu.why = "WHO_AM_I 0x73, MPU9255 - pin-compatible, fine here"; break;
    default:   mpu.why = "answers, but WHO_AM_I is not a value we know"; break;
  }
}

static void mpuPoll() {
  if (mpu.present != PRESENT) return;
  uint8_t b[6];
  if (!i2cRead(mpu.addr, 0x3B, b, 6)) {
    mpu.present = UNSURE;
    mpu.why = "stopped answering mid-session - check the wiring and pull-ups";
    return;
  }
  for (uint8_t i = 0; i < 3; i++) {
    const int16_t r = (int16_t)((b[i * 2] << 8) | b[i * 2 + 1]);
    accel[i] = (float)r / 16384.0f;  // +/- 2 g full scale
  }
  accMag = sqrtf(accel[0] * accel[0] + accel[1] * accel[1] + accel[2] * accel[2]);
  if (accMag < 0.05f) return;  // nonsense, do not divide by it

  // Angle between the measured gravity vector and the stored upright reference.
  // Capturing the reference with 'b' means the board does not have to be
  // mounted axis-aligned, which it is not: it sits on the box's left inner wall.
  const float refMag =
      sqrtf(refUp[0] * refUp[0] + refUp[1] * refUp[1] + refUp[2] * refUp[2]);
  float dot = 0;
  for (uint8_t i = 0; i < 3; i++) dot += accel[i] * refUp[i];
  float c = dot / (accMag * refMag);
  c = constrain(c, -1.0f, 1.0f);
  tiltDeg = degrees(acosf(c));

  // shake: how far the magnitude strays from 1 g, peak-held for a second
  const float dev = fabsf(accMag - 1.0f);
  if (dev > shakePeak) shakePeak = dev;
  if (millis() - shakeWindowMs >= 1000) {
    shakeWindowMs = millis();
    shakeNow = shakePeak > 0.25f;
    shakePeak = dev;
  }
}

// ==================================================================== BH1750 =
static void bhProbe() {
  const uint8_t tryAddr[2] = {ADDR_BH_LOW, ADDR_BH_HIGH};
  for (uint8_t a : tryAddr) {
    if (!i2cPing(a)) continue;
    bh.addr = a;
    Wire.beginTransmission(a);
    Wire.write(0x01);  // power on
    Wire.endTransmission();
    delay(5);
    Wire.beginTransmission(a);
    Wire.write(0x10);  // continuous high-res mode, ~120 ms per sample
    if (Wire.endTransmission() != 0) {
      bh.present = UNSURE;
      bh.why = "address answers but would not accept the mode command";
      return;
    }
    delay(180);
    bh.present = PRESENT;
    bh.why = (a == ADDR_BH_LOW) ? "found at 0x23, continuous H-res mode"
                                : "found at 0x5C (ADDR pin high), continuous H-res mode";
    return;
  }
  bh.present = ABSENT;
  bh.why = "no answer at 0x23 or 0x5C - normally this one lives on the Pi";
}

// Continuous mode means the register always holds a fresh value, so reading it
// never blocks the loop.
static void bhPoll() {
  if (bh.present != PRESENT) return;
  const size_t got = Wire.requestFrom((int)bh.addr, 2, (int)true);
  if (got != 2) {
    bh.present = UNSURE;
    bh.why = "stopped answering mid-session";
    return;
  }
  const uint16_t raw = (uint16_t)((Wire.read() << 8) | Wire.read());
  lux = (float)raw / 1.2f;
}

// =================================================================== PCA9685 =
// Detect only. No channel is driven: with the latches half-assembled a servo
// command could push an arm into a keeper that is not aligned yet. Driving the
// servos belongs in its own test, once the mechanism is together.
static void pcaProbe() {
  if (!i2cPing(pca.addr)) {
    pca.present = ABSENT;
    pca.why = "no answer at 0x40 - check A0-A5 jumpers and VCC on 3V3";
    return;
  }
  if (!i2cRead(pca.addr, 0x00, &pcaMode1, 1)) {
    pca.present = UNSURE;
    pca.why = "address answers but MODE1 would not read";
    return;
  }
  pca.present = PRESENT;
  pca.why = (pcaMode1 & 0x10) ? "found, currently asleep (MODE1 SLEEP set)"
                              : "found and awake";
}

// ======================================================================= PIR =
// HC-SR501 drives its output actively and idles LOW once warmed up, so with the
// pin pulled up a steady HIGH at boot usually means nothing is connected. It
// also needs 30-60 s of warm-up during which it pulses on its own, so this is a
// hint, never a verdict.
static void pirProbe() {
  const int lvl = digitalRead(PIN_PIR);
  pirLast = (lvl == HIGH);
  if (lvl == HIGH) {
    pirPresent = UNSURE;
    pirWhy = "reads HIGH - either not wired (pull-up wins) or warming up / triggered";
  } else {
    pirPresent = PRESENT;
    pirWhy = "reads LOW, which is a wired HC-SR501 sitting idle";
  }
}

static void pirPoll() {
  const bool now = digitalRead(PIN_PIR) == HIGH;
  if (now && !pirLast) {
    pirPulses++;
    if (pirPresent == UNSURE) {
      pirPresent = PRESENT;
      pirWhy = "saw a rising edge, so it is wired and triggering";
    }
  }
  pirLast = now;
}

// ====================================================================== reed =
static void reedPoll() {
  const uint32_t now = millis();
  for (size_t i = 0; i < NDOOR; i++) {
    ReedChan &c = reed[i];
    const int raw = digitalRead(DOORS[i].pin);
    if (raw != c.raw) {
      c.raw = raw;
      c.lastEdgeMs = now;
      continue;
    }
    if (now - c.lastEdgeMs < reedDebounceMs) continue;
    const bool closed = c.activeLow ? (raw == LOW) : (raw == HIGH);
    if (closed != c.closed || !c.seen) {
      const bool first = !c.seen;
      c.closed = closed;
      if (!first) c.changes++;
      c.seen = true;
      stamp();
      Serial.print("reed ");
      Serial.print(DOORS[i].tag);
      Serial.print(' ');
      Serial.print(DOORS[i].mqtt);
      Serial.print(closed ? "  CLOSED" : "  OPEN");
      if (first) Serial.print("   (first reading)");
      Serial.println();
    }
  }
}

static uint8_t reedSeenCount() {
  uint8_t n = 0;
  for (size_t i = 0; i < NDOOR; i++)
    if (reed[i].changes) n++;
  return n;
}

// ================================================================== detection =
static void probeAll() {
  Serial.println();
  Serial.println("  probing every device");
  rule();
  Serial.println("  device        where              result   detail");
  rule();

  char line[160];

  for (size_t i = 0; i < NDOOR; i++) {
    const bool wired = reed[i].changes > 0;
    snprintf(line, sizeof(line), "  reed %-8s GPIO %-13u%s  %s", DOORS[i].tag,
             (unsigned)DOORS[i].pin, wired ? "PRESENT" : "UNSURE ",
             wired ? "has changed state, so it is wired"
                   : "no change seen yet - open and close this door once");
    Serial.println(line);
  }

  for (Scale &s : scales) {
    hxProbe(s);
    snprintf(line, sizeof(line), "  HX711 %-7s DT %u / SCK %-7u%s  %s", s.tag,
             (unsigned)s.dt, (unsigned)s.sck, presenceName(s.present), s.why);
    Serial.println(line);
  }

  mpuProbe();
  snprintf(line, sizeof(line), "  MPU6050       I2C 0x68           %s  %s",
           presenceName(mpu.present), mpu.why);
  Serial.println(line);

  pcaProbe();
  snprintf(line, sizeof(line), "  PCA9685       I2C 0x40           %s  %s",
           presenceName(pca.present), pca.why);
  Serial.println(line);

  bhProbe();
  snprintf(line, sizeof(line), "  BH1750        I2C 0x23 / 0x5C    %s  %s",
           presenceName(bh.present), bh.why);
  Serial.println(line);

  pirProbe();
  snprintf(line, sizeof(line), "  PIR           GPIO %-13u%s  %s",
           (unsigned)PIN_PIR, presenceName(pirPresent), pirWhy);
  Serial.println(line);

  rule();
  uint8_t present = 0, absent = 0, unsure = 0;
  const Presence all[] = {scales[0].present, scales[1].present, mpu.present,
                          pca.present,       bh.present,        pirPresent};
  for (Presence p : all) {
    if (p == PRESENT) present++;
    else if (p == ABSENT) absent++;
    else unsure++;
  }
  snprintf(line, sizeof(line),
           "  %u present, %u absent, %u unsure, plus %u of %u reed channels confirmed",
           present, absent, unsure, reedSeenCount(), (unsigned)NDOOR);
  Serial.println(line);
  Serial.println("  absent devices are skipped from here on. Wire one up and press 'd'.");
  Serial.println();
}

// ===================================================================== report =
static void snapshot() {
  Serial.println();
  stamp();
  Serial.println("snapshot");
  rule();

  // reed
  Serial.print("  reed    ");
  for (size_t i = 0; i < NDOOR; i++) {
    Serial.print(DOORS[i].tag);
    Serial.print('=');
    Serial.print(reed[i].changes ? (reed[i].closed ? "C" : "O") : "?");
    Serial.print("  ");
  }
  Serial.print("   ");
  Serial.print(reedSeenCount());
  Serial.print(" of 4 confirmed, polarity ");
  for (size_t i = 0; i < NDOOR; i++) Serial.print(reed[i].activeLow ? "L" : "H");
  Serial.println();

  // interlock, the rule the ESP32 owns in firmware
  for (uint8_t cab = 0; cab < 2; cab++) {
    Serial.print(cab == 0 ? "  lock    C1 " : "  lock    C2 ");
    bool bothClosed = true, allSeen = true;
    for (size_t i = 0; i < NDOOR; i++) {
      if (DOORS[i].cabinet != cab) continue;
      if (!reed[i].changes) allSeen = false;
      if (!reed[i].closed) bothClosed = false;
    }
    Serial.print(allSeen ? (bothClosed ? "both doors closed -> unlock allowed"
                                       : "a door is open -> unlock blocked")
                         : "not all doors confirmed yet -> cannot judge");
    Serial.println();
  }

  // load cells
  for (Scale &s : scales) {
    Serial.print("  load ");
    Serial.print(s.tag);
    Serial.print("  ");
    if (s.present == ABSENT) {
      Serial.println("absent");
      continue;
    }
    char b[128];
    float g;
    if (hxGrams(s, g)) {
      snprintf(b, sizeof(b), "%8.1f g   raw %10ld   tare %10ld   reads %lu", (double)g,
               (long)hxAverage(s), (long)s.tare, (unsigned long)s.reads);
    } else {
      snprintf(b, sizeof(b), "raw %10ld   uncalibrated, run 't' then 'k<grams>'   reads %lu",
               (long)hxAverage(s), (unsigned long)s.reads);
    }
    Serial.print(b);
    if (s.reads && millis() - s.lastReadMs > 1000) Serial.print("   STALE");
    Serial.println();
  }

  // imu
  Serial.print("  imu     ");
  if (mpu.present != PRESENT) {
    Serial.println(mpu.present == ABSENT ? "absent" : "unsure");
  } else {
    char b[170];
    snprintf(b, sizeof(b),
             "tilt %6.1f deg   |a| %5.2f g   ax %6.2f  ay %6.2f  az %6.2f   shake %-3s  WHO_AM_I 0x%02X",
             (double)tiltDeg, (double)accMag, (double)accel[0], (double)accel[1],
             (double)accel[2], shakeNow ? "YES" : "no", mpuWhoAmI);
    Serial.println(b);
  }

  // light
  Serial.print("  light   ");
  if (bh.present != PRESENT) {
    Serial.println(bh.present == ABSENT ? "absent" : "unsure");
  } else {
    char b[64];
    snprintf(b, sizeof(b), "%9.1f lux   at 0x%02X", (double)lux, bh.addr);
    Serial.println(b);
  }

  // pca
  Serial.print("  pca     ");
  if (pca.present != PRESENT) {
    Serial.println(pca.present == ABSENT ? "absent" : "unsure");
  } else {
    char b[64];
    snprintf(b, sizeof(b), "present, MODE1 0x%02X  (no channel driven by this test)", pcaMode1);
    Serial.println(b);
  }

  // pir
  Serial.print("  pir     ");
  if (pirPresent == ABSENT) {
    Serial.println("absent");
  } else {
    Serial.print(pirLast ? "HIGH" : "LOW ");
    Serial.print("   pulses ");
    Serial.print(pirPulses);
    if (pirPresent == UNSURE) Serial.print("   (unconfirmed - wave at it)");
    Serial.println();
  }
  rule();
  Serial.println();
}

static void monitorLine() {
  stamp();
  for (size_t i = 0; i < NDOOR; i++) {
    Serial.print(DOORS[i].tag);
    Serial.print('=');
    Serial.print(reed[i].changes ? (reed[i].closed ? "C" : "O") : "?");
    Serial.print(' ');
  }
  for (Scale &s : scales) {
    Serial.print("  ");
    Serial.print(s.tag);
    Serial.print('=');
    if (s.present == ABSENT) {
      Serial.print("--");
    } else {
      float g;
      char b[20];
      if (hxGrams(s, g)) snprintf(b, sizeof(b), "%.0fg", (double)g);
      else snprintf(b, sizeof(b), "%ld", (long)hxAverage(s));
      Serial.print(b);
    }
  }
  if (mpu.present == PRESENT) {
    char b[40];
    snprintf(b, sizeof(b), "   tilt=%.1f%s", (double)tiltDeg, shakeNow ? " SHAKE" : "");
    Serial.print(b);
  }
  if (bh.present == PRESENT) {
    char b[24];
    snprintf(b, sizeof(b), "   %.0flux", (double)lux);
    Serial.print(b);
  }
  if (pirPresent != ABSENT) {
    Serial.print("   pir=");
    Serial.print(pirLast ? "1" : "0");
  }
  Serial.println();
}

// ==================================================================== commands
static void help() {
  Serial.println();
  Serial.println("  commands");
  Serial.println("    ?        this help");
  Serial.println("    s        one snapshot of every device");
  Serial.println("    m        toggle the 1 Hz monitor line");
  Serial.println("    d        probe every device again (after plugging something in)");
  Serial.println("    i        I2C bus scan");
  Serial.println("    c        calibrate reed polarity on all four channels");
  Serial.println("    0-3      invert one reed channel by hand (FL BL FR BR)");
  Serial.println("    t        tare both load cells (nothing on the platforms)");
  Serial.println("    k<g>     calibrate scale with a known mass, e.g. k500");
  Serial.println("    b        capture the current orientation as upright (IMU zero)");
  Serial.println("    z        zero the counters");
  Serial.println();
}

static void drain() {
  while (Serial.available()) Serial.read();
}

static void waitKey(const char *prompt) {
  Serial.println();
  Serial.print("  ");
  Serial.println(prompt);
  Serial.print("  press Enter when ready ... ");
  drain();
  while (!Serial.available()) delay(10);
  drain();
  Serial.println("ok");
}

static void reedCalibrate() {
  int openLvl[NDOOR], closedLvl[NDOOR];
  waitKey("OPEN all four doors (every magnet away from its module)");
  delay(120);
  for (size_t i = 0; i < NDOOR; i++) openLvl[i] = digitalRead(DOORS[i].pin);
  waitKey("CLOSE all four doors");
  delay(120);
  for (size_t i = 0; i < NDOOR; i++) closedLvl[i] = digitalRead(DOORS[i].pin);

  Serial.println();
  for (size_t i = 0; i < NDOOR; i++) {
    Serial.print("    ");
    Serial.print(DOORS[i].tag);
    Serial.print("  open=");
    Serial.print(openLvl[i] == LOW ? "LOW " : "HIGH");
    Serial.print("  closed=");
    Serial.print(closedLvl[i] == LOW ? "LOW " : "HIGH");
    Serial.print("   ");
    if (openLvl[i] == closedLvl[i]) {
      Serial.println("NO CHANGE - not wired, or the magnet gap is too wide");
    } else {
      reed[i].activeLow = (closedLvl[i] == LOW);
      reed[i].seen = false;  // re-announce under the new polarity
      reed[i].raw = -1;
      Serial.println(reed[i].activeLow ? "LOW means closed" : "HIGH means closed");
    }
  }
  Serial.println();
}

static void tareAll() {
  uint8_t done = 0;
  for (Scale &s : scales) {
    if (s.present == ABSENT) continue;
    // let the ring refill so the tare is an average, not one sample
    s.ringN = s.ringI = 0;
    const uint32_t t0 = millis();
    while (s.ringN < 8 && millis() - t0 < 1500) {
      if (hxReady(s)) hxPush(s, hxClockOut(s));
      delay(5);
    }
    if (!s.ringN) continue;
    s.tare = hxAverage(s);
    done++;
    Serial.print("  load ");
    Serial.print(s.tag);
    Serial.print(" tare = ");
    Serial.println((long)s.tare);
  }
  if (!done) Serial.println("  no load cell is present to tare");
}

static void calibrateScale(long grams) {
  if (grams <= 0) {
    Serial.println("  give a positive mass in grams, e.g. k500");
    return;
  }
  uint8_t done = 0;
  for (Scale &s : scales) {
    if (s.present == ABSENT) continue;
    s.ringN = s.ringI = 0;
    const uint32_t t0 = millis();
    while (s.ringN < 8 && millis() - t0 < 1500) {
      if (hxReady(s)) hxPush(s, hxClockOut(s));
      delay(5);
    }
    if (!s.ringN) continue;
    const int32_t delta = hxAverage(s) - s.tare;
    if (labs((long)delta) < 100) {
      Serial.print("  load ");
      Serial.print(s.tag);
      Serial.println(": barely moved. Is the mass on this platform, and is the platform free?");
      continue;
    }
    s.countsPerGram = (float)delta / (float)grams;
    done++;
    char b[110];
    snprintf(b, sizeof(b),
             "  load %s countsPerGram = %.3f   (delta %ld counts for %ld g)",
             s.tag, (double)s.countsPerGram, (long)delta, grams);
    Serial.println(b);
  }
  if (done) {
    Serial.println("  copy tare and countsPerGram into the firmware - this test keeps them in RAM only");
  } else {
    Serial.println("  nothing calibrated");
  }
}

static void captureUpright() {
  if (mpu.present != PRESENT) {
    Serial.println("  no IMU present");
    return;
  }
  for (uint8_t i = 0; i < 3; i++) refUp[i] = accel[i];
  char b[96];
  snprintf(b, sizeof(b), "  upright reference = (%.3f, %.3f, %.3f), tilt now reads from here",
           (double)refUp[0], (double)refUp[1], (double)refUp[2]);
  Serial.println(b);
  Serial.println("  do this with the locker standing level, then tilt it to find TILT_ALERT_DEG");
}

static void command() {
  const int c = Serial.read();
  switch (c) {
    case '?': help(); break;
    case 's': case 'S': snapshot(); break;
    case 'm': case 'M':
      monitorOn = !monitorOn;
      Serial.print("  monitor ");
      Serial.println(monitorOn ? "on" : "off");
      break;
    case 'd': case 'D': probeAll(); break;
    case 'i': case 'I': i2cScan(); break;
    case 'c': case 'C': reedCalibrate(); break;
    case 't': case 'T': tareAll(); break;
    case 'k': case 'K': calibrateScale(Serial.parseInt()); break;
    case 'b': case 'B': captureUpright(); break;
    case 'z': case 'Z':
      for (size_t i = 0; i < NDOOR; i++) reed[i].changes = 0;
      for (Scale &s : scales) s.reads = 0;
      pirPulses = 0;
      shakePeak = 0;
      Serial.println("  counters zeroed");
      break;
    case '0': case '1': case '2': case '3': {
      const size_t i = (size_t)(c - '0');
      reed[i].activeLow = !reed[i].activeLow;
      reed[i].seen = false;
      reed[i].raw = -1;
      Serial.print("  reed ");
      Serial.print(DOORS[i].tag);
      Serial.print(" -> ");
      Serial.println(reed[i].activeLow ? "LOW means closed" : "HIGH means closed");
      break;
    }
    default: break;
  }
}

// =================================================================== lifecycle
void setup() {
  Serial.begin(115200);
  const uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 3000) delay(10);
  delay(200);

  for (size_t i = 0; i < NDOOR; i++) pinMode(DOORS[i].pin, INPUT_PULLUP);
  for (Scale &s : scales) {
    pinMode(s.dt, INPUT_PULLUP);  // a missing HX711 then reads HIGH, which is the absent signature
    pinMode(s.sck, OUTPUT);
    digitalWrite(s.sck, LOW);
  }
  pinMode(PIN_PIR, INPUT_PULLUP);

  Wire.begin(PIN_SDA, PIN_SCL, 100000u);
  Wire.setTimeOut(50);  // never let a missing device stall the loop

  Serial.println();
  Serial.println("========================================================================");
  Serial.println(" Anti-Fanum Tax Vault - all-sensor bring-up test");
  Serial.println(" ESP32-S3 sensor node. Devices not wired are reported and skipped.");
  Serial.println("========================================================================");
  Serial.println();
  Serial.println("  wiring");
  Serial.println("    every module VCC -> 3V3, never 5V: its output follows its supply,");
  Serial.println("    and 5V on an ESP32-S3 pin damages the pin");
  Serial.println();
  Serial.println("    reed FL/BL/FR/BR DO   GPIO 10 / 11 / 12 / 13");
  Serial.println("    HX711 L               DT 4,  SCK 5");
  Serial.println("    HX711 R               DT 6,  SCK 7");
  Serial.println("    I2C  MPU6050 0x68, PCA9685 0x40, BH1750 0x23   SDA 8, SCL 9");
  Serial.println("    PIR  OUT              GPIO 21");
  Serial.println();
  Serial.println("  doors[<mqtt name>] == true means CLOSED, same as Gateway/node.py");

  i2cScan();
  probeAll();
  help();
}

void loop() {
  reedPoll();
  hxPoll();
  pirPoll();

  static uint32_t lastSlowMs = 0;
  if (millis() - lastSlowMs >= 100) {  // I2C devices do not need faster than this
    lastSlowMs = millis();
    mpuPoll();
    bhPoll();
  }

  if (Serial.available()) command();

  if (monitorOn && millis() - lastMonitorMs >= MONITOR_EVERY_MS) {
    lastMonitorMs = millis();
    monitorLine();
  }
}
