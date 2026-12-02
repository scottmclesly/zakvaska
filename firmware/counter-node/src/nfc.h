// The PN532 on I2C: which jar's tag is on the reader.
//
// Never blocks: loop() does one small thing and returns, so the scale's
// readings are not held up by a reader that is slow, absent or unplugged.
// Says, by whichever route the node's lines are on (src/out.h):
//
//   {"type":"nfc","state":"ready","fw":"1.6","ts":812}
//   {"type":"tag","uid":"04a1b2c3d4e5f6","ts":20533}        on arrival, then every 5 s while it stays
//   {"type":"tag_gone","uid":"04a1b2c3d4e5f6","ts":41200}
//   {"type":"nfc","state":"absent","ts":812}                 no reader answered; tried again every 10 s
#pragma once

#include <cstdint>

namespace nfc {
void begin();
void loop(uint32_t now_ms);
}  // namespace nfc
