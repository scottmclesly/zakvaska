// Both kinds of sensor are asked together and read together CONVERSION_MS
// later, and loop() is never held up waiting for either: the air sensor
// needs at most 85 ms to measure and a DS18B20 up to 750.
#include "sensors.h"

#include <Arduino.h>
#include <DallasTemperature.h>
#include <OneWire.h>
#include <Wire.h>

#include "config.h"
#include "pins.h"
#include "probes.h"
#include "airsensor.h"

namespace sensors {

namespace {

OneWire one_wire(PIN_ONEWIRE);
DallasTemperature dallas(&one_wire);

uint8_t roms[MAX_PROBES][probes::ROM_LEN];
size_t found = 0;
std::vector<uint8_t> i2c_seen;
bool bus_ok = true;
airsensor::Kind air_kind = airsensor::Kind::NONE;
uint8_t air_address = 0;
bool air_ok = false;       // the last reading came back whole
bool air_asked = false;
int air_misses = 0;        // readings in a row that did not
constexpr int AIR_MISSES_TO_LOSE = 3;

bool converting = false;
uint32_t next_read_ms = 1000;   // the first reading, a second after boot
uint32_t asked_ms = 0;
uint32_t next_scan_ms = PROBE_RESCAN_MS;

bool due(uint32_t now, uint32_t when) { return static_cast<int32_t>(now - when) >= 0; }

// Whatever is on the bus now. A probe is known by its ROM, so one that was
// plugged in since the last search simply appears in the next reading, and
// one that was pulled out stops being asked.
void scan() {
    dallas.begin();
    found = 0;
    const uint8_t count = dallas.getDeviceCount();
    for (uint8_t i = 0; i < count && found < MAX_PROBES; i++) {
        DeviceAddress rom;
        if (!dallas.getAddress(rom, i)) continue;  // checks the ROM's own CRC
        memcpy(roms[found++], rom, probes::ROM_LEN);
    }
}

// Both lines high with only pull-ups on them, as an idle bus must be. A
// line held low (a cable on the wrong pin, a short) would make every
// address in a scan wait out its timeout, so the scan is not tried.
bool bus_idle() {
    Wire.end();
    pinMode(PIN_I2C_SDA, INPUT_PULLUP);
    pinMode(PIN_I2C_SCL, INPUT_PULLUP);
    delay(2);
    // A device left half way through a byte (its master restarted under it)
    // holds SDA low until it is clocked to the end: the standard recovery is
    // up to nine clocks, then a STOP. Only SCL is driven, and only while SDA
    // is stuck; with SCL itself held low there is nothing to be done here.
    for (int i = 0; i < 9 && digitalRead(PIN_I2C_SDA) == LOW && digitalRead(PIN_I2C_SCL) == HIGH; i++) {
        pinMode(PIN_I2C_SCL, OUTPUT);
        digitalWrite(PIN_I2C_SCL, LOW);
        delayMicroseconds(10);
        pinMode(PIN_I2C_SCL, INPUT_PULLUP);
        delayMicroseconds(10);
    }
    if (digitalRead(PIN_I2C_SDA) == HIGH && digitalRead(PIN_I2C_SCL) == HIGH) {
        pinMode(PIN_I2C_SDA, OUTPUT);  // STOP: SDA rises while SCL is high
        digitalWrite(PIN_I2C_SDA, LOW);
        delayMicroseconds(10);
        pinMode(PIN_I2C_SDA, INPUT_PULLUP);
        delayMicroseconds(10);
    }
    const bool idle = digitalRead(PIN_I2C_SDA) == HIGH && digitalRead(PIN_I2C_SCL) == HIGH;
    // The Vision AI hands frames over 250 bytes at a time; the core's
    // buffer is 128 unless told otherwise.
    Wire.setBufferSize(300);
    Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 400000);
    Wire.setTimeOut(50);  // a sensor that is not there costs this, not a hung loop
    return idle;
}

// One DHT22 reading, bit by bit: about 5 ms with interrupts held off,
// because a bit is told apart by a high of 26 us (0) or 70 us (1).
// Returns false if it did not answer, or the edges came at the wrong times.
//
// The DHT22 may be on its own pin (PIN_DHT) or plugged into the Vision AI's
// Grove port, whose yellow wire is the bus's SCL (D5). On SCL it is read
// between I2C transfers: with SDA left high, the start pulse and its answer
// are only SCL moving, never a START or STOP, so the Vision AI takes no notice.
// The bus is checked and recovered afterwards all the same.
int dht_pin = PIN_DHT;

bool dht_read_on(int pin, uint8_t bytes[airsensor::DHT_BYTES]);

bool dht_read(uint8_t bytes[airsensor::DHT_BYTES]) {
    if (dht_pin != PIN_I2C_SCL) return dht_read_on(dht_pin, bytes);
    Wire.end();
    const bool ok = dht_read_on(dht_pin, bytes);
    bus_ok = bus_idle();
    return ok;
}

bool dht_read_on(int pin, uint8_t bytes[airsensor::DHT_BYTES]) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, LOW);
    delay(2);  // the start signal: at least 1 ms
    // Waits while the line is at `level`, up to `limit_us`; how long it was,
    // or -1 if it never changed.
    auto held = [pin](int level, uint32_t limit_us) -> int32_t {
        const uint32_t t0 = micros();
        while (digitalRead(pin) == level)
            if (micros() - t0 > limit_us) return -1;
        return static_cast<int32_t>(micros() - t0);
    };
    bool ok = true;
    memset(bytes, 0, airsensor::DHT_BYTES);
    noInterrupts();
    pinMode(pin, INPUT_PULLUP);
    // Its answer: the line let go (high for 20-40 us), then low 80, high 80.
    if (held(HIGH, 200) < 0 || held(LOW, 200) < 0 || held(HIGH, 200) < 0) ok = false;
    for (int i = 0; ok && i < 40; i++) {
        const int32_t low = held(LOW, 120);
        const int32_t high = held(HIGH, 150);
        if (low < 0 || high < 0) {
            ok = false;
            break;
        }
        if (high > 48) bytes[i / 8] |= static_cast<uint8_t>(0x80 >> (i % 8));
    }
    interrupts();
    pinMode(pin, INPUT_PULLUP);  // left high between readings, as it idles
    return ok;
}

bool air_send(airsensor::Kind kind, uint8_t address) {
    if (kind == airsensor::Kind::DHT22) return true;  // asked and read in one go, in air_read
    const airsensor::Command c = airsensor::measure(kind);
    Wire.beginTransmission(address);
    Wire.write(c.bytes, c.len);
    return Wire.endTransmission() == 0;
}

bool air_read(airsensor::Kind kind, uint8_t address, airsensor::Reading& out) {
    if (kind == airsensor::Kind::DHT22) {
        uint8_t bytes[airsensor::DHT_BYTES];
        return dht_read(bytes) && airsensor::parse(kind, bytes, airsensor::DHT_BYTES, out);
    }
    const airsensor::Command c = airsensor::measure(kind);
    uint8_t reply[9];
    if (Wire.requestFrom(address, static_cast<uint8_t>(c.reply_len)) != c.reply_len) {
        while (Wire.available()) Wire.read();
        return false;
    }
    for (size_t i = 0; i < c.reply_len; i++) reply[i] = Wire.read();
    return airsensor::parse(kind, reply, c.reply_len, out);
}

// Looks at the bus and settles which air sensor is on it, by asking each
// candidate for a reading. Blocks for at most a few hundred milliseconds.
void find_air() {
    i2c_seen.clear();
    air_kind = airsensor::Kind::NONE;
    bus_ok = bus_idle();
    if (bus_ok) {
        for (uint8_t a = 0x08; a <= 0x77; a++) {
            // 0x62 is the Vision AI: its address alone changes nothing either.
            Wire.beginTransmission(a);  // an address and a stop: changes nothing
            if (Wire.endTransmission() == 0) i2c_seen.push_back(a);
        }
#if USE_AIR_SENSOR
        for (const airsensor::Candidate& c : airsensor::candidates(i2c_seen)) {
            airsensor::Reading r;
            if (air_send(c.kind, c.address)) {
                delay(airsensor::measure(c.kind).wait_ms);
                if (air_read(c.kind, c.address, r)) {
                    air_kind = c.kind, air_address = c.address;
                    return;
                }
            }
        }
#endif
    }
#if USE_AIR_SENSOR
    // Not on I2C: a one-wire DHT22, on its own pin or on the Grove port's
    // SCL. Each tried once (a few milliseconds), at boot and once a minute
    // while there is no sensor: it must not be asked more than every 2 s.
    airsensor::Reading r;
    for (int pin : {PIN_DHT, PIN_I2C_SCL}) {
        if (pin == PIN_I2C_SCL && !bus_ok) continue;  // a line held low is no sensor
        dht_pin = pin;
        if (air_read(airsensor::Kind::DHT22, 0, r)) {
            air_kind = airsensor::Kind::DHT22;
            return;
        }
    }
#endif
}

}  // namespace

void begin() {
    find_air();
    air_ok = air_kind != airsensor::Kind::NONE;

    dallas.setWaitForConversion(false);  // requestTemperatures() returns at once
    // The probes are left at whatever resolution they hold (12 bits from the
    // factory, which CONVERSION_MS allows for). Setting it would write the
    // probe's EEPROM, and this node writes nothing to anything.
    scan();
}

bool loop(uint32_t now, boxline::Reading& out) {
    if (!converting) {
        if (due(now, next_scan_ms)) {
            // Only between readings: a search resets the bus, and a probe
            // that is half way through a conversion would lose it.
            next_scan_ms = now + PROBE_RESCAN_MS;
            scan();
            // No air sensor, or one lost: look again, so a cable put right
            // is found without a restart.
#if USE_AIR_SENSOR
            if (air_kind == airsensor::Kind::NONE) find_air();
#endif
        }
        if (!due(now, next_read_ms)) return false;
        next_read_ms += READ_EVERY_MS;
        if (due(now, next_read_ms)) next_read_ms = now + READ_EVERY_MS;  // fell behind: do not catch up in a burst
        air_asked = air_kind != airsensor::Kind::NONE && air_send(air_kind, air_address);
        if (found) dallas.requestTemperatures();  // every probe at once
        converting = true;
        asked_ms = now;
        return false;
    }
    if (now - asked_ms < CONVERSION_MS) return false;
    converting = false;

    out = boxline::Reading();
    out.ts = now;
    airsensor::Reading air;
    air_ok = air_asked && air_read(air_kind, air_address, air);
    if (air_ok) {
        air_misses = 0;
        out.has_air = true;
        out.air_c = air.air_c;
        out.rh = air.rh;
    } else if (air_kind != airsensor::Kind::NONE && ++air_misses >= AIR_MISSES_TO_LOSE) {
        // Gone, or not what it seemed: found again at the next search.
        air_kind = airsensor::Kind::NONE;
        air_misses = 0;
    }
    for (size_t i = 0; i < found; i++) {
        const float c = dallas.getTempC(roms[i]);
        if (!probes::plausible(c)) continue;  // not answering, or still at its power-on value
        boxline::Probe p;
        memcpy(p.rom, roms[i], probes::ROM_LEN);
        p.celsius = c;
        out.probes.push_back(p);
    }
    return true;
}

const std::vector<uint8_t>& i2c_found() { return i2c_seen; }
bool i2c_bus_ok() { return bus_ok; }
bool air_present() { return air_ok && air_kind != airsensor::Kind::NONE; }
const char* air_name() { return airsensor::name(air_kind); }
size_t probe_count() { return found; }

}  // namespace sensors
