#include "sscma.h"

namespace sscma {

std::vector<uint8_t> frame(uint8_t cmd, uint16_t len, const uint8_t* payload) {
    std::vector<uint8_t> out = {TRANSPORT, cmd, static_cast<uint8_t>(len >> 8), static_cast<uint8_t>(len & 0xFF)};
    if (payload) out.insert(out.end(), payload, payload + len);
    out.push_back(0);
    out.push_back(0);
    return out;
}

std::vector<std::string> take_replies(std::string& buffer) {
    std::vector<std::string> out;
    for (;;) {
        const size_t start = buffer.find("\r{");
        if (start == std::string::npos) {
            // Keep a trailing "\r" that may be the start of the next reply.
            buffer = (!buffer.empty() && buffer.back() == '\r') ? "\r" : "";
            return out;
        }
        const size_t end = buffer.find("}\n", start);
        if (end == std::string::npos) {
            buffer.erase(0, start);
            return out;
        }
        out.push_back(buffer.substr(start + 1, end + 1 - (start + 1)));
        buffer.erase(0, end + 2);
    }
}

namespace {
// The text after `"key": ` (with or without the space), or npos.
size_t value_at(const std::string& json, const char* key) {
    const std::string k = std::string("\"") + key + "\":";
    size_t at = json.find(k);
    if (at == std::string::npos) return at;
    at += k.size();
    while (at < json.size() && json[at] == ' ') at++;
    return at;
}
}  // namespace

std::string sample_image(const std::string& reply) {
    const size_t type = value_at(reply, "type");
    const size_t name = value_at(reply, "name");
    if (type == std::string::npos || name == std::string::npos) return "";
    if (reply.compare(type, 1, "1") != 0 || reply.compare(name, 8, "\"SAMPLE\"") != 0) return "";
    const size_t image = value_at(reply, "image");
    if (image == std::string::npos || image >= reply.size() || reply[image] != '"') return "";
    const size_t close = reply.find('"', image + 1);
    if (close == std::string::npos) return "";
    return reply.substr(image + 1, close - image - 1);
}

}  // namespace sscma
