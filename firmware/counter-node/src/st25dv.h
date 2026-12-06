// The phone tap tag: an ST25DV64 on the I2C bus, holding one link.
//
// The tag is a tag, not a reader: a phone held to it reads one NDEF record,
// the notebook's /tap address, and opens it. The node writes that record
// itself: when it is first given a server, and whenever the address it
// reaches the server at changes. What is already on the tag is read first
// and only the 4-byte blocks that differ are written (the EEPROM is good for
// a lot of writes, not endless ones), then the whole is read back.
//
//   {"type":"taptag","state":"written","url":"http://192.168.1.20:8421/tap","ts":..}
//   {"type":"taptag","state":"same",...}      already held that link
//   {"type":"taptag","state":"failed","why":"verify",...}
//   {"type":"taptag","state":"absent","ts":..}  nothing answered at 0x53
//
// Never blocks: one block is written per pass of the loop, and the next
// waits until the chip answers again (it is busy about 5 ms per block).
#pragma once

#include <cstdint>
#include <string>

namespace st25dv {
void begin();
// The link the tag should hold. Written if it is not what is there.
void set_link(const std::string& url);
void loop(uint32_t now_ms);
}  // namespace st25dv
