#include "airsensor.h"

#include <cmath>

namespace airsensor {

namespace {

uint16_t word(const uint8_t* p) { return static_cast<uint16_t>(p[0] << 8 | p[1]); }

float sensirion_c(uint16_t raw) { return -45.0f + 175.0f * raw / 65535.0f; }

float clamp_rh(float rh) { return rh < 0 ? 0 : rh > 100 ? 100 : rh; }

// Each word is two bytes and its checksum.
bool words_ok(const uint8_t* reply, size_t words) {
    for (size_t i = 0; i < words; i++)
        if (crc8(reply + 3 * i, 2) != reply[3 * i + 2]) return false;
    return true;
}

bool sane(const Reading& r) { return std::isfinite(r.air_c) && r.air_c > -40 && r.air_c < 125; }

}  // namespace

const char* name(Kind kind) {
    switch (kind) {
        case Kind::SHT4X: return "sht4x";
        case Kind::SHT3X: return "sht3x";
        case Kind::AHT20: return "aht20";
        case Kind::SCD4X: return "scd4x";
        default: return "absent";
    }
}

std::vector<Candidate> candidates(const std::vector<uint8_t>& found) {
    std::vector<Candidate> out;
    for (uint8_t a : found) {
        if (a == 0x44 || a == 0x45) {
            out.push_back({Kind::SHT4X, a});
            out.push_back({Kind::SHT3X, a});
        } else if (a == 0x38) {
            out.push_back({Kind::AHT20, a});
        } else if (a == 0x62) {
            out.push_back({Kind::SCD4X, a});
        }
    }
    return out;
}

Command measure(Kind kind) {
    switch (kind) {
        case Kind::SHT4X: return {{0xFD, 0, 0}, 1, 10, 6};
        case Kind::SHT3X: return {{0x24, 0x00, 0}, 2, 20, 6};
        case Kind::AHT20: return {{0xAC, 0x33, 0x00}, 3, 85, 7};
        case Kind::SCD4X: return {{0xEC, 0x05, 0}, 2, 2, 9};
        default: return {{0, 0, 0}, 0, 0, 0};
    }
}

uint8_t crc8(const uint8_t* data, size_t len) {
    uint8_t crc = 0xFF;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++)
            crc = (crc & 0x80) ? static_cast<uint8_t>((crc << 1) ^ 0x31) : static_cast<uint8_t>(crc << 1);
    }
    return crc;
}

bool parse(Kind kind, const uint8_t* reply, size_t len, Reading& out) {
    Reading r;
    switch (kind) {
        case Kind::SHT4X:
        case Kind::SHT3X: {
            if (len < 6 || !words_ok(reply, 2)) return false;
            r.air_c = sensirion_c(word(reply));
            const float raw = word(reply + 3);
            // The two families scale humidity differently.
            r.rh = clamp_rh(kind == Kind::SHT4X ? -6.0f + 125.0f * raw / 65535.0f : 100.0f * raw / 65535.0f);
            break;
        }
        case Kind::AHT20: {
            if (len < 7 || crc8(reply, 6) != reply[6]) return false;
            if (reply[0] & 0x80) return false;  // still measuring
            const uint32_t rh_raw = static_cast<uint32_t>(reply[1]) << 12 | reply[2] << 4 | reply[3] >> 4;
            const uint32_t t_raw = static_cast<uint32_t>(reply[3] & 0x0F) << 16 | reply[4] << 8 | reply[5];
            r.rh = clamp_rh(rh_raw * 100.0f / 1048576.0f);
            r.air_c = t_raw * 200.0f / 1048576.0f - 50.0f;
            break;
        }
        case Kind::SCD4X: {
            if (len < 9 || !words_ok(reply, 3)) return false;
            r.has_co2 = true;
            r.co2_ppm = word(reply);
            r.air_c = sensirion_c(word(reply + 3));
            r.rh = clamp_rh(100.0f * word(reply + 6) / 65535.0f);
            if (r.co2_ppm == 0) return false;  // nothing measured yet since it started
            break;
        }
        default: return false;
    }
    if (!sane(r)) return false;
    out = r;
    return true;
}

}  // namespace airsensor
