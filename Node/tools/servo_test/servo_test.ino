// Servo latch bring-up test - The Anti-Fanum Tax Vault, ESP32-S3 sensor node
//
// Drives the latch servos straight from ESP32 GPIO using LEDC hardware PWM.
// No PCA9685 and no external library: the ESP32 generates the 50 Hz servo
// signal itself, which is plenty for four servos.
//
// SAFETY - read this before powering up
//   * PWM starts DISABLED. Nothing moves until you type 'e'. Take the bolt arms
//     off the splines first: a servo snapping to its start position with an arm
//     fitted can drive it into a keeper that is not aligned yet and strip the
//     plastic gears.
//   * Servo power comes from its own supply, never from the board's 5V or 3V3
//     pin. Two SG90s can pull over 1 A between them.
//   * The supply's ground and the ESP32's ground must be joined, or the servos
//     see no signal and jitter.
//
// Arduino IDE settings
//   Board            : ESP32S3 Dev Module
//   USB CDC On Boot  : Enabled  if the cable goes into the socket marked USB
//                      Disabled if it goes into the one marked UART
//   Serial Monitor   : 115200 baud
//
//   Keep this file at servo_test/servo_test.ino - Arduino IDE needs the folder
//   and the sketch to share a name.
//
// Serial output is ASCII on purpose. The Thai walkthrough lives in README.md.

#include <Arduino.h>

// Declared up here because Arduino IDE injects its generated prototypes above
// the file's first function definition, and a type named in a signature has to
// be known by then. See sensor_test for the error this avoids.
struct Latch;
struct State;

// ---------------------------------------------------------------- pin map ----
// Free on ESP32-S3 and clear of everything already allocated:
//   reed 10-13, HX711 4-7, I2C 8-9, PIR 21.
// Avoided: 0/45/46 strapping, 19/20 USB, 26-32 flash, 33-37 PSRAM, 43/44 UART0.
struct Latch {
  const char *tag;
  const char *mqtt;
  uint8_t pin;
  uint8_t ch;       // LEDC channel, only used on ESP32 core 2.x
  uint8_t cabinet;
};

static const Latch LATCH[] = {
    {"FL", "c1_out", 15, 0, 0},
    {"BL", "c1_in", 16, 1, 0},
    // Cabinet 2, uncomment when you wire it:
    // {"FR", "c2_out", 17, 2, 1},
    // {"BR", "c2_in", 18, 3, 1},
};
static constexpr size_t NL = sizeof(LATCH) / sizeof(LATCH[0]);

struct State {
  int target = 90;        // degrees currently commanded
  int unlockedDeg = -1;   // -1 = not decided yet
  int lockedDeg = -1;
  bool atUnlocked = false;
};
static State st[NL];

static bool pwmOn = false;
static size_t active = 0;
static int step = 5;

// ---------------------------------------------------------------- pwm core ---
static const uint32_t SERVO_HZ = 50;
static const uint8_t SERVO_BITS = 14;   // ESP32-S3 LEDC maximum; 16 makes ledcSetup fail silently
static const uint32_t PERIOD_US = 1000000UL / SERVO_HZ;   // 20000
static uint32_t minUs = 544, maxUs = 2400;                // tune with 'r'

static uint32_t usToDuty(uint32_t us) {
  const uint32_t full = (1UL << SERVO_BITS) - 1UL;
  return (uint32_t)(((uint64_t)us * full) / PERIOD_US);
}

static uint32_t angleToUs(int deg) {
  if (deg < 0) deg = 0;
  if (deg > 180) deg = 180;
  return minUs + ((maxUs - minUs) * (uint32_t)deg) / 180UL;
}

// The LEDC API changed between ESP32 core 2.x and 3.x. Both are handled so the
// same sketch builds whichever version a teammate happens to have installed.
static void pwmAttach(const Latch &l) {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(l.pin, SERVO_HZ, SERVO_BITS);
#else
  ledcSetup(l.ch, SERVO_HZ, SERVO_BITS);
  ledcAttachPin(l.pin, l.ch);
#endif
}

static void pwmWrite(const Latch &l, uint32_t duty) {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(l.pin, duty);
#else
  ledcWrite(l.ch, duty);
#endif
}

static void pwmDetach(const Latch &l) {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcDetach(l.pin);
#else
  ledcDetachPin(l.pin);
#endif
  pinMode(l.pin, INPUT);   // leave the line idle, not driven low
}

static void applyTarget(size_t i) {
  if (!pwmOn) return;
  pwmWrite(LATCH[i], usToDuty(angleToUs(st[i].target)));
}

// ------------------------------------------------------------------ helpers --
static void stamp() {
  const uint32_t ms = millis();
  char b[20];
  snprintf(b, sizeof(b), "[%7lu.%03lu] ", (unsigned long)(ms / 1000),
           (unsigned long)(ms % 1000));
  Serial.print(b);
}

static size_t partnerOf(size_t i) {
  for (size_t j = 0; j < NL; j++)
    if (j != i && LATCH[j].cabinet == LATCH[i].cabinet) return j;
  return i;
}

static void enablePwm() {
  if (pwmOn) { Serial.println("  PWM already on"); return; }
  Serial.println();
  Serial.println("  PWM on. Every servo jumps to its current target NOW.");
  for (size_t i = 0; i < NL; i++) {
    pwmAttach(LATCH[i]);
    pwmWrite(LATCH[i], usToDuty(angleToUs(st[i].target)));
    Serial.print("    ");
    Serial.print(LATCH[i].mqtt);
    Serial.print(" -> ");
    Serial.print(st[i].target);
    Serial.println(" deg");
  }
  pwmOn = true;
}

static void disablePwm() {
  for (size_t i = 0; i < NL; i++) pwmDetach(LATCH[i]);
  pwmOn = false;
  Serial.println("  PWM off - servos are limp, safe to fit or move an arm by hand");
}

// The real interlock reads the reed switches; this bench version only knows
// what it has commanded, so it stops both latches in one cabinet being open at
// the same time. Good enough to prove the rule before the doors exist.
static bool interlockAllows(size_t i) {
  const size_t p = partnerOf(i);
  if (p == i) return true;
  return !st[p].atUnlocked;
}

static void moveTo(size_t i, int deg, const char *why) {
  if (deg < 0) deg = 0;
  if (deg > 180) deg = 180;
  st[i].target = deg;
  applyTarget(i);
  stamp();
  Serial.print(LATCH[i].tag);
  Serial.print(' ');
  Serial.print(LATCH[i].mqtt);
  Serial.print("  ");
  Serial.print(deg);
  Serial.print(" deg  (");
  Serial.print(angleToUs(deg));
  Serial.print(" us)");
  if (why) { Serial.print("  "); Serial.print(why); }
  if (!pwmOn) Serial.print("   [PWM off - nothing moved, press 'e']");
  Serial.println();
}

static void gotoSaved(size_t i, bool unlockIt) {
  const int deg = unlockIt ? st[i].unlockedDeg : st[i].lockedDeg;
  if (deg < 0) {
    Serial.print("  ");
    Serial.print(LATCH[i].mqtt);
    Serial.println(unlockIt ? " has no unlocked angle saved yet - use 'u'"
                            : " has no locked angle saved yet - use 'k'");
    return;
  }
  if (unlockIt && !interlockAllows(i)) {
    Serial.print("  INTERLOCK: ");
    Serial.print(LATCH[partnerOf(i)].mqtt);
    Serial.println(" is unlocked. Lock it first - only one door per cabinet may open.");
    return;
  }
  moveTo(i, deg, unlockIt ? "unlocked" : "locked");
  st[i].atUnlocked = unlockIt;
}

static void sweep(size_t i) {
  if (!pwmOn) { Serial.println("  PWM is off, press 'e' first"); return; }
  Serial.println();
  Serial.println("  sweeping 30 -> 150 -> 30 in 2 degree steps, any key stops");
  Serial.println("  watch for the angle where the arm just clears the keeper");
  while (Serial.available()) Serial.read();
  for (int pass = 0; pass < 2 && !Serial.available(); pass++) {
    for (int d = (pass == 0 ? 30 : 150); (pass == 0 ? d <= 150 : d >= 30);
         d += (pass == 0 ? 2 : -2)) {
      if (Serial.available()) break;
      st[i].target = d;
      applyTarget(i);
      char b[48];
      snprintf(b, sizeof(b), "    %3d deg   %4lu us\r", d,
               (unsigned long)angleToUs(d));
      Serial.print(b);
      delay(60);
    }
  }
  while (Serial.available()) Serial.read();
  Serial.println();
  Serial.print("  stopped at ");
  Serial.print(st[i].target);
  Serial.println(" deg");
}

static void cycle(size_t i) {
  if (st[i].unlockedDeg < 0 || st[i].lockedDeg < 0) {
    Serial.println("  save both angles first ('u' and 'k')");
    return;
  }
  Serial.println("  cycle: unlock, hold 1.5 s, lock");
  gotoSaved(i, true);
  delay(1500);
  gotoSaved(i, false);
}

static void status() {
  Serial.println();
  stamp();
  Serial.println("status");
  Serial.println("  ----------------------------------------------------------------");
  Serial.print("  PWM ");
  Serial.print(pwmOn ? "ON " : "OFF");
  Serial.print("    pulse range ");
  Serial.print(minUs);
  Serial.print(" - ");
  Serial.print(maxUs);
  Serial.print(" us    step ");
  Serial.print(step);
  Serial.println(" deg");
  Serial.println();
  Serial.println("   #  tag  mqtt     pin   now    unlocked  locked   state");
  for (size_t i = 0; i < NL; i++) {
    char b[120];
    char un[8], lo[8];
    if (st[i].unlockedDeg < 0) snprintf(un, sizeof(un), "   -");
    else snprintf(un, sizeof(un), "%4d", st[i].unlockedDeg);
    if (st[i].lockedDeg < 0) snprintf(lo, sizeof(lo), "   -");
    else snprintf(lo, sizeof(lo), "%4d", st[i].lockedDeg);
    snprintf(b, sizeof(b), "  %s%u  %-3s  %-6s  %3u  %4d   %s      %s     %s",
             (i == active ? ">" : " "), (unsigned)(i + 1), LATCH[i].tag, LATCH[i].mqtt,
             (unsigned)LATCH[i].pin, st[i].target, un, lo,
             st[i].atUnlocked ? "UNLOCKED" : "locked");
    Serial.println(b);
  }
  Serial.println("  ----------------------------------------------------------------");
  Serial.println();
}

static void printTable() {
  Serial.println();
  Serial.println("  paste into the firmware:");
  Serial.println();
  Serial.println("  struct LatchAngles { const char *door; uint8_t pin; int unlockedDeg; int lockedDeg; };");
  Serial.println("  static const LatchAngles LATCH_ANGLES[] = {");
  for (size_t i = 0; i < NL; i++) {
    char b[110];
    snprintf(b, sizeof(b), "      {\"%s\", %u, %d, %d},", LATCH[i].mqtt,
             (unsigned)LATCH[i].pin, st[i].unlockedDeg, st[i].lockedDeg);
    Serial.println(b);
  }
  Serial.println("  };");
  char b[80];
  snprintf(b, sizeof(b), "  // pulse range %lu - %lu us at %lu Hz",
           (unsigned long)minUs, (unsigned long)maxUs, (unsigned long)SERVO_HZ);
  Serial.println(b);
  Serial.println();
  Serial.println("  these live in RAM only - write them down before you reset the board");
  Serial.println();
}

static void help() {
  Serial.println();
  Serial.println("  commands                                  active servo is marked > in 's'");
  Serial.println("    ?       this help");
  Serial.println("    e       enable PWM  (servos jump to their target - arms off first)");
  Serial.println("    x       disable PWM (servos go limp)");
  Serial.println("    1 2     choose which servo the movement commands act on");
  Serial.println("    a<deg>  move the active servo to an angle, e.g. a90");
  Serial.println("    + -     nudge the active servo by the step");
  Serial.println("    [ ]     step smaller / larger  (1, 2, 5, 10, 15 deg)");
  Serial.println("    w       slow sweep 30-150-30 to find where the arm catches");
  Serial.println("    u       save the current angle as this door's UNLOCKED position");
  Serial.println("    k       save the current angle as this door's LOCKED position");
  Serial.println("    o       go to the saved unlocked angle (interlock applies)");
  Serial.println("    c       go to the saved locked angle");
  Serial.println("    t       cycle the active door: unlock, hold, lock");
  Serial.println("    s       status table");
  Serial.println("    p       print the saved angles ready to paste into firmware");
  Serial.println("    r<a>-<b> set the pulse range in us, e.g. r500-2400");
  Serial.println();
}

static void command() {
  const int ch = Serial.read();
  switch (ch) {
    case '?': help(); break;
    case 'e': case 'E': enablePwm(); break;
    case 'x': case 'X': disablePwm(); break;
    case 's': case 'S': status(); break;
    case 'p': case 'P': printTable(); break;
    case 'w': case 'W': sweep(active); break;
    case 't': case 'T': cycle(active); break;
    case 'o': case 'O': gotoSaved(active, true); break;
    case 'c': case 'C': gotoSaved(active, false); break;
    case 'a': case 'A': moveTo(active, (int)Serial.parseInt(), nullptr); break;
    case '+': moveTo(active, st[active].target + step, nullptr); break;
    case '-': moveTo(active, st[active].target - step, nullptr); break;
    case '[': case ']': {
      static const int STEPS[] = {1, 2, 5, 10, 15};
      int idx = 2;
      for (int i = 0; i < 5; i++) if (STEPS[i] == step) idx = i;
      idx += (ch == ']') ? 1 : -1;
      if (idx < 0) idx = 0;
      if (idx > 4) idx = 4;
      step = STEPS[idx];
      Serial.print("  step = ");
      Serial.print(step);
      Serial.println(" deg");
      break;
    }
    case 'u': case 'U':
      st[active].unlockedDeg = st[active].target;
      Serial.print("  ");
      Serial.print(LATCH[active].mqtt);
      Serial.print(" unlocked angle = ");
      Serial.println(st[active].unlockedDeg);
      break;
    case 'k': case 'K':
      st[active].lockedDeg = st[active].target;
      Serial.print("  ");
      Serial.print(LATCH[active].mqtt);
      Serial.print(" locked angle = ");
      Serial.println(st[active].lockedDeg);
      break;
    case 'r': case 'R': {
      const long a = Serial.parseInt();
      const long b = Serial.parseInt();   // the '-' separates them
      const long hi = (b < 0) ? -b : b;
      if (a >= 300 && a < hi && hi <= 3000) {
        minUs = (uint32_t)a;
        maxUs = (uint32_t)hi;
        Serial.print("  pulse range = ");
        Serial.print(minUs);
        Serial.print(" - ");
        Serial.print(maxUs);
        Serial.println(" us");
        for (size_t i = 0; i < NL; i++) applyTarget(i);
      } else {
        Serial.println("  range must be 300..3000 us and low < high, e.g. r500-2400");
      }
      break;
    }
    case '1': case '2': case '3': case '4': {
      const size_t i = (size_t)(ch - '1');
      if (i >= NL) { Serial.println("  no such servo in this build"); break; }
      active = i;
      Serial.print("  active servo = ");
      Serial.print(LATCH[active].tag);
      Serial.print(' ');
      Serial.println(LATCH[active].mqtt);
      break;
    }
    default: break;
  }
}

// ---------------------------------------------------------------- lifecycle --
void setup() {
  Serial.begin(115200);
  const uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 3000) delay(10);
  delay(200);

  for (size_t i = 0; i < NL; i++) pinMode(LATCH[i].pin, INPUT);  // idle, not driven

  Serial.println();
  Serial.println("========================================================================");
  Serial.println(" Anti-Fanum Tax Vault - servo latch bring-up test");
  Serial.println(" ESP32-S3, direct GPIO PWM, no PCA9685, no libraries");
  Serial.println("========================================================================");
  Serial.println();
  Serial.println("  PWM IS OFF. Nothing moves until you type 'e'.");
  Serial.println("  Take the bolt arms off the splines before you enable it.");
  Serial.println();
  Serial.println("  wiring");
  Serial.println("    servo signal (orange)  -> the GPIO in the table below");
  Serial.println("    servo +      (red)     -> its own 5 V supply, NEVER the board's 5V pin");
  Serial.println("    servo -      (brown)   -> that supply's ground AND the ESP32's ground");
  Serial.println("    470-1000 uF across the supply, close to the servos");
  Serial.println();
  Serial.println("   #  tag  mqtt     pin");
  for (size_t i = 0; i < NL; i++) {
    char b[64];
    snprintf(b, sizeof(b), "   %u  %-3s  %-6s  %3u", (unsigned)(i + 1),
             LATCH[i].tag, LATCH[i].mqtt, (unsigned)LATCH[i].pin);
    Serial.println(b);
  }
  Serial.println();
  Serial.println("  suggested order: x (stay off) -> fit nothing -> e -> a90 -> fit the arm");
  Serial.println("  -> w to find the travel -> u and k to save the two angles -> t to cycle");
  help();
}

void loop() {
  if (Serial.available()) command();
}
