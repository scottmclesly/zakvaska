#include "sht45.h"

namespace sht45 {

uint8_t crc8(const uint8_t* data, size_t len) {
    uint8_t crc = 0xFF;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) crc = (crc & 0x80) ? static_cast<uint8_t>((crc << 1) ^ 0x31) : static_cast<uint8_t>(crc << 1);
    }
    return crc;
}

float temperature_c(uint16_t raw) { return -45.0f + 175.0f * raw / 65535.0f; }

float humidity(uint16_t raw) {
    const float rh = -6.0f + 125.0f * raw / 65535.0f;
    return rh < 0 ? 0 : rh > 100 ? 100 : rh;
}

bool parse(const uint8_t reply[REPLY_LEN], Reading& out) {
    if (crc8(reply, 2) != reply[2] || crc8(reply + 3, 2) != reply[5]) return false;
    out.air_c = temperature_c(static_cast<uint16_t>(reply[0] << 8 | reply[1]));
    out.rh = humidity(static_cast<uint16_t>(reply[3] << 8 | reply[4]));
    return true;
}

}  // namespace sht45
