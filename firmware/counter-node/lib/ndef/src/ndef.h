// NDEF: one link record, and the two ways it is laid out in a tag's memory.
//
// Plain C++, no Arduino: tested on the host (pio test -e native). Writing the
// bytes is src/st25dv.cpp (the phone tap tag, NFC Forum Type 5) and
// src/nfc.cpp (a gift sticker, an NTAG215, Type 2).
//
// From the NFC Forum's NDEF and URI RTD specifications, the Type 2 and
// Type 5 Tag specifications, and ST's ST25DV64K data sheet (section 5.1,
// the capability container).
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace ndef {

using Bytes = std::vector<uint8_t>;

// An NTAG215 has 504 bytes of user memory; its capability container offers
// 496 (0x3E * 8) of them to NDEF. The whole TLV, terminator included, must
// fit in that.
constexpr size_t NTAG215_NDEF_BYTES = 496;

// The ST25DV64K's user memory as one area: 8 kB. The capability container
// is ST's 8-byte form for memories over 2 kB: E2 40 00 01 00 00 03 FF (the
// last two bytes are the memory in 8-byte units, less one, as ST writes it).
constexpr size_t ST25DV_CC_BYTES = 8;
// What the tap tag's link may come to. Room for any address a node is
// given; a phone reads the record in one go either way.
constexpr size_t TAP_MAX_BYTES = 256;

// One NDEF message holding one URI record (TNF 1, type "U"), with the
// URI's prefix abbreviated as the RTD allows (0x03 "http://", 0x04
// "https://"). Empty when `url` is empty or would need a long record
// (over 255 bytes of payload).
Bytes uri_message(const std::string& url);

// The message inside an NDEF TLV (03 len ... FE). Empty when `message` is.
Bytes tlv(const Bytes& message);

// What goes from page 4 of an NTAG215: the TLV, padded with zeros to whole
// pages. Empty when it would not fit.
Bytes ntag215_area(const std::string& url);

// What goes at the start of an ST25DV's user memory: its capability
// container and the TLV, padded with zeros to whole 4-byte blocks. Empty
// when the link is longer than TAP_MAX_BYTES allows.
Bytes st25dv_area(const std::string& url);

// The NTAG215 capability container (page 3) of a tag that can take a
// sticker: NDEF magic E1, version 1.x, 496 bytes, and writeable (access
// byte 0x00). A locked tag, or a smaller or other one, says something else.
bool ntag215_cc_ok(const uint8_t cc[4]);

}  // namespace ndef
