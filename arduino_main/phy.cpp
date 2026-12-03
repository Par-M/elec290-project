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
// The decoder only needs to know whether each gap was SHORT (~500 us),
// LONG (~1000 us) or neither, plus the pin level after the edge. So the ISR
// classifies the gap itself and stores each edge in HALF A BYTE (a nibble):
//   bits 0..1 = class (EDGE_NOISE / EDGE_SHORT / EDGE_LONG)
//   bit 2     = pin level AFTER the edge (1 = HIGH, 0 = LOW)
// Two edges share each byte, so 512 bytes hold 1024 edges.
//
// A full 47-byte packet is 24+8+47*8 = 408 Manchester bits. Every bit has a
// mid-bit edge, plus a boundary edge when two adjacent bits are equal, so the
// worst case is 816 edges (~600 for typical ciphertext). 1024 covers it.
//
// `static` = private to this .cpp. `volatile` = "may change inside an interrupt;
// never cache in a register". The buffers are global because an ISR cannot
// easily receive a `this` pointer, and there is only one receiver.
// ============================================================================
#define MAX_EDGES      1024
#define EDGE_NOISE     0
#define EDGE_SHORT     1
#define EDGE_LONG      2
#define EDGE_CLASS     0x3
#define EDGE_LEVEL_BIT 0x4

// Gap limits in us. SHORT ~500 us -> 300..799, LONG ~1000 us -> 800..1299.
// The split at 800 gives the decoder plenty of timing tolerance.
#define SHORT_MIN_US   300UL
#define LONG_MIN_US    800UL
#define LONG_MAX_US    1300UL

static volatile uint8_t  _edges[MAX_EDGES / 2];
static volatile uint16_t _edgeCount  = 0;
static volatile uint32_t _lastEdgeUs = 0;

#if PHY_DEBUG
// Raw gap lengths in 100 us units (0..15, 16 = "16 or more") for the debug
// line in recv(). The edge buffer no longer keeps the exact timings.
static volatile uint8_t _hist[17];
#endif

// The ISR cannot capture `this`, so keep the RX pin number in a global too.
static uint8_t _rxPinISR = PHY_RX_PIN;

// Called by hardware on every CHANGE of the TSOP output pin.
static void TSOP_ISR() {
    uint32_t now      = micros();
    uint32_t interval = now - _lastEdgeUs;
    uint16_t idx      = _edgeCount;
    if (idx < MAX_EDGES) {
        uint8_t nib = EDGE_NOISE;
        if (interval >= SHORT_MIN_US && interval < LONG_MIN_US)     nib = EDGE_SHORT;
        else if (interval >= LONG_MIN_US && interval < LONG_MAX_US) nib = EDGE_LONG;
        if (digitalRead(_rxPinISR) == HIGH) nib |= EDGE_LEVEL_BIT;
        // Even edges take the low nibble (and clear the stale high one),
        // odd edges fill the high nibble of the same byte.
        if (idx & 1) _edges[idx >> 1] |= (uint8_t)(nib << 4);
        else         _edges[idx >> 1]  = nib;
        _edgeCount = idx + 1;
#if PHY_DEBUG
        uint8_t u = (interval >= 1600UL) ? 16 : (uint8_t)(interval / 100UL);
        if (_hist[u] < 255) _hist[u]++;
#endif
    }
    _lastEdgeUs = now;
}

// Read edge i back out of the packed buffer.
static inline uint8_t _edgeAt(uint16_t i) {
    uint8_t b = _edges[i >> 1];
    return (i & 1) ? (b >> 4) : (b & 0x0F);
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
#if PHY_DEBUG
    memset((void *)_hist, 0, sizeof(_hist));
#endif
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
    // edges=1024 means the buffer filled and the frame was cut short.
    if (count > 20) {
        Serial.print(F("PHY edges=")); Serial.print(count);
        Serial.print(F(" bytes=")); Serial.print(decoded);
        Serial.print(F(" |"));
        for (uint8_t u = 0; u <= 16; u++) {
            if (!_hist[u]) continue;
            Serial.print(' '); Serial.print(u); Serial.print(':'); Serial.print(_hist[u]);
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
// Intervals were already classified by the ISR (H = 500 µs):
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
        uint8_t nib   = _edgeAt(i);
        uint8_t level = (nib & EDGE_LEVEL_BIT) ? HIGH : LOW;

        bool isShort = (nib & EDGE_CLASS) == EDGE_SHORT;
        bool isLong  = (nib & EDGE_CLASS) == EDGE_LONG;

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
