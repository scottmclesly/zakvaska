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
    const bool idle = digitalRead(PIN_I2C_SDA) == HIGH && digitalRead(PIN_I2C_SCL) == HIGH;
    Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 100000);
    Wire.setTimeOut(50);  // a sensor that is not there costs this, not a hung loop
    return idle;
}

bool air_send(airsensor::Kind kind, uint8_t address) {
    const airsensor::Command c = airsensor::measure(kind);
    Wire.beginTransmission(address);
    Wire.write(c.bytes, c.len);
    return Wire.endTransmission() == 0;
}

bool air_read(airsensor::Kind kind, uint8_t address, airsensor::Reading& out) {
    const airsensor::Command c = airsensor::measure(kind);
    uint8_t reply[9];
    if (Wire.requestFrom(address, static_cast<uint8_t>(c.reply_len)) != c.reply_len) {
        while (Wire.available()) Wire.read();
        return false;
    }
    for (size_t i = 0; i < c.reply_len; i++) reply[i] = Wire.read();
    return airsensor::parse(kind, reply, c.reply_len, out);
}

bool scd4x_start(uint8_t address) {
    Wire.beginTransmission(address);
    Wire.write(airsensor::SCD4X_START, 2);
    // It NACKs if it is already measuring (the node restarted, the sensor
    // did not): that is fine, it is doing what it was to be told.
    Wire.endTransmission();
    return true;
}

// Looks at the bus and settles which air sensor is on it, by asking each
// candidate for a reading. Blocks for at most a few hundred milliseconds.
void find_air() {
    i2c_seen.clear();
    air_kind = airsensor::Kind::NONE;
    bus_ok = bus_idle();
    if (!bus_ok) return;
    for (uint8_t a = 0x08; a <= 0x77; a++) {
        Wire.beginTransmission(a);  // an address and a stop: changes nothing
        if (Wire.endTransmission() == 0) i2c_seen.push_back(a);
    }
    for (const airsensor::Candidate& c : airsensor::candidates(i2c_seen)) {
        if (c.kind == airsensor::Kind::SCD4X) {
            // It measures every five seconds once started and has nothing
            // to show before then: its answering at 0x62 is taken as enough.
            scd4x_start(c.address);
            air_kind = c.kind, air_address = c.address;
            return;
        }
        airsensor::Reading r;
        if (air_send(c.kind, c.address)) {
            delay(airsensor::measure(c.kind).wait_ms);
            if (air_read(c.kind, c.address, r)) {
                air_kind = c.kind, air_address = c.address;
                return;
            }
        }
    }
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
            if (air_kind == airsensor::Kind::NONE) find_air();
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
        out.has_co2 = air.has_co2;
        out.co2_ppm = air.co2_ppm;
    } else if (air_kind != airsensor::Kind::NONE && ++air_misses >= AIR_MISSES_TO_LOSE) {
        // Gone, or not what it seemed: found again at the next search.
        air_kind = airsensor::Kind::NONE;
        air_misses = 0;
    } else if (air_kind == airsensor::Kind::SCD4X) {
        scd4x_start(air_address);  // a sensor that lost power stops measuring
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
