// Both kinds of sensor are asked together and read together CONVERSION_MS
// later, and loop() is never held up waiting for either: the SHT45 needs
// 10 ms to measure and a DS18B20 up to 750.
#include "sensors.h"

#include <Arduino.h>
#include <DallasTemperature.h>
#include <OneWire.h>
#include <Wire.h>

#include "config.h"
#include "pins.h"
#include "probes.h"
#include "sht45.h"

namespace sensors {

namespace {

OneWire one_wire(PIN_ONEWIRE);
DallasTemperature dallas(&one_wire);

uint8_t roms[MAX_PROBES][probes::ROM_LEN];
size_t found = 0;
bool sht_ok = false;
bool sht_asked = false;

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

bool sht_ask() {
    Wire.beginTransmission(SHT45_ADDRESS);
    Wire.write(sht45::CMD_MEASURE_HIGH);
    return Wire.endTransmission() == 0;
}

bool sht_read(sht45::Reading& out) {
    uint8_t reply[sht45::REPLY_LEN];
    if (Wire.requestFrom(static_cast<uint8_t>(SHT45_ADDRESS), static_cast<uint8_t>(sht45::REPLY_LEN)) != sht45::REPLY_LEN) {
        while (Wire.available()) Wire.read();
        return false;
    }
    for (uint8_t& b : reply) b = Wire.read();
    return sht45::parse(reply, out);
}

}  // namespace

void begin() {
    Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 100000);
    Wire.setTimeOut(50);  // a sensor that is not there costs this, not a hung loop
    Wire.beginTransmission(SHT45_ADDRESS);
    sht_ok = Wire.endTransmission() == 0;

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
        }
        if (!due(now, next_read_ms)) return false;
        next_read_ms += READ_EVERY_MS;
        if (due(now, next_read_ms)) next_read_ms = now + READ_EVERY_MS;  // fell behind: do not catch up in a burst
        sht_asked = sht_ask();
        if (found) dallas.requestTemperatures();  // every probe at once
        converting = true;
        asked_ms = now;
        return false;
    }
    if (now - asked_ms < CONVERSION_MS) return false;
    converting = false;

    out = boxline::Reading();
    out.ts = now;
    sht45::Reading air;
    sht_ok = sht_asked && sht_read(air);
    if (sht_ok) {
        out.has_air = true;
        out.air_c = air.air_c;
        out.rh = air.rh;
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

bool sht45_present() { return sht_ok; }
size_t probe_count() { return found; }

}  // namespace sensors
