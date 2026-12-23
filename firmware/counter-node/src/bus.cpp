#include "bus.h"

#include <Arduino.h>
#include <Wire.h>
#include <driver/gpio.h>

#include "config.h"
#include "out.h"
#include "pins.h"

namespace bus {
namespace {

#if HAS_TAP_TAG
const uint8_t TAG_ADDRESSES[] = {0x53, 0x57};
bool answered[sizeof TAG_ADDRESSES] = {};

void say() {
    String found, missing;
    bool all = true;
    for (size_t i = 0; i < sizeof TAG_ADDRESSES; i++) {
        char hex[8];
        snprintf(hex, sizeof hex, "\"%02x\"", TAG_ADDRESSES[i]);
        String& into = answered[i] ? found : missing;
        if (into.length()) into += ',';
        into += hex;
        all = all && answered[i];
    }
    out::eventf("{\"type\":\"i2c\",\"device\":\"st25dv64\",\"state\":\"%s\",\"found\":[%s],\"missing\":[%s],\"ts\":%lu}",
                all ? "present" : found.length() ? "partial" : "missing", found.c_str(), missing.c_str(),
                (unsigned long)millis());
}
#endif

void check() {
#if HAS_TAP_TAG
    for (size_t i = 0; i < sizeof TAG_ADDRESSES; i++) {
        Wire.beginTransmission(TAG_ADDRESSES[i]);
        answered[i] = Wire.endTransmission() == 0;
    }
    say();
#endif
}

void start() {
    Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 100000);
    Wire.setTimeOut(50);
}

bool lines_high() {
    return gpio_get_level((gpio_num_t)PIN_I2C_SDA) && gpio_get_level((gpio_num_t)PIN_I2C_SCL);
}

// A device stopped part-way through a byte keeps SDA low, waiting for clocks
// that never come, and a reset of this chip does not reset it. Up to nine
// clocks let it finish the byte and let go; a STOP then frees the bus.
bool unstick() {
    pinMode(PIN_I2C_SDA, INPUT_PULLUP);
    pinMode(PIN_I2C_SCL, OUTPUT_OPEN_DRAIN);
    digitalWrite(PIN_I2C_SCL, HIGH);
    delayMicroseconds(10);
    for (int i = 0; i < 9 && !digitalRead(PIN_I2C_SDA); i++) {
        digitalWrite(PIN_I2C_SCL, LOW);
        delayMicroseconds(10);
        digitalWrite(PIN_I2C_SCL, HIGH);
        delayMicroseconds(10);
    }
    pinMode(PIN_I2C_SDA, OUTPUT_OPEN_DRAIN);  // STOP: SDA rises while SCL is high
    digitalWrite(PIN_I2C_SDA, LOW);
    delayMicroseconds(10);
    digitalWrite(PIN_I2C_SDA, HIGH);
    delayMicroseconds(10);
    pinMode(PIN_I2C_SDA, INPUT_PULLUP);
    const bool freed = digitalRead(PIN_I2C_SDA) && digitalRead(PIN_I2C_SCL);
    pinMode(PIN_I2C_SCL, INPUT_PULLUP);
    return freed;
}

void say_recovery(bool freed) {
    out::eventf("{\"type\":\"i2c\",\"device\":\"bus\",\"state\":\"%s\",\"ts\":%lu}",
                freed ? "recovered" : "stuck", (unsigned long)millis());
}

}  // namespace

void begin() {
    pinMode(PIN_I2C_SDA, INPUT_PULLUP);
    pinMode(PIN_I2C_SCL, INPUT_PULLUP);
    delayMicroseconds(10);
    if (!(digitalRead(PIN_I2C_SDA) && digitalRead(PIN_I2C_SCL))) say_recovery(unstick());
    start();
    check();
}

bool recover() {
    if (lines_high()) return false;  // nothing is holding the bus
    Wire.end();
    const bool freed = unstick();
    say_recovery(freed);
    start();
    check();
    return true;
}

void reset() {
    Wire.end();
    say_recovery(unstick());
    start();
    check();
}

int tap_answering() {
#if HAS_TAP_TAG
    int n = 0;
    for (size_t i = 0; i < sizeof TAG_ADDRESSES; i++) n += answered[i] ? 1 : 0;
    return n;
#else
    return -1;
#endif
}

int probe(uint8_t address) {
    Wire.beginTransmission(address);
    return Wire.endTransmission();
}

void loop(uint32_t) {
#if HAS_TAP_TAG
    static bool was_wifi = false;
    const bool wifi = out::route_wifi();
    if (wifi && !was_wifi) say();
    was_wifi = wifi;
#endif
}

}  // namespace bus
