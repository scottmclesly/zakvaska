#include "ndef.h"

namespace ndef {

Bytes uri_message(const std::string& url) {
    if (url.empty()) return {};
    uint8_t prefix = 0x00;
    std::string rest = url;
    if (url.compare(0, 8, "https://") == 0) {
        prefix = 0x04;
        rest = url.substr(8);
    } else if (url.compare(0, 7, "http://") == 0) {
        prefix = 0x03;
        rest = url.substr(7);
    }
    const size_t payload = 1 + rest.size();
    if (payload > 255) return {};
    // MB | ME | SR, TNF 1 (well-known); type length 1; payload length; "U".
    Bytes out{0xD1, 0x01, static_cast<uint8_t>(payload), 'U', prefix};
    out.insert(out.end(), rest.begin(), rest.end());
    return out;
}

Bytes tlv(const Bytes& message) {
    if (message.empty()) return {};
    Bytes out{0x03};
    if (message.size() < 0xFF) {
        out.push_back(static_cast<uint8_t>(message.size()));
    } else {
        out.push_back(0xFF);
        out.push_back(static_cast<uint8_t>(message.size() >> 8));
        out.push_back(static_cast<uint8_t>(message.size() & 0xFF));
    }
    out.insert(out.end(), message.begin(), message.end());
    out.push_back(0xFE);
    return out;
}

namespace {
void pad4(Bytes& b) {
    while (b.size() % 4) b.push_back(0x00);
}
}  // namespace

Bytes ntag215_area(const std::string& url) {
    Bytes area = tlv(uri_message(url));
    if (area.empty() || area.size() > NTAG215_NDEF_BYTES) return {};
    pad4(area);
    return area;
}

Bytes st25dv_area(const std::string& url) {
    const Bytes record = tlv(uri_message(url));
    if (record.empty() || record.size() > TAP_MAX_BYTES) return {};
    Bytes area{0xE2, 0x40, 0x00, 0x01, 0x00, 0x00, 0x03, 0xFF};
    area.insert(area.end(), record.begin(), record.end());
    pad4(area);
    return area;
}

bool ntag215_cc_ok(const uint8_t cc[4]) {
    return cc[0] == 0xE1 && (cc[1] >> 4) == 0x1 && cc[2] == 0x3E && cc[3] == 0x00;
}

}  // namespace ndef
