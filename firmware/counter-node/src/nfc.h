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
//
// Each round: field off, field on, one poll for one tag; if that found one,
// halt it and poll once more for a second. Never two in one poll: asked for
// two, the PN532 found an emulated tag and never a real fob. The field reset
// is also what a passive tag needs: the chip turns the field off whenever a
// poll finds nothing, and a tag has to be in the field before it can answer.
#pragma once

#include <cstdint>

namespace nfc {
void begin();
void loop(uint32_t now_ms);
}  // namespace nfc
