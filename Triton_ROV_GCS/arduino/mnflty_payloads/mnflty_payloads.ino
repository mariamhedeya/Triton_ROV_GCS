/*
 * MNFLTY payload controller (R25) - Triton ROV
 *
 * Two servo grippers + two H-bridge pumps, driven by binary frames from the
 * bottomside bridge (see docs/PHASE3_DESIGN.md).
 *
 * Frame: 0xA5 | LEN | TYPE | SEQ | DATA... | CRC16-hi | CRC16-lo
 *   LEN   = bytes in TYPE+SEQ+DATA (2..18)
 *   CRC16 = CCITT-FALSE (poly 0x1021, init 0xFFFF) over LEN..DATA
 *
 * Safety: if no valid frame arrives for WATCHDOG_MS, pumps are stopped and
 * grippers hold position. The next heartbeat reply reports the trip.
 *
 * Board: Uno/Nano/Mega, 115200 baud over USB serial.
 * Note: opening the serial port resets most Arduinos; the bridge waits
 * ~2 s after connecting for the bootloader.
 */

#include <Servo.h>

// ---------------- Pin map (edit for your wiring) ----------------
const uint8_t GRIPPER_PIN[2] = {9, 10};
const uint8_t PUMP_PWM_PIN[2] = {5, 6};   // PWM-capable
const uint8_t PUMP_DIR_PIN[2] = {4, 7};

// ---------------- Tunables ----------------
const long BAUD = 115200;
const int GRIP_OPEN_DEG = 20;
const int GRIP_CLOSED_DEG = 140;
const int GRIP_STEP_DEG = 3;
const unsigned long GRIP_STEP_MS = 15;
const unsigned long WATCHDOG_MS = 2000;
const unsigned long RX_TIMEOUT_MS = 50;   // abandon a half-received frame

// ---------------- Protocol constants ----------------
const uint8_t SOF = 0xA5;
const uint8_t MAX_DATA = 16;
const uint8_t MAX_LEN = 2 + MAX_DATA;

const uint8_t T_COMMAND = 0x01, T_ACK = 0x02, T_NACK = 0x03,
              T_HEARTBEAT = 0x04, T_HEARTBEAT_REPLY = 0x05;

const uint8_t P_GRIPPER_A = 1, P_GRIPPER_B = 2, P_PUMP_A = 3, P_PUMP_B = 4;

const uint8_t A_OPEN = 0x01, A_CLOSE = 0x02, A_STOP = 0x03,
              A_FORWARD = 0x10, A_REVERSE = 0x11;

const uint8_t E_BAD_CRC = 1, E_BAD_LENGTH = 2, E_UNKNOWN_TYPE = 3,
              E_UNKNOWN_PAYLOAD = 4, E_UNKNOWN_ACTION = 5,
              E_NOT_SUPPORTED = 6, E_BAD_PARAM = 7;

const uint8_t FLAG_WATCHDOG_TRIPPED = 0x01;

// ---------------- State ----------------
Servo grippers[2];
int gripCurrent[2], gripTarget[2];
unsigned long lastGripStep = 0;

int pumpSpeed[2] = {0, 0};     // 0..100
bool pumpForward[2] = {true, true};

unsigned long lastValidFrame = 0;
bool watchdogActive = false;       // currently in tripped state
bool watchdogReport = false;       // latched until reported in a reply

enum RxState { WAIT_SOF, WAIT_LEN, WAIT_BODY };
RxState rxState = WAIT_SOF;
uint8_t rxBuf[MAX_LEN + 2];
uint8_t rxLen = 0, rxIdx = 0;
unsigned long lastRxByte = 0;

// ---------------- CRC ----------------
uint16_t crc16Update(uint16_t crc, uint8_t b) {
  crc ^= (uint16_t)b << 8;
  for (uint8_t i = 0; i < 8; i++)
    crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
  return crc;
}

// ---------------- Sending ----------------
void sendFrame(uint8_t type, uint8_t seq, const uint8_t *data, uint8_t dlen) {
  uint8_t len = 2 + dlen;
  uint16_t crc = 0xFFFF;
  crc = crc16Update(crc, len);
  crc = crc16Update(crc, type);
  crc = crc16Update(crc, seq);
  for (uint8_t i = 0; i < dlen; i++) crc = crc16Update(crc, data[i]);

  uint8_t out[4 + MAX_DATA + 2];
  uint8_t n = 0;
  out[n++] = SOF; out[n++] = len; out[n++] = type; out[n++] = seq;
  for (uint8_t i = 0; i < dlen; i++) out[n++] = data[i];
  out[n++] = crc >> 8; out[n++] = crc & 0xFF;
  Serial.write(out, n);
}

void sendAck(uint8_t seq, uint8_t payload, uint8_t action) {
  uint8_t d[2] = {payload, action};
  sendFrame(T_ACK, seq, d, 2);
}

void sendNack(uint8_t seq, uint8_t error, uint8_t payload, uint8_t action) {
  uint8_t d[3] = {error, payload, action};
  sendFrame(T_NACK, seq, d, 3);
}

// ---------------- Payload control ----------------
uint8_t activeMask() {
  uint8_t mask = 0;
  for (uint8_t i = 0; i < 2; i++) {
    if (gripCurrent[i] != gripTarget[i]) mask |= (1 << i);        // moving
    if (pumpSpeed[i] > 0) mask |= (1 << (i + 2));
  }
  return mask;
}

void setPump(uint8_t i, bool forward, int speed) {
  if (speed > 0 && pumpSpeed[i] > 0 && forward != pumpForward[i]) {
    analogWrite(PUMP_PWM_PIN[i], 0);   // dead time before reversing
    delay(30);
  }
  pumpForward[i] = forward;
  pumpSpeed[i] = speed;
  digitalWrite(PUMP_DIR_PIN[i], forward ? HIGH : LOW);
  analogWrite(PUMP_PWM_PIN[i], map(speed, 0, 100, 0, 255));
}

void stopAll() {
  for (uint8_t i = 0; i < 2; i++) {
    setPump(i, pumpForward[i], 0);
    gripTarget[i] = gripCurrent[i];
  }
}

void updateGrippers() {
  if (millis() - lastGripStep < GRIP_STEP_MS) return;
  lastGripStep = millis();
  for (uint8_t i = 0; i < 2; i++) {
    if (gripCurrent[i] == gripTarget[i]) continue;
    int diff = gripTarget[i] - gripCurrent[i];
    if (abs(diff) <= GRIP_STEP_DEG) gripCurrent[i] = gripTarget[i];
    else gripCurrent[i] += (diff > 0) ? GRIP_STEP_DEG : -GRIP_STEP_DEG;
    grippers[i].write(gripCurrent[i]);
  }
}

void handleCommand(uint8_t seq, const uint8_t *d, uint8_t dlen) {
  if (dlen != 3) { sendNack(seq, E_BAD_LENGTH, 0, 0); return; }
  uint8_t payload = d[0], action = d[1], param = d[2];

  if (payload < P_GRIPPER_A || payload > P_PUMP_B) {
    sendNack(seq, E_UNKNOWN_PAYLOAD, payload, action); return;
  }
  bool known = action == A_OPEN || action == A_CLOSE || action == A_STOP ||
               action == A_FORWARD || action == A_REVERSE;
  if (!known) { sendNack(seq, E_UNKNOWN_ACTION, payload, action); return; }

  bool isGripper = payload <= P_GRIPPER_B;
  uint8_t i = isGripper ? payload - P_GRIPPER_A : payload - P_PUMP_A;

  if (isGripper) {
    if (action == A_OPEN) gripTarget[i] = GRIP_OPEN_DEG;
    else if (action == A_CLOSE) gripTarget[i] = GRIP_CLOSED_DEG;
    else if (action == A_STOP) gripTarget[i] = gripCurrent[i];
    else { sendNack(seq, E_NOT_SUPPORTED, payload, action); return; }
  } else {
    if (action == A_STOP) setPump(i, pumpForward[i], 0);
    else if (action == A_FORWARD || action == A_REVERSE) {
      if (param > 100) { sendNack(seq, E_BAD_PARAM, payload, action); return; }
      setPump(i, action == A_FORWARD, param);
    } else { sendNack(seq, E_NOT_SUPPORTED, payload, action); return; }
  }
  sendAck(seq, payload, action);
}

void handleFrame(uint8_t type, uint8_t seq, const uint8_t *d, uint8_t dlen) {
  lastValidFrame = millis();
  watchdogActive = false;

  if (type == T_HEARTBEAT) {
    uint8_t reply[2] = {activeMask(), (uint8_t)(watchdogReport ? FLAG_WATCHDOG_TRIPPED : 0)};
    watchdogReport = false;
    sendFrame(T_HEARTBEAT_REPLY, seq, reply, 2);
  } else if (type == T_COMMAND) {
    handleCommand(seq, d, dlen);
  } else {
    sendNack(seq, E_UNKNOWN_TYPE, 0, 0);
  }
}

// ---------------- Receiving ----------------
void rxByte(uint8_t b) {
  lastRxByte = millis();
  switch (rxState) {
    case WAIT_SOF:
      if (b == SOF) rxState = WAIT_LEN;
      break;
    case WAIT_LEN:
      if (b < 2 || b > MAX_LEN) {
        sendNack(0, E_BAD_LENGTH, 0, 0);
        rxState = (b == SOF) ? WAIT_LEN : WAIT_SOF;
      } else {
        rxLen = b; rxIdx = 0; rxState = WAIT_BODY;
      }
      break;
    case WAIT_BODY:
      rxBuf[rxIdx++] = b;
      if (rxIdx == rxLen + 2) {
        uint16_t crc = crc16Update(0xFFFF, rxLen);
        for (uint8_t i = 0; i < rxLen; i++) crc = crc16Update(crc, rxBuf[i]);
        uint16_t got = ((uint16_t)rxBuf[rxLen] << 8) | rxBuf[rxLen + 1];
        if (crc == got) handleFrame(rxBuf[0], rxBuf[1], rxBuf + 2, rxLen - 2);
        else sendNack(0, E_BAD_CRC, 0, 0);
        rxState = WAIT_SOF;
      }
      break;
  }
}

// ---------------- Arduino entry points ----------------
void setup() {
  Serial.begin(BAUD);
  for (uint8_t i = 0; i < 2; i++) {
    pinMode(PUMP_PWM_PIN[i], OUTPUT);
    pinMode(PUMP_DIR_PIN[i], OUTPUT);
    analogWrite(PUMP_PWM_PIN[i], 0);
    gripCurrent[i] = gripTarget[i] = GRIP_OPEN_DEG;
    grippers[i].attach(GRIPPER_PIN[i]);
    grippers[i].write(GRIP_OPEN_DEG);
  }
  lastValidFrame = millis();
}

void loop() {
  while (Serial.available() > 0) rxByte((uint8_t)Serial.read());

  if (rxState != WAIT_SOF && millis() - lastRxByte > RX_TIMEOUT_MS)
    rxState = WAIT_SOF;

  if (!watchdogActive && millis() - lastValidFrame > WATCHDOG_MS) {
    watchdogActive = true;
    watchdogReport = true;
    stopAll();
  }

  updateGrippers();
}
