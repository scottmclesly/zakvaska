// How bytes reach the PN532: I2C or UART (HSU), chosen per board in
// include/pins/ (PN532_UART). Everything above this, every frame, poll and
// sticker, is the same for both (src/nfc.cpp, lib/pn532).
//
// I2C (the counter node's HiLetgo board): every read starts with a status
// byte whose bit 0 says a frame is waiting, which stands in for the IRQ
// wire. UART (the Grove NFC in its factory mode, on the Grove Base's UART
// port): 115200 baud, the rate Seeed's own PN532_HSU uses; answers arrive as
// a stream, cut into frames by pn532::Framer; and a PN532 in HSU mode is
// woken with 55 55 00.. before it is first spoken to.
#pragma once

#include <cstddef>
#include <cstdint>

#include "pn532.h"

namespace pn532link {

const char* name();  // "i2c" or "uart"
void begin();
// Before the first command, and after the reader stopped answering.
void wake();
// After the reader has not answered for a while: the link itself started
// over (the I2C controller, or the UART), not only the reader woken.
void reset();
bool send(const pn532::Bytes& frame);
// A whole frame, if one is waiting: copied to `out` (at most `want` bytes),
// its length returned; 0 when none is waiting yet.
size_t take(uint8_t* out, size_t want);
extern int last_error;  // what the last send came back with (I2C only): 0 sent, 2 no answer at the address, 5 timed out

}  // namespace pn532link
