#include "boxline.h"

#include <cmath>

#include "encode.h"

namespace boxline {

namespace {

// The names here are the firmware's own, but nothing that goes inside quotes
// is ever trusted to be free of them.
std::string quoted(const std::string& text) {
    std::string out = "\"";
    for (const char c : text) {
        if (c == '"' || c == '\\') out += '\\';
        if (static_cast<uint8_t>(c) >= 0x20) out += c;
    }
    return out + "\"";
}

std::string reading_fields(const std::string& device, const Reading& r) {
    std::string out = "\"device\":" + quoted(device) + ",\"ts\":" + std::to_string(r.ts);
    if (r.has_air && std::isfinite(r.air_c) && std::isfinite(r.rh))
        out += ",\"air_c\":" + fixed2(r.air_c) + ",\"rh\":" + fixed2(r.rh);
    if (r.has_air && r.has_co2) out += ",\"co2_ppm\":" + std::to_string(r.co2_ppm);
    out += ",\"probes\":{";
    bool first = true;
    for (const Probe& p : r.probes) {
        if (!probes::plausible(p.celsius)) continue;
        if (!first) out += ',';
        first = false;
        out += quoted(probes::rom_hex(p.rom)) + ":" + fixed2(p.celsius);
    }
    return out + "}";
}

}  // namespace

std::string fixed2(double value) {
    if (!std::isfinite(value)) return "0.00";  // callers leave these out; never print "nan" into JSON
    const long long hundredths = std::llround(value * 100.0);
    const unsigned long long mag = hundredths < 0 ? 0ull - static_cast<unsigned long long>(hundredths) : hundredths;
    std::string out = hundredths < 0 ? "-" : "";
    out += std::to_string(mag / 100) + ".";
    out += static_cast<char>('0' + mag % 100 / 10);
    out += static_cast<char>('0' + mag % 10);
    return out;
}

std::string reading_body(const std::string& device, const Reading& reading) {
    return "{" + reading_fields(device, reading) + "}";
}

std::string reading_line(const std::string& device, const Reading& reading) {
    return "{\"type\":\"box\"," + reading_fields(device, reading) + "}";
}

std::string hello_line(const std::string& node, const std::string& fw, const std::string& board, bool camera_ok,
                       const std::string& air, size_t probe_count) {
    return "{\"type\":\"hello\",\"node\":" + quoted(node) + ",\"fw\":" + quoted(fw) + ",\"board\":" + quoted(board) +
           ",\"camera\":" + (camera_ok ? "\"ok\"" : "\"absent\"") + ",\"air\":" + quoted(air) +
           ",\"probes\":" + std::to_string(probe_count) + "}";
}

std::string i2c_line(const std::vector<uint8_t>& found, uint32_t ts) {
    static const char digits[] = "0123456789abcdef";
    std::string out = "{\"type\":\"i2c\",\"found\":[";
    for (size_t i = 0; i < found.size(); i++) {
        if (i) out += ",";
        out += "\"";
        out += digits[found[i] >> 4];
        out += digits[found[i] & 0x0f];
        out += "\"";
    }
    return out + "],\"ts\":" + std::to_string(ts) + "}";
}

std::string status_line(const std::string& state, uint32_t ts) {
    return "{\"type\":\"status\",\"state\":" + quoted(state) + ",\"ts\":" + std::to_string(ts) + "}";
}

std::string status_line(const std::string& state, const std::string& what, int code, uint32_t ts) {
    return "{\"type\":\"status\",\"state\":" + quoted(state) + ",\"what\":" + quoted(what) + ",\"code\":" +
           std::to_string(code) + ",\"ts\":" + std::to_string(ts) + "}";
}

std::string count_line(const std::string& state, size_t count, uint32_t ts) {
    return "{\"type\":\"status\",\"state\":" + quoted(state) + ",\"count\":" + std::to_string(count) + ",\"ts\":" +
           std::to_string(ts) + "}";
}

std::string image_line(uint32_t id, size_t bytes, size_t chunk_bytes) {
    return "{\"type\":\"image\",\"id\":" + std::to_string(id) + ",\"bytes\":" + std::to_string(bytes) + ",\"chunks\":" +
           std::to_string(encode::chunk_count(bytes, chunk_bytes)) + "}";
}

std::string chunk_line(uint32_t id, size_t index, const uint8_t* data, size_t len) {
    return "{\"type\":\"chunk\",\"id\":" + std::to_string(id) + ",\"i\":" + std::to_string(index) + ",\"b64\":\"" +
           encode::base64(data, len) + "\"}";
}

std::string image_end_line(uint32_t id, uint32_t crc) {
    return "{\"type\":\"image_end\",\"id\":" + std::to_string(id) + ",\"crc\":\"" + encode::hex32(crc) + "\"}";
}

}  // namespace boxline
