// Lines the host may send the counter node over USB serial, and the one
// guard that decides which of them go on to the scale.
//
// Plain C++, tested on the host (pio test -e native). This is where "the
// node will pass these two commands to the scale and nothing else" is
// proven: in unit tests, with destructive opcodes as the cases that must be
// refused. It is never proven by sending one at a real node or a real scale.
// See "Never aim a destructive command at real hardware" in CLAUDE.md.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace hostline {

// The only two commands passed on: the scale's stored food menu, and the
// food shown on its screen. Everything else the scale understands (factory
// reset 0xA087, firmware update 0x803x, language 0x4447, units, tare by
// this route ...) is not passed, whatever the line says.
constexpr uint16_t CMD_SET_ALL_FOODS = 0x4440;
constexpr uint16_t CMD_SET_FOOD = 0x4444;

bool may_send(uint16_t opcode);

enum class Verdict {
    NotOurs,  // not a send line, or an opcode that is never passed on: say nothing, do nothing
    Bad,      // one of ours, but damaged: refuse it out loud
    Send,     // sound, and allowed
};

struct Parsed {
    Verdict verdict = Verdict::NotOurs;
    uint16_t opcode = 0;
    std::vector<uint8_t> payload;
};

// "send 4444 0857617465720000 0b": the opcode, the payload in lower-case
// hex, and the sum of the payload's bytes. `max_len` is the longest line the
// reader keeps; one that reached it was cut off and cannot be trusted.
Parsed parse_send(const std::string& line, size_t max_len);

// "sticker 04a1b2c3d4e5f6 https://example/loaf/#d=... 5f": write one gift
// sticker. The UID of the blank NTAG215 it is for (seven bytes, the only
// size an NTAG has), the link, and the sum of the link's bytes. The node
// writes only to that tag, only if it answers as an NTAG215 that is blank
// or already a sticker, and never to anything else on the reader.
struct Sticker {
    bool ok = false;
    uint8_t uid[7] = {};
    std::string url;
};
// Not a sticker line: `ok` false and `ours` false. One of ours that is
// damaged (bad UID, a character a link cannot hold, a sum that does not
// add up, cut off): `ok` false and `ours` true, refused out loud.
Sticker parse_sticker(const std::string& line, size_t max_len, bool& ours);

// "taplink http://192.168.1.20:8421/tap 5f": the link the tap tag should
// hold, as the app works it out (where a phone reaches it), and the sum of
// its bytes. Sent over USB through the bridge, where the node cannot find
// the address for itself. Only an http(s) link ending in "/tap", printable,
// at most TAPLINK_MAX bytes. "" if refused; `ours` as for a sticker.
constexpr size_t TAPLINK_MAX = 200;
std::string parse_taplink(const std::string& line, size_t max_len, bool& ours);

}  // namespace hostline
