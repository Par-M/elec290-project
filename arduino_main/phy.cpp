// phy.cpp
// ELEC 290 — IR Physical Layer for Uno WiFi Rev2 / Uno R3
// Manchester encoding/decoding at 1 kbit/s over a 38 kHz carrier.
// See phy.hpp for the hardware description and timing rationale.

#include "phy.hpp"

// ============================================================================
// ISR = "Interrupt Service Routine": a tiny function the hardware calls
// automatically when the RX pin changes state. It must be very fast.
//
// MEMORY-SAVING DESIGN (critical on the Uno R3's 2 KB of SRAM):
// Each edge is stored in ONE BYTE, not a 16-bit word:
//   bits 0..6 = time since previous edge in units of 100 µs (0..12700 µs)
//   bit 7     = pin level AFTER the edge (1 = HIGH, 0 = LOW)
//
// A half-bit is 500 µs = 5 units; a full bit is 1000 µs = 10 units. These
// small numbers give plenty of tolerance for clock jitter. The 100 µs scale
// is fine because our decoder only distinguishes ~500 µs from ~1000 µs.
//
// MAX_EDGES = 512. A full 47-byte packet is 24+8+47*8 = 408 Manchester bits.
// Every bit has a mid-bit edge, and a second edge appears at the boundary when
// two adjacent bits are equal. With random ciphertext that averages ~1.5 edges
// per bit, i.e. ~600 edges for a FULL packet. So 512 is comfortable for short
// messages but a maximum-length payload can overflow the buffer. Do NOT shrink
// this further: the real fix for full-length messages is a streaming decoder
// that decodes inside the ISR instead of storing edges. The exact frame gap is
// still tracked by a separate 32-bit timestamp.
//
// `static` = private to this .cpp. `volatile` = "may change inside an interrupt;
// never cache in a register". The buffers are global because an ISR cannot
// easily receive a `this` pointer, and there is only one receiver.
// ============================================================================
#define MAX_EDGES          512
#define EDGE_LEVEL_BIT     0x80
#define EDGE_INTERVAL_MASK 0x7F
#define EDGE_SCALE_US      100UL

static volatile uint8_t _edges[MAX_EDGES];
static volatile uint16_t _edgeCount  = 0;
static volatile uint32_t _lastEdgeUs = 0;

// The ISR cannot capture `this`, so keep the RX pin number in a global too.
static uint8_t _rxPinISR = PHY_RX_PIN;

// Called by hardware on every CHANGE of the TSOP output pin.
static void TSOP_ISR() {
    uint32_t now      = micros();
    uint32_t interval = now - _lastEdgeUs;
    uint16_t idx      = _edgeCount;
    if (idx < MAX_EDGES) {
        // Convert µs to 100 µs units, clamped to 7 bits so the level bit is
        // never overwritten. Long gaps (noise) simply store as 127.
        uint16_t units = (uint16_t)(interval / EDGE_SCALE_US);
        if (units > EDGE_INTERVAL_MASK) units = EDGE_INTERVAL_MASK;
        uint8_t packed = (uint8_t)units;
        if (digitalRead(_rxPinISR) == HIGH) packed |= EDGE_LEVEL_BIT;
        _edges[idx] = packed;
        _edgeCount  = idx + 1;
    }
    _lastEdgeUs = now;
}

// ============================================================================
// Constructor & begin
// ============================================================================
PHY::PHY(uint8_t txPin, uint8_t rxPin) : _txPin(txPin), _rxPin(rxPin) {}

void PHY::begin() {
    pinMode(_txPin, OUTPUT);
    pinMode(_rxPin, INPUT);  // TSOP has an open-collector output with pull-up

    // No analogWriteFrequency() here: that function is R4-only and is not
    // available on the AVR boards. tone()/noTone() below produce the 38 kHz
    // carrier on both the Rev2 and the R3.
    _carrierOff();

    _rxPinISR = _rxPin;

    // Seed the pseudo-random generator from two floating analog inputs plus
    // the microsecond clock, so backoff delays differ between the two boards.
    randomSeed(analogRead(A0) ^ analogRead(A1) ^ (uint32_t)micros());

    enableRx();
}

void PHY::enableRx() {
    noInterrupts();          // critical section: update shared variables safely
    _edgeCount  = 0;
    _lastEdgeUs = micros();
    interrupts();
    attachInterrupt(digitalPinToInterrupt(_rxPin), TSOP_ISR, CHANGE);
}

void PHY::disableRx() {
    detachInterrupt(digitalPinToInterrupt(_rxPin));
}

// ============================================================================
// Carrier helpers
// ============================================================================
// tone() starts a 50%-duty square wave on the pin using a hardware timer.
// noTone() stops it and leaves the pin LOW, which switches the LED off.
// Calling these every 500 µs is cheap enough for our 1 kbit/s bit rate.
void PHY::_carrierOn()  { tone(_txPin, PHY_CARRIER_HZ); }
void PHY::_carrierOff() { noTone(_txPin); }

// ============================================================================
// Manchester transmit
//
// Bit 1: carrier ON first half, OFF second half -> TSOP LOW then HIGH.
// Bit 0: carrier OFF first half, ON second half -> TSOP HIGH then LOW.
//
// Half-cells are timed against micros() on a fixed schedule, NOT with
// delayMicroseconds(). delayMicroseconds() counts CPU cycles, and while the
// carrier is on, tone()'s timer interrupt fires ~76,000 times a second and
// steals those cycles, so "500 us" carrier-on halves ran far longer than the
// carrier-off halves and the receiver misread short cells as long ones.
// micros() keeps true time regardless, and the fixed schedule also absorbs
// the time tone()/noTone() themselves take.
// ============================================================================
static uint32_t _halfDeadline;   // when the current half-cell ends, in micros()

static void _waitHalf() {
    _halfDeadline += PHY_HALF_BIT_US;
    while ((int32_t)(micros() - _halfDeadline) < 0) { /* busy-wait */ }
}

void PHY::_sendBit(bool one) {
    if (one) {
        _carrierOn();  _waitHalf();
        _carrierOff(); _waitHalf();
    } else {
        _carrierOff(); _waitHalf();
        _carrierOn();  _waitHalf();
    }
}

// Send the most-significant BIT first (i = 7 down to 0). Shifting right by i
// moves the wanted bit into position 0; `& 1` keeps only that bit.
void PHY::_sendByte(uint8_t b) {
    for (int8_t i = 7; i >= 0; --i)
        _sendBit((b >> i) & 1);
}

void PHY::send(const uint8_t *buf, uint8_t len) {
    // Half-duplex: detach the receiver so we don't "hear" our own LED.
    // Do NOT call noInterrupts() here. tone() generates the 38 kHz carrier by
    // toggling D9 inside a timer ISR. If global interrupts are off, D9 stays
    // constant and the other board never sees a carrier. The ISR adds only a
    // few microseconds of jitter, which is tiny compared with our 500 us
    // half-bit, so Manchester timing remains accurate.
    disableRx();

    _halfDeadline = micros();   // start of the first half-cell

    // Preamble 0,1,0,1... lets the TSOP AGC settle (`i & 1` gives 0,1,0,1...).
    for (uint8_t i = 0; i < PHY_PREAMBLE_BITS; i++)
        _sendBit(i & 1);

    // Sync byte 0x7E: an alternating preamble can never contain 01111110,
    // so the receiver can use it as an unambiguous frame delimiter.
    _sendByte(PHY_SYNC_BYTE);

    for (uint8_t i = 0; i < len; i++)
        _sendByte(buf[i]);

    _carrierOff();           // end with the channel idle

    // No interrupts() call is needed: global interrupts were never disabled.

    // Wait 3 ms: TSOP AGC recovers and our own receiver stops seeing echoes.
    delay(3);

    enableRx();              // clear edge buffer and arm interrupt for the ACK
}

// ============================================================================
// Channel sense (listen-before-talk)
// ============================================================================
bool PHY::isIdle(uint32_t idleUs) {
    uint32_t start = micros();
    while ((uint32_t)(micros() - start) < idleUs) {
        if (digitalRead(_rxPin) == LOW) return false;   // carrier detected
    }
    return true;
}

// ============================================================================
// recv — non-blocking frame receiver
// ============================================================================
uint8_t PHY::recv(uint8_t *buf, uint8_t maxLen) {
    uint16_t count;
    uint32_t lastEdge;

    // Take a consistent snapshot of the ISR-owned variables.
    noInterrupts();
    count    = _edgeCount;
    lastEdge = _lastEdgeUs;
    interrupts();

    if (count == 0) return 0;

    // A frame is complete only after PHY_FRAME_GAP_US of silence.
    if ((uint32_t)(micros() - lastEdge) < PHY_FRAME_GAP_US) return 0;

    uint8_t decoded = _manchesterDecode(buf, maxLen);

#if PHY_DEBUG
    // Debug: what the receiver actually measured for this frame. Intervals are
    // in 100 us units: a healthy frame shows almost everything at ~5 (short)
    // and ~10 (long). Anything else means the bit timing is off.
    if (count > 20) {
        uint8_t hist[17] = {0};   // units 0..15, plus 16 = "16 or more"
        for (uint16_t i = 1; i < count; i++) {
            uint8_t u = _edges[i] & EDGE_INTERVAL_MASK;
            if (u > 16) u = 16;
            if (hist[u] < 255) hist[u]++;
        }
        Serial.print(F("PHY edges=")); Serial.print(count);
        Serial.print(F(" bytes=")); Serial.print(decoded);
        Serial.print(F(" |"));
        for (uint8_t u = 0; u <= 16; u++) {
            if (!hist[u]) continue;
            Serial.print(' '); Serial.print(u); Serial.print(':'); Serial.print(hist[u]);
        }
        Serial.print(F(" | hdr"));
        for (uint8_t i = 0; i < decoded && i < 7; i++) {
            Serial.print(' '); if (buf[i] < 0x10) Serial.print('0'); Serial.print(buf[i], HEX);
        }
        Serial.println();
    }
#endif

    enableRx();   // reset edge buffer and re-arm the ISR
    return decoded;
}

// ============================================================================
// Manchester decoder
//
// Classifying intervals (H = 500 µs, tolerance ±250 µs):
//   SHORT ≈ 500 µs  : a boundary between bits; mid-bit edge comes next
//   LONG  ≈ 1000 µs : a direct mid-bit transition
//   other           : noise -> reset decoder state
//
// Decoded bits are shifted into an 8-bit window until it equals the sync byte
// 0x7E; every bit after that is packed into bytes written straight to the
// caller's buffer. The alternating preamble can never contain 0x7E.
// ============================================================================
uint8_t PHY::_manchesterDecode(uint8_t *buf, uint8_t maxLen) {
    uint16_t count;
    noInterrupts();
    count = _edgeCount;
    interrupts();

    if (count < 4) return 0;

    // Thresholds in 100 µs units (see EDGE_SCALE_US above):
    //   SHORT ~500 µs -> 3..7 units, LONG ~1000 µs -> 8..12 units.
    // The gap between 7 and 8 gives the decoder plenty of timing tolerance.
    const uint8_t SHORT_LO = 3;
    const uint8_t SHORT_HI = 7;
    const uint8_t LONG_LO  = 8;
    const uint8_t LONG_HI  = 12;

    // Hunt for the sync byte BIT BY BIT, then assemble the following bits into
    // bytes. Grouping into bytes first (and searching those) only works if the
    // number of preamble bits we happened to catch is a multiple of 8, which
    // depends on how many edges the TSOP missed while its AGC settled.
    uint8_t nBytes = 0;
    uint8_t shift = 0;          // last 8 bits seen, used to spot the sync byte
    bool synced = false;
    uint8_t currentByte = 0;
    uint8_t bitsInByte = 0;
    bool needMid = false;

    // Skip edge[0]: its interval is measured from when the ISR was armed,
    // not from a real previous edge.
    for (uint16_t i = 1; i < count && nBytes < maxLen; i++) {
        uint8_t packed   = _edges[i];
        uint8_t interval = packed & EDGE_INTERVAL_MASK;
        uint8_t level    = (packed & EDGE_LEVEL_BIT) ? HIGH : LOW;

        bool isShort = (interval >= SHORT_LO && interval <= SHORT_HI);
        bool isLong  = (interval >= LONG_LO  && interval <= LONG_HI);

        if (!isShort && !isLong) {
            needMid = false;   // noise: discard partial state
            continue;
        }

        if (needMid || isLong) {
            // Mid-bit edge. The level AFTER it gives the bit value:
            // HIGH -> second half was a gap -> bit 1.
            uint8_t bit = (level == HIGH) ? 1 : 0;
            needMid = false;
            if (!synced) {
                // The alternating preamble never contains 0x7E, so the first
                // match is the real sync byte.
                shift = (uint8_t)((shift << 1) | bit);
                if (shift == PHY_SYNC_BYTE) synced = true;
                continue;
            }
            currentByte = (uint8_t)((currentByte << 1) | bit);
            if (++bitsInByte == 8) {
                buf[nBytes++] = currentByte;   // any trailing partial byte is ignored
                currentByte = 0;
                bitsInByte = 0;
            }
        } else {
            needMid = true;    // SHORT boundary: mid-bit edge is next
        }
    }
    return nBytes;
}
