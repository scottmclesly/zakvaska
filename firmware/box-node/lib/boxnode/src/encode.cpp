#include "encode.h"

namespace encode {

std::string base64(const uint8_t* data, size_t len) {
    static const char alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    out.reserve((len + 2) / 3 * 4);
    size_t i = 0;
    for (; i + 3 <= len; i += 3) {
        const uint32_t v = static_cast<uint32_t>(data[i]) << 16 | static_cast<uint32_t>(data[i + 1]) << 8 | data[i + 2];
        out += alphabet[v >> 18];
        out += alphabet[(v >> 12) & 63];
        out += alphabet[(v >> 6) & 63];
        out += alphabet[v & 63];
    }
    if (len - i == 1) {
        const uint32_t v = static_cast<uint32_t>(data[i]) << 16;
        out += alphabet[v >> 18];
        out += alphabet[(v >> 12) & 63];
        out += "==";
    } else if (len - i == 2) {
        const uint32_t v = static_cast<uint32_t>(data[i]) << 16 | static_cast<uint32_t>(data[i + 1]) << 8;
        out += alphabet[v >> 18];
        out += alphabet[(v >> 12) & 63];
        out += alphabet[(v >> 6) & 63];
        out += '=';
    }
    return out;
}

uint32_t crc32(const uint8_t* data, size_t len, uint32_t crc) {
    crc = ~crc;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

std::string hex32(uint32_t value) {
    static const char digits[] = "0123456789abcdef";
    std::string out(8, '0');
    for (int i = 7; i >= 0; i--, value >>= 4) out[i] = digits[value & 0x0F];
    return out;
}

size_t chunk_count(size_t bytes, size_t chunk_bytes) {
    if (chunk_bytes == 0) return 0;
    return bytes / chunk_bytes + (bytes % chunk_bytes ? 1 : 0);
}

size_t chunk_len(size_t bytes, size_t chunk_bytes, size_t index) {
    if (index >= chunk_count(bytes, chunk_bytes)) return 0;
    const size_t left = bytes - index * chunk_bytes;
    return left < chunk_bytes ? left : chunk_bytes;
}

}  // namespace encode
