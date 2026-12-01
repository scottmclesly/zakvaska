#include "probes.h"

#include <cmath>

namespace probes {

std::string rom_hex(const uint8_t rom[ROM_LEN]) {
    static const char digits[] = "0123456789abcdef";
    std::string out;
    out.reserve(ROM_LEN * 2);
    for (size_t i = 0; i < ROM_LEN; i++) {
        out += digits[rom[i] >> 4];
        out += digits[rom[i] & 0x0F];
    }
    return out;
}

bool plausible(float celsius) {
    if (!std::isfinite(celsius)) return false;
    if (celsius <= -127.0f) return false;          // DEVICE_DISCONNECTED_C
    if (celsius == 85.0f) return false;            // the power-on value
    return celsius >= -55.0f && celsius <= 125.0f;
}

}  // namespace probes
