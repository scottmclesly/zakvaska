// PN532 NFC reader: the frames, and what comes back in them.
//
// Plain C++, no Arduino and no I2C: this builds and checks frames and picks a
// tag's UID out of a reply, and is tested on the host (pio test -e native).
// Moving the bytes over the wire is src/nfc.cpp.
//
// From NXP's PN532 user manual (UM0701-02), section 6.2 (frames) and 7
// (commands). Only what reading an ISO 14443-A tag's UID needs.
#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace pn532 {

using Bytes = std::vector<uint8_t>;

constexpr uint8_t I2C_ADDRESS = 0x24;

constexpr uint8_t CMD_GET_FIRMWARE_VERSION = 0x02;
constexpr uint8_t CMD_SAM_CONFIGURATION = 0x14;
constexpr uint8_t CMD_RF_CONFIGURATION = 0x32;
constexpr uint8_t CMD_IN_LIST_PASSIVE_TARGET = 0x4A;
constexpr uint8_t CMD_IN_RELEASE = 0x52;

// A normal information frame, host to reader, around `command` and its
// parameters:  00 00 FF LEN LCS D4 <data> DCS 00
Bytes build_frame(const Bytes& data);

Bytes get_firmware_version();
// Normal mode: no SAM, and no IRQ line needed.
Bytes sam_configuration();
// How often the reader retries finding a tag before answering "none".
// Bounded, so a poll with nothing on the reader answers instead of never.
// When the retries run out the chip also switches its RF field off (UM0701,
// RFConfiguration item 5), which is what rf_field() is for.
Bytes passive_activation_retries(uint8_t retries);
// The RF field on or off (RFConfiguration item 1). A passive tag is powered
// by the field and needs a few milliseconds in it before it can answer a
// REQA; a field that is off between polls gives it one cold try per poll,
// and a sticker or fob on the reader is missed while a self-powered
// emulator (a Flipper, a phone) still answers. So the field is switched on
// again after every poll that found nothing, and stays on.
Bytes rf_field(bool on);
// Look for ISO 14443-A tags (106 kbps): up to `max_targets`, which the chip
// caps at two. Always asked for **one**: asked for two, the chip found a
// Flipper's emulation but never a real MIFARE Classic fob (seen on the
// counter, 2026-12-03). Two tags on the reader at once, a jar's and an
// ingredient's, are found one at a time: find one, halt it with
// in_release(), find the other; a field reset (rf_field off, then on) wakes
// the halted one for the next round.
Bytes in_list_passive_target(uint8_t max_targets = 1);
// Let go of the tag(s) found: an ISO 14443-A tag is sent HLTA and stays
// silent to the next poll until the field is reset. Tg 0 is every target.
Bytes in_release(uint8_t target = 0);

// The six bytes the reader sends to say a command arrived whole.
bool is_ack(const uint8_t* frame, size_t len);

// A reply frame, reader to host -> its data, starting at the response code
// (command + 1). False for anything damaged: bad start, a length that does
// not check, a data checksum that does not check, or not a reply at all.
// `frame` may have trailing bytes after the postamble; I2C reads often do.
bool parse_reply(const uint8_t* frame, size_t len, Bytes& data);

struct Tag {
    uint8_t uid[10] = {};
    uint8_t uid_len = 0;
    bool operator==(const Tag& other) const;
    bool operator!=(const Tag& other) const { return !(*this == other); }
};

// The data of an InListPassiveTarget reply -> the tag found. False when the
// reader found none, or the reply is not one.
bool parse_target(const Bytes& data, Tag& tag);

// The same reply -> every tag in it, at most `max`. Returns how many.
int parse_targets(const Bytes& data, Tag* tags, int max);

// "04a1b2c3d4e5f6": lower-case hex, no separators. `out` needs 21 bytes.
void uid_hex(const Tag& tag, char* out);

// Makes one event of a tag arriving and one of it leaving, out of a reader
// that is asked several times a second and sometimes misses.
class Presence {
  public:
    static constexpr uint32_t GONE_MS = 1500;   // not seen for this long: it has left
    static constexpr uint8_t SEEN_TWICE = 2;    // two readings before it is believed

    enum class Event { None, Arrived, Left };

    // One poll's answer: a tag, or nothing (`found` false).
    Event poll(bool found, const Tag& tag, uint32_t now_ms);
    bool present() const { return present_; }
    const Tag& tag() const { return tag_; }

  private:
    Tag tag_, candidate_;
    uint8_t seen_ = 0;
    bool present_ = false;
    uint32_t last_seen_ms_ = 0;
};

// Presence for the two tags the reader can hold at once, each arriving and
// leaving on its own.
class PresenceSet {
  public:
    static constexpr int SLOTS = 2;
    struct Change {
        Presence::Event kind;
        Tag tag;
    };

    // One poll's answer: the tags found (`n` of them, possibly none). Fills
    // `out` (room for 2 * SLOTS) and returns how many changes there were.
    int poll(const Tag* tags, int n, uint32_t now_ms, Change* out);
    // The tags present now. Returns how many.
    int present(Tag* out) const;
    void clear() { *this = PresenceSet(); }

  private:
    Presence slot_[SLOTS];
    Tag watching_[SLOTS];
    bool used_[SLOTS] = {};
};

}  // namespace pn532
