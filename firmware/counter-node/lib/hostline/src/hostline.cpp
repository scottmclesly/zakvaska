#include "hostline.h"

namespace hostline {

namespace {
int hex_digit(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}
}  // namespace

bool may_send(uint16_t opcode) { return opcode == CMD_SET_FOOD || opcode == CMD_SET_ALL_FOODS; }

Parsed parse_send(const std::string& line, size_t max_len) {
    Parsed out;
    // "send " + four hex digits, exactly, then a space or the end.
    if (line.compare(0, 5, "send ") != 0 || line.size() < 9) return out;
    uint16_t opcode = 0;
    for (size_t i = 5; i < 9; i++) {
        const int d = hex_digit(line[i]);
        if (d < 0) return out;
        opcode = static_cast<uint16_t>(opcode << 4 | d);
    }
    if (line.size() > 9 && line[9] != ' ') return out;
    // Decided on the opcode alone, before anything else about the line is
    // believed: a command that is never passed on is not even answered.
    if (!may_send(opcode)) return out;

    out.opcode = opcode;
    out.verdict = Verdict::Bad;
    if (line.size() >= max_len) return out;
    const size_t last_space = line.rfind(' ');
    if (last_space == std::string::npos || last_space < 9 || line.size() - last_space - 1 != 2) return out;
    const int sum_hi = hex_digit(line[last_space + 1]), sum_lo = hex_digit(line[last_space + 2]);
    if (sum_hi < 0 || sum_lo < 0) return out;
    const size_t from = 10, len = last_space > from ? last_space - from : 0;
    if (len % 2 != 0) return out;
    uint8_t total = 0;
    for (size_t i = 0; i < len; i += 2) {
        const int hi = hex_digit(line[from + i]), lo = hex_digit(line[from + i + 1]);
        if (hi < 0 || lo < 0) {
            out.payload.clear();
            return out;
        }
        out.payload.push_back(static_cast<uint8_t>(hi << 4 | lo));
        total = static_cast<uint8_t>(total + out.payload.back());
    }
    if (total != static_cast<uint8_t>(sum_hi << 4 | sum_lo)) {
        out.payload.clear();
        return out;
    }
    out.verdict = Verdict::Send;
    return out;
}

Sticker parse_sticker(const std::string& line, size_t max_len, bool& ours) {
    Sticker out;
    ours = line.compare(0, 8, "sticker ") == 0;
    if (!ours || line.size() >= max_len) return out;
    // "sticker " + 14 hex + " " + url + " " + 2 hex
    if (line.size() < 8 + 14 + 1 + 1 + 3 || line[22] != ' ') return out;
    for (int i = 0; i < 7; i++) {
        const int hi = hex_digit(line[8 + 2 * i]), lo = hex_digit(line[9 + 2 * i]);
        if (hi < 0 || lo < 0) return out;
        out.uid[i] = static_cast<uint8_t>(hi << 4 | lo);
    }
    const size_t last_space = line.rfind(' ');
    if (last_space <= 23 || line.size() - last_space - 1 != 2) return out;
    const int sum_hi = hex_digit(line[last_space + 1]), sum_lo = hex_digit(line[last_space + 2]);
    if (sum_hi < 0 || sum_lo < 0) return out;
    const std::string url = line.substr(23, last_space - 23);
    uint8_t total = 0;
    for (const char c : url) {
        if (c <= 0x20 || c >= 0x7F) return out;  // printable ASCII, no spaces
        total = static_cast<uint8_t>(total + static_cast<uint8_t>(c));
    }
    if (total != static_cast<uint8_t>(sum_hi << 4 | sum_lo)) return out;
    if (url.compare(0, 8, "https://") != 0) return out;  // a sticker only ever leaves the house
    out.url = url;
    out.ok = true;
    return out;
}

std::string parse_taplink(const std::string& line, size_t max_len, bool& ours) {
    ours = line.compare(0, 8, "taplink ") == 0;
    if (!ours || line.size() >= max_len) return {};
    const size_t last_space = line.rfind(' ');
    if (last_space <= 8 || line.size() - last_space - 1 != 2) return {};
    const int sum_hi = hex_digit(line[last_space + 1]), sum_lo = hex_digit(line[last_space + 2]);
    if (sum_hi < 0 || sum_lo < 0) return {};
    const std::string url = line.substr(8, last_space - 8);
    if (url.size() > TAPLINK_MAX) return {};
    uint8_t total = 0;
    for (const char c : url) {
        if (c <= 0x20 || c >= 0x7F) return {};
        total = static_cast<uint8_t>(total + static_cast<uint8_t>(c));
    }
    if (total != static_cast<uint8_t>(sum_hi << 4 | sum_lo)) return {};
    if (url.compare(0, 7, "http://") != 0 && url.compare(0, 8, "https://") != 0) return {};
    if (url.size() < 4 || url.compare(url.size() - 4, 4, "/tap") != 0) return {};
    return url;
}

}  // namespace hostline
