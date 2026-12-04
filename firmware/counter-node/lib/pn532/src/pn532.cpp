#include "pn532.h"

#include <cstdio>
#include <cstring>

namespace pn532 {

namespace {
constexpr uint8_t HOST_TO_PN532 = 0xD4;
constexpr uint8_t PN532_TO_HOST = 0xD5;
}  // namespace

Bytes build_frame(const Bytes& data) {
    const uint8_t len = static_cast<uint8_t>(data.size() + 1);  // + the direction byte
    Bytes f{0x00, 0x00, 0xFF, len, static_cast<uint8_t>(~len + 1), HOST_TO_PN532};
    uint8_t sum = HOST_TO_PN532;
    for (uint8_t b : data) {
        f.push_back(b);
        sum += b;
    }
    f.push_back(static_cast<uint8_t>(~sum + 1));
    f.push_back(0x00);
    return f;
}

Bytes get_firmware_version() { return build_frame({CMD_GET_FIRMWARE_VERSION}); }

Bytes sam_configuration() {
    // mode 1 (normal), timeout 0x14 (unused in this mode), IRQ pin not used
    return build_frame({CMD_SAM_CONFIGURATION, 0x01, 0x14, 0x00});
}

Bytes passive_activation_retries(uint8_t retries) {
    // item 5 (MaxRetries): ATR_RES forever, PSL once, passive activation `retries`
    return build_frame({CMD_RF_CONFIGURATION, 0x05, 0xFF, 0x01, retries});
}

Bytes rf_field(bool on) {
    // item 1 (RF field): bit 0 RF on/off, bit 1 AutoRFCA (not wanted: there
    // is no other reader to give way to)
    return build_frame({CMD_RF_CONFIGURATION, 0x01, static_cast<uint8_t>(on ? 0x01 : 0x00)});
}

Bytes in_list_passive_target(uint8_t max_targets) {
    return build_frame({CMD_IN_LIST_PASSIVE_TARGET, max_targets, 0x00});  // 106 kbps type A
}

Bytes in_release(uint8_t target) { return build_frame({CMD_IN_RELEASE, target}); }

bool is_ack(const uint8_t* frame, size_t len) {
    static const uint8_t ACK[6] = {0x00, 0x00, 0xFF, 0x00, 0xFF, 0x00};
    return len >= 6 && memcmp(frame, ACK, 6) == 0;
}

bool parse_reply(const uint8_t* frame, size_t len, Bytes& data) {
    data.clear();
    if (len < 8 || frame[0] != 0x00 || frame[1] != 0x00 || frame[2] != 0xFF) return false;
    const uint8_t n = frame[3];
    if (static_cast<uint8_t>(n + frame[4]) != 0) return false;  // length checksum
    if (n < 2 || len < static_cast<size_t>(n) + 7) return false;  // an ACK has n == 0
    if (frame[5] != PN532_TO_HOST) return false;
    uint8_t sum = 0;
    for (size_t i = 5; i < 5u + n + 1; i++) sum += frame[i];  // data and its checksum
    if (sum != 0) return false;
    data.assign(frame + 6, frame + 5 + n);
    return true;
}

bool Tag::operator==(const Tag& other) const {
    return uid_len == other.uid_len && memcmp(uid, other.uid, uid_len) == 0;
}

bool parse_target(const Bytes& d, Tag& tag) {
    // 4B NbTg | Tg SENS_RES(2) SEL_RES NFCIDLength NFCID...
    if (d.size() < 2 || d[0] != CMD_IN_LIST_PASSIVE_TARGET + 1 || d[1] != 1) return false;
    if (d.size() < 7) return false;
    const uint8_t n = d[6];
    if (n == 0 || n > sizeof tag.uid || d.size() < 7u + n) return false;
    tag.uid_len = n;
    memcpy(tag.uid, &d[7], n);
    return true;
}

int parse_targets(const Bytes& d, Tag* tags, int max) {
    // 4B NbTg, then per target: Tg SENS_RES(2) SEL_RES NFCIDLength NFCID [ATS]
    if (d.size() < 2 || d[0] != CMD_IN_LIST_PASSIVE_TARGET + 1) return 0;
    const int said = d[1];
    size_t at = 2;
    int n = 0;
    for (int i = 0; i < said && n < max; i++) {
        if (d.size() < at + 5) break;
        const uint8_t sel_res = d[at + 3], len = d[at + 4];
        if (len == 0 || len > sizeof tags[n].uid || d.size() < at + 5 + len) break;
        tags[n].uid_len = len;
        memcpy(tags[n].uid, &d[at + 5], len);
        n++;
        at += 5 + len;
        // A card that speaks ISO 14443-4 (bit 5 of SEL_RES) adds its ATS,
        // whose first byte is its own length.
        if (sel_res & 0x20) {
            if (d.size() <= at || d[at] == 0) break;
            at += d[at];
        }
    }
    return n;
}

int PresenceSet::poll(const Tag* tags, int n, uint32_t now_ms, Change* out) {
    int changes = 0;
    bool claimed[SLOTS] = {};  // which of `tags` a slot already watches
    for (int s = 0; s < SLOTS; s++) {
        if (!used_[s]) continue;
        bool found = false;
        for (int i = 0; i < n && i < SLOTS; i++) {
            if (tags[i] == watching_[s]) {
                found = true;
                claimed[i] = true;
            }
        }
        const bool was = slot_[s].present();
        const Presence::Event ev = slot_[s].poll(found, watching_[s], now_ms);
        if (ev != Presence::Event::None) out[changes++] = {ev, watching_[s]};
        // A tag seen once and then not again was a misread: let the slot go.
        if (!slot_[s].present() && !found && (ev == Presence::Event::Left || !was)) used_[s] = false;
    }
    for (int i = 0; i < n && i < SLOTS; i++) {
        if (claimed[i]) continue;
        for (int s = 0; s < SLOTS; s++) {
            if (used_[s]) continue;
            used_[s] = true;
            watching_[s] = tags[i];
            slot_[s] = Presence();
            const Presence::Event ev = slot_[s].poll(true, tags[i], now_ms);
            if (ev != Presence::Event::None) out[changes++] = {ev, tags[i]};
            break;
        }
    }
    return changes;
}

int PresenceSet::present(Tag* out) const {
    int n = 0;
    for (int s = 0; s < SLOTS; s++)
        if (used_[s] && slot_[s].present()) out[n++] = watching_[s];
    return n;
}

void uid_hex(const Tag& tag, char* out) {
    for (uint8_t i = 0; i < tag.uid_len; i++) snprintf(out + 2 * i, 3, "%02x", tag.uid[i]);
    out[2 * tag.uid_len] = 0;
}

Presence::Event Presence::poll(bool found, const Tag& tag, uint32_t now_ms) {
    if (found) {
        if (present_ && tag == tag_) {
            last_seen_ms_ = now_ms;
            return Event::None;
        }
        // A new tag, or a different one. One reading can be a misread.
        if (seen_ > 0 && tag == candidate_) {
            seen_++;
        } else {
            candidate_ = tag;
            seen_ = 1;
        }
        if (seen_ < SEEN_TWICE) return Event::None;
        seen_ = 0;
        if (present_) {
            // Swapped without the reader ever seeing nothing: the old one
            // leaves now and the new one arrives on the next reading.
            present_ = false;
            return Event::Left;
        }
        tag_ = tag;
        present_ = true;
        last_seen_ms_ = now_ms;
        return Event::Arrived;
    }
    seen_ = 0;
    if (present_ && now_ms - last_seen_ms_ >= GONE_MS) {
        present_ = false;
        return Event::Left;
    }
    return Event::None;
}

}  // namespace pn532
