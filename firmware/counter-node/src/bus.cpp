#include "bus.h"

#include <Arduino.h>
#include <Wire.h>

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

}  // namespace

void begin() {
    Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 100000);
    Wire.setTimeOut(50);
#if HAS_TAP_TAG
    for (size_t i = 0; i < sizeof TAG_ADDRESSES; i++) {
        Wire.beginTransmission(TAG_ADDRESSES[i]);
        answered[i] = Wire.endTransmission() == 0;
    }
    say();
#endif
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
