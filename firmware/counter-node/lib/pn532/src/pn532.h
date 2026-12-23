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
constexpr uint8_t CMD_IN_DATA_EXCHANGE = 0x40;
constexpr uint8_t CMD_READ_REGISTER = 0x06;

// The contactless front end's TxControl register: bits 0 and 1 drive TX1
// and TX2, the antenna. 0x6304; 0.6.2 and 0.6.3 read 0x6302, which is
// TxMode and says nothing about the field. With the field on a healthy
// reader reads 0x83 (seen on the counter, 2026-12-15).
constexpr uint16_t CIU_TX_CONTROL = 0x6304;
constexpr uint8_t TX_RF_ON = 0x03;

// NTAG21x commands, carried inside InDataExchange (NXP NTAG213/215/216 data
// sheet, section 10). READ answers four pages (16 bytes); WRITE takes one.
constexpr uint8_t NTAG_READ = 0x30;
constexpr uint8_t NTAG_WRITE = 0xA2;
// The first page a gift sticker is written from. Pages 0..3 are the UID,
// the lock bytes and the capability container: never written, ever.
constexpr uint8_t NTAG_FIRST_USER_PAGE = 4;
// NTAG215: 126 pages of user memory, pages 4..129. Its capability container
// says 0x3E there (0x3E * 8 = 496 bytes for NDEF).
constexpr uint8_t NTAG215_LAST_USER_PAGE = 129;
constexpr uint8_t NTAG215_CC_SIZE = 0x3E;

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
// NTAG READ of four pages from `page`, to the tag found as Tg 1.
Bytes ntag_read(uint8_t page);
// NTAG WRITE of one page (four bytes) at `page`, to Tg 1. Refuses (returns an
// empty frame) for any page outside an NTAG215's user memory, so no caller can
// reach the UID, lock or capability bytes, or the configuration pages past it.
Bytes ntag_write(uint8_t page, const uint8_t data[4]);
// The data of an InDataExchange reply: its status byte is 0 (success), and
// what the tag answered follows. False otherwise.
bool exchange_ok(const Bytes& data, Bytes& answer);

// Read one register of the chip (ReadRegister, UM0701 7.2.4). The reply's
// data is D5 07 <value>.
Bytes read_register(uint16_t address);
// The value in a ReadRegister reply. False if it is not one.
bool register_value(const Bytes& data, uint8_t& value);
// Whether `data` is the reply to `command`: every reply starts with its
// command's code plus one. A reply to some other command is not an answer,
// whatever it holds: taken for one, a reader one reply out of step would
// say "no tag" for ever and never fail.
bool reply_is(const Bytes& data, uint8_t command);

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
    // What the tag said it is when it was selected. Not part of ==: the
    // same tag is the same tag. SAK 0x00 with a 7-byte UID is the NTAG /
    // Ultralight family; SAK 0x08 is a MIFARE Classic 1K (a fob).
    uint16_t atqa = 0;
    uint8_t sak = 0xFF;
    // An NTAG21x (or Ultralight): the only kind a sticker is written to.
    bool ntag_family() const { return sak == 0x00 && uid_len == 7; }
    bool mifare_classic() const { return (sak & 0x18) != 0 && uid_len == 4; }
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

// Over UART (HSU) the PN532's answers are a stream of bytes, not reads of a
// known size as on I2C. This cuts the stream into frames: an ACK, or an
// information frame whose length and checksum hold, each given out as
// 00 00 FF ... (the preamble put back if the chip left it off), so
// is_ack and parse_reply read them exactly as they read an I2C frame.
// Bytes before a start code, and frames that do not check, are dropped.
class Framer {
  public:
    static constexpr size_t MAX = 64;
    void push(uint8_t byte);
    bool pop(Bytes& frame);
    void clear() { n_ = 0; ready_ = false; }

  private:
    uint8_t buf_[MAX + 8] = {};
    size_t n_ = 0;
    bool ready_ = false;
    Bytes frame_;
};

// What wakes a PN532 in HSU mode that has been asleep (or has never been
// spoken to): 0x55 0x55, then zeros (Seeed's PN532_HSU::wakeup sends three;
// NXP's manual wants the line busy long enough, so this sends more).
Bytes hsu_wakeup();

// When the reader is set up afresh though it still answers (docs/feed-flow.md,
// row A6). A PN532 can go on answering every command and find no tag
// (2026-12-10, -14, -15); setting it up again is what brought it back each
// time, so that is done at once when something is put on the scale and no
// tag is read. Not on a timer: 0.6.4 did it once a minute, and the reader
// froze holding the clock line low 3 to 60 minutes after each power-up,
// where 0.6.1, which never did, went days (2026-12-17).
class ReaderWatch {
  public:
    static constexpr uint32_t NUDGE_AFTER_MS = 1500;  // on the scale this long and no tag: now
    static constexpr uint32_t CURE_MS = 5000;         // a tag read this soon after a nudge was a cure
    static constexpr int32_t ON_DG = 1000;            // 100 g at rest is something put on
    static constexpr int32_t OFF_DG = 200;            // under 20 g, the scale is clear again

    // The reader has just been set up.
    void set_up(uint32_t now_ms);
    // One reading from the scale, in tenths of a gram.
    void weight(int32_t decigrams, bool stable, uint32_t now_ms);
    // A round of polling has finished. True: set the reader up afresh now.
    bool round(bool tag_present, uint32_t now_ms);
    // A tag has just been read.
    void tag_arrived(uint32_t now_ms);

    uint32_t nudges = 0, cures = 0;

  private:
    uint32_t set_up_at_ = 0, placed_at_ = 0, nudged_at_ = 0;
    bool clear_ = true, placed_ = false, nudge_open_ = false;
};

// The reader's supply cut and put back (docs/feed-flow.md, row A11). A PN532
// that has stopped answering its bus is reset by nothing but its power: on
// 2026-12-22 it was lost, the node restarted for it twice, and it was still
// lost eighteen hours and six thousand tries later. A board that has a
// switch on the reader's supply (PIN_PN532_POWER) cuts it each time the
// reader is lost, before the next try. Only the timing is here.
class PowerCut {
  public:
    static constexpr uint32_t OFF_MS = 2000;    // off this long: the board's capacitors drain
    static constexpr uint32_t SETTLE_MS = 500;  // and on this long before it is spoken to

    // The reader is lost: the supply goes off now. Returns the earliest
    // moment it may be tried again.
    uint32_t begin(uint32_t now_ms);
    // Whether the supply should be on at `now_ms`.
    bool on(uint32_t now_ms);
    // True once, as the supply comes back: the link is started over then.
    bool restored(uint32_t now_ms);

    uint32_t cuts = 0;

  private:
    uint32_t off_at_ = 0;
    bool off_ = false, came_back_ = false;
};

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
