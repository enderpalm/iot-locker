// Reed switch bring-up test - The Anti-Fanum Tax Vault, ESP32-S3 sensor node
//
// Arduino IDE settings
//   Board            : ESP32S3 Dev Module
//   USB CDC On Boot  : Enabled  if the cable goes into the socket marked USB
//                      Disabled if it goes into the one marked UART
//   Upload Speed     : 921600
//   Serial Monitor   : 115200 baud
//
//   Arduino IDE needs the folder and the sketch to share a name, so keep this
//   file at reed_test/reed_test.ino. Renaming one without the other stops the
//   sketch opening.
//
// What this does
//   * reads the four door reed modules, debounced
//   * prints every state change with a timestamp
//   * measures the worst contact bounce per channel, so DEBOUNCE_MS gets set from
//     measured data instead of a guess
//   * works out DO polarity for you ('c'), so an LM393 reed module of either
//     polarity - or a bare reed switch to GND - is fine without editing code
//   * reports the interlock the ESP32 will own in firmware: a door may only be
//     unlocked while the other door of the same cabinet is closed
//
// Wiring, per module (x4): VCC -> 3V3, GND -> GND, DO -> the pin in the table
// below. Never 5V: DO follows whatever supply the module gets, and 5V on an
// ESP32-S3 pin damages it.
//
// Door tags follow the 3D model (Front/Back x L/R). The MQTT names are the ones
// Gateway/node.py already expects, where doors[<name>] == true means CLOSED.
//
// Serial output is ASCII on purpose: Arduino IDE's monitor and most serial
// terminals mangle UTF-8. The Thai walkthrough lives in README.md.

#include <Arduino.h>

// ---------------------------------------------------------------- pin map ----
// ESP32-S3 pins that are safe for general I/O. Avoided on purpose:
//   0, 45, 46      strapping pins
//   19, 20         native USB D-/D+
//   26..32         SPI flash
//   33..37         octal PSRAM on N8R8 / N16R8 modules
//   43, 44         UART0 TX/RX
//   48             onboard RGB LED on DevKitC-1
//
// The other node devices are listed so this test does not pick a pin that the
// real firmware will need later. Only the reed pins are used here.
//   I2C to the Pi + PCA9685 + MPU6050 : SDA 8, SCL 9
//   HX711 #1 (cabinet L)              : DOUT 4, SCK 5
//   HX711 #2 (cabinet R)              : DOUT 6, SCK 7

struct Door {
  const char *tag;    // as named in the 3D model
  const char *mqtt;   // as named in Gateway/node.py
  const char *where;  // human description
  uint8_t pin;
  uint8_t cabinet;    // 0 = L (C1), 1 = R (C2)
};

static const Door DOORS[] = {
    {"FL", "c1_out", "cabinet L, courier side", 10, 0},
    {"BL", "c1_in", "cabinet L, office side", 11, 0},
    {"FR", "c2_out", "cabinet R, courier side", 12, 1},
    {"BR", "c2_in ", "cabinet R, office side", 13, 1},
};
static constexpr size_t NDOOR = sizeof(DOORS) / sizeof(DOORS[0]);
static const char *CABINET_NAME[] = {"C1 (cabinet L)", "C2 (cabinet R)"};

// ---------------------------------------------------------------- settings ---
static uint32_t debounceMs = 8;      // tune from the measured bounce, see 's'
static const uint32_t STATUS_EVERY_MS = 5000;  // heartbeat line when idle

// ------------------------------------------------------------------- state ---
struct Chan {
  int raw = -1;              // last raw digitalRead
  bool closed = false;       // debounced logical state: true = door closed
  bool known = false;        // false until the first debounced reading lands
  bool activeLow = true;     // true: DO low  == magnet near == closed
  bool settling = false;
  uint32_t settleStartUs = 0;
  uint32_t lastEdgeUs = 0;
  uint32_t bounceMaxUs = 0;
  uint32_t changes = 0;
  uint32_t lastChangeMs = 0;
};
static Chan ch[NDOOR];
static uint32_t lastHeartbeatMs = 0;
static bool heartbeat = false;

// ------------------------------------------------------------------ helpers --
static bool logicalClosed(size_t i, int raw) {
  return ch[i].activeLow ? (raw == LOW) : (raw == HIGH);
}

static void printStamp(uint32_t ms) {
  char buf[16];
  snprintf(buf, sizeof(buf), "[%7lu.%03lu] ", (unsigned long)(ms / 1000),
           (unsigned long)(ms % 1000));
  Serial.print(buf);
}

static void printEvent(size_t i) {
  printStamp(ch[i].lastChangeMs);
  char buf[96];
  snprintf(buf, sizeof(buf), "%-3s %-7s %-7s %s", DOORS[i].tag, DOORS[i].mqtt,
           ch[i].closed ? "CLOSED" : "OPEN", DOORS[i].where);
  Serial.println(buf);
}

// A door may be unlocked only while the other door of the same cabinet is
// closed. This is the rule node.py expects the ESP32 to enforce by itself, so
// it is worth watching here before any servo is wired.
static size_t partnerOf(size_t i) {
  for (size_t j = 0; j < NDOOR; j++)
    if (j != i && DOORS[j].cabinet == DOORS[i].cabinet) return j;
  return i;
}

static void printInterlock() {
  for (uint8_t cab = 0; cab < 2; cab++) {
    Serial.print("  ");
    Serial.print(CABINET_NAME[cab]);
    Serial.print(" : ");
    bool first = true;
    for (size_t i = 0; i < NDOOR; i++) {
      if (DOORS[i].cabinet != cab) continue;
      if (!first) Serial.print(" , ");
      first = false;
      Serial.print(DOORS[i].mqtt);
      Serial.print(ch[i].known ? (ch[i].closed ? " closed" : " OPEN") : " ?");
    }
    Serial.print("   ->  ");
    first = true;
    for (size_t i = 0; i < NDOOR; i++) {
      if (DOORS[i].cabinet != cab) continue;
      const size_t p = partnerOf(i);
      const bool ok = ch[p].known && ch[p].closed;
      if (!first) Serial.print(" , ");
      first = false;
      Serial.print("unlock ");
      Serial.print(DOORS[i].mqtt);
      Serial.print(ok ? " ALLOWED" : " blocked");
    }
    Serial.println();
  }
}

static void printStatus() {
  Serial.println();
  Serial.println("  tag  mqtt     pin  raw   state    changes   bounce_max   since");
  Serial.println("  ---------------------------------------------------------------------");
  for (size_t i = 0; i < NDOOR; i++) {
    char buf[112];
    const int raw = digitalRead(DOORS[i].pin);
    const uint32_t sinceMs =
        ch[i].lastChangeMs ? (millis() - ch[i].lastChangeMs) : 0;
    snprintf(buf, sizeof(buf),
             "  %-3s  %-6s  %3u  %-4s  %-7s  %7lu   %7lu us   %lu.%lu s",
             DOORS[i].tag, DOORS[i].mqtt, (unsigned)DOORS[i].pin,
             raw == LOW ? "LOW" : "HIGH",
             ch[i].known ? (ch[i].closed ? "CLOSED" : "OPEN") : "unknown",
             (unsigned long)ch[i].changes, (unsigned long)ch[i].bounceMaxUs,
             (unsigned long)(sinceMs / 1000), (unsigned long)((sinceMs % 1000) / 100));
    Serial.println(buf);
  }
  Serial.println();
  Serial.print("  polarity : ");
  for (size_t i = 0; i < NDOOR; i++) {
    Serial.print(DOORS[i].tag);
    Serial.print(ch[i].activeLow ? "=LOW-closed " : "=HIGH-closed ");
  }
  Serial.println();
  Serial.print("  debounce : ");
  Serial.print(debounceMs);
  Serial.println(" ms");

  uint32_t worst = 0;
  for (size_t i = 0; i < NDOOR; i++) worst = max(worst, ch[i].bounceMaxUs);
  if (worst) {
    Serial.print("  worst bounce seen ");
    Serial.print(worst);
    Serial.print(" us -> set DEBOUNCE_MS to at least ");
    Serial.print((worst / 1000) + 2);
    Serial.println(" ms in the firmware");
  } else {
    Serial.println("  no bounce measured yet - open and close each door a few times");
  }
  Serial.println();
  printInterlock();
  Serial.println();
}

static void printHelp() {
  Serial.println();
  Serial.println("  commands");
  Serial.println("    ?      this help");
  Serial.println("    s      status table + interlock");
  Serial.println("    r      raw pin levels, once");
  Serial.println("    g      live raw levels, any key to stop (find the working magnet gap)");
  Serial.println("    c      calibrate DO polarity on all four channels");
  Serial.println("    0-3    invert one channel's polarity by hand (FL BL FR BR)");
  Serial.println("    z      zero the change counters and bounce maxima");
  Serial.println("    h      toggle the 5 s heartbeat line");
  Serial.println("    d<ms>  set debounce, e.g. d15");
  Serial.println();
}

static void printRaw() {
  Serial.print("  raw : ");
  for (size_t i = 0; i < NDOOR; i++) {
    Serial.print(DOORS[i].tag);
    Serial.print('=');
    Serial.print(digitalRead(DOORS[i].pin) == LOW ? "LOW " : "HIGH ");
  }
  Serial.println();
}

// ------------------------------------------------------------------- polling -
static void poll() {
  const uint32_t nowUs = micros();
  for (size_t i = 0; i < NDOOR; i++) {
    Chan &c = ch[i];
    const int raw = digitalRead(DOORS[i].pin);

    if (raw != c.raw) {
      c.raw = raw;
      if (!c.settling) {
        c.settling = true;
        c.settleStartUs = nowUs;
      }
      c.lastEdgeUs = nowUs;
    }

    // still inside the debounce window: the line has not settled yet
    if ((uint32_t)(nowUs - c.lastEdgeUs) < debounceMs * 1000UL) continue;

    if (c.settling) {
      const uint32_t b = (uint32_t)(c.lastEdgeUs - c.settleStartUs);
      if (b > c.bounceMaxUs) c.bounceMaxUs = b;
      c.settling = false;
    }

    const bool closed = logicalClosed(i, raw);
    if (!c.known) {
      c.known = true;
      c.closed = closed;
      c.lastChangeMs = millis();
      printEvent(i);
    } else if (closed != c.closed) {
      c.closed = closed;
      c.changes++;
      c.lastChangeMs = millis();
      printEvent(i);
    }
  }
}

// --------------------------------------------------------------- calibration -
static void drainSerial() {
  while (Serial.available()) Serial.read();
}

static void waitForKey(const char *prompt) {
  Serial.println();
  Serial.print("  ");
  Serial.println(prompt);
  Serial.print("  press Enter when ready ... ");
  drainSerial();
  while (!Serial.available()) delay(10);
  drainSerial();
  Serial.println("ok");
}

// Reads every channel with the magnets away, then with the magnets in place,
// and derives the polarity per channel. An LM393 reed module usually pulls DO
// low when the magnet is near, but the two polarities are both sold, and a bare
// reed switch wired to GND behaves like the active-low one. Measuring beats
// trusting the listing.
static void calibrate() {
  int openLvl[NDOOR], closedLvl[NDOOR];

  waitForKey("OPEN all four doors (every magnet away from its module)");
  delay(120);
  for (size_t i = 0; i < NDOOR; i++) openLvl[i] = digitalRead(DOORS[i].pin);

  waitForKey("CLOSE all four doors (every magnet in its closed position)");
  delay(120);
  for (size_t i = 0; i < NDOOR; i++) closedLvl[i] = digitalRead(DOORS[i].pin);

  Serial.println();
  Serial.println("  result");
  size_t bad = 0;
  for (size_t i = 0; i < NDOOR; i++) {
    Serial.print("    ");
    Serial.print(DOORS[i].tag);
    Serial.print("  open=");
    Serial.print(openLvl[i] == LOW ? "LOW " : "HIGH");
    Serial.print("  closed=");
    Serial.print(closedLvl[i] == LOW ? "LOW " : "HIGH");
    Serial.print("   ");
    if (openLvl[i] == closedLvl[i]) {
      bad++;
      Serial.print("NO CHANGE - check wiring, or the magnet gap is too wide");
    } else {
      ch[i].activeLow = (closedLvl[i] == LOW);
      Serial.print(ch[i].activeLow ? "LOW means closed" : "HIGH means closed");
    }
    Serial.println();
  }

  // a fresh polarity makes the old debounced state meaningless
  for (size_t i = 0; i < NDOOR; i++) {
    ch[i].known = false;
    ch[i].raw = -1;
  }

  Serial.println();
  if (bad) {
    Serial.print("  ");
    Serial.print(bad);
    Serial.println(" channel(s) never changed. For each one check, in this order:");
    Serial.println("    1. module VCC on 3V3 and GND on GND (never 5V - DO would be 5V on a 3.3V pin)");
    Serial.println("    2. the DO wire on the pin the table above lists");
    Serial.println("    3. the magnet gap: the reed half and the magnet half must end up 2-3 mm apart in X");
    Serial.println("    4. the module's own signal LED - it should light on one side of the magnet move");
  } else {
    Serial.println("  all four channels calibrated. Copy the polarity into the firmware,");
    Serial.println("  or keep it in .env if the polarity turns out to differ per module.");
  }
  Serial.println();
}

// Live raw view. Useful for the one number the blueprint cannot predict: how far
// the magnet can sit from the module and still read closed. Slide the magnet
// away a millimetre at a time and watch where it flips.
static void liveRaw() {
  Serial.println();
  Serial.println("  live raw levels - move a magnet to find the gap where it flips");
  Serial.println("  press any key to stop");
  drainSerial();
  while (!Serial.available()) {
    Serial.print("  ");
    for (size_t i = 0; i < NDOOR; i++) {
      Serial.print(DOORS[i].tag);
      Serial.print(digitalRead(DOORS[i].pin) == LOW ? "=LOW   " : "=HIGH  ");
    }
    Serial.print('\r');
    delay(100);
  }
  drainSerial();
  Serial.println();
  Serial.println("  stopped");
  Serial.println();
}

static void handleCommand() {
  const int c = Serial.read();
  switch (c) {
    case '?': printHelp(); break;
    case 's': case 'S': printStatus(); break;
    case 'r': case 'R': printRaw(); break;
    case 'g': case 'G': liveRaw(); break;
    case 'c': case 'C': calibrate(); break;
    case 'z': case 'Z':
      for (size_t i = 0; i < NDOOR; i++) { ch[i].changes = 0; ch[i].bounceMaxUs = 0; }
      Serial.println("  counters and bounce maxima zeroed");
      break;
    case 'h':
      heartbeat = !heartbeat;
      Serial.print("  heartbeat ");
      Serial.println(heartbeat ? "on" : "off");
      break;
    case 'd': case 'D': {
      const long v = Serial.parseInt();
      if (v >= 0 && v <= 500) {
        debounceMs = (uint32_t)v;
        Serial.print("  debounce = ");
        Serial.print(debounceMs);
        Serial.println(" ms");
      } else {
        Serial.println("  debounce must be 0-500 ms");
      }
      break;
    }
    case '0': case '1': case '2': case '3': {
      const size_t i = (size_t)(c - '0');
      ch[i].activeLow = !ch[i].activeLow;
      ch[i].known = false;
      ch[i].raw = -1;
      Serial.print("  ");
      Serial.print(DOORS[i].tag);
      Serial.print(" polarity -> ");
      Serial.println(ch[i].activeLow ? "LOW means closed" : "HIGH means closed");
      break;
    }
    default: break;  // newlines and stray bytes
  }
}

// ---------------------------------------------------------------- lifecycle --
void setup() {
  Serial.begin(115200);
  const uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 3000) delay(10);  // native USB CDC needs a moment
  delay(200);

  // INPUT_PULLUP on purpose. An LM393 module drives DO actively so the pull-up
  // is harmless; a bare reed switch wired pin-to-GND needs it.
  for (size_t i = 0; i < NDOOR; i++) pinMode(DOORS[i].pin, INPUT_PULLUP);

  Serial.println();
  Serial.println("=====================================================================");
  Serial.println(" Anti-Fanum Tax Vault - reed switch bring-up test");
  Serial.println(" ESP32-S3 sensor node");
  Serial.println("=====================================================================");
  Serial.println();
  Serial.println("  wiring, per module (x4)");
  Serial.println("    VCC -> 3V3        never 5V: DO would then put 5V on a 3.3V pin");
  Serial.println("    GND -> GND");
  Serial.println("    DO  -> the pin listed below");
  Serial.println();
  Serial.println("  tag  mqtt     pin  position");
  for (size_t i = 0; i < NDOOR; i++) {
    char buf[96];
    snprintf(buf, sizeof(buf), "  %-3s  %-6s  %3u  %s", DOORS[i].tag,
             DOORS[i].mqtt, (unsigned)DOORS[i].pin, DOORS[i].where);
    Serial.println(buf);
  }
  Serial.println();
  Serial.println("  doors[<mqtt name>] == true means CLOSED, same as Gateway/node.py");
  Serial.println("  start with 'c' to calibrate polarity, then open and close each door");
  printHelp();
}

void loop() {
  poll();

  if (Serial.available()) handleCommand();

  if (heartbeat && millis() - lastHeartbeatMs >= STATUS_EVERY_MS) {
    lastHeartbeatMs = millis();
    printStamp(millis());
    for (size_t i = 0; i < NDOOR; i++) {
      Serial.print(DOORS[i].tag);
      Serial.print('=');
      Serial.print(ch[i].known ? (ch[i].closed ? "C " : "O ") : "? ");
    }
    Serial.println();
  }
}
