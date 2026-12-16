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
//
// A gift sticker is written in the same rounds. `sticker()` takes a job for
// one tag, by UID; when a poll finds that tag, and it answers as an NTAG
// (never a MIFARE Classic fob), and its capability container says a
// writeable NTAG215, the link is written from page 4 one page at a time,
// read back, and said:
//
//   {"type":"sticker","uid":"04a1..","ok":true,"bytes":96,"ts":..}
//   {"type":"sticker","uid":"04a1..","ok":false,"why":"not_ntag215","ts":..}
//
// Pages 0..3 (UID, lock bytes, capability container) and the configuration
// pages past the user memory are never written: pn532::ntag_write refuses
// them. Nothing is ever locked.
#pragma once

#include <cstdint>

#include "hostline.h"

namespace nfc {
void begin();
void loop(uint32_t now_ms);
// One reading from the scale, in tenths of a gram: something put on it with
// no tag read sets the reader up afresh (docs/feed-flow.md, row A6).
void weight(int32_t decigrams, bool stable, uint32_t now_ms);
void sticker(const hostline::Sticker& job);
}  // namespace nfc
