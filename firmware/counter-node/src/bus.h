// The I2C bus, and the check at boot for the tap tag on it.
//
// The reader is not checked here: it is on I2C on one board and on UART on
// another (src/pn532_link.h), and src/nfc.cpp asks it for its firmware
// version on whichever it is and says so ({"type":"nfc","state":"ready",
// "transport":"uart","fw":"1.6"} or "absent"). This checks the other
// device: the ST25DV64, which answers at two addresses.
//
//   {"type":"i2c","device":"st25dv64","state":"present","found":["53","57"],"missing":[],"ts":312}
//   {"type":"i2c","device":"st25dv64","state":"missing","found":[],"missing":["53","57"],"ts":312}
//
// A missing tag is said here, plainly, and the node carries on without it.
// The line is said again when the route turns to Wi-Fi, so a Zakvaska that
// only hears the node over Wi-Fi still learns it.
#pragma once

#include <cstdint>

// A line held low (a device stopped mid-byte: the HiLetgo PN532 does it,
// and only a power cut or clocks free it) is cleared with up to nine clocks
// and a STOP, at boot and whenever the reader is tried again after it
// stopped answering:
//
//   {"type":"i2c","device":"bus","state":"recovered","ts":10840}   (or "stuck")
//
// The tap tag is then checked again and said again.
namespace bus {
void begin();
bool recover();  // true if the bus was held and an attempt was made
// The controller started over whatever the lines say: the C6's I2C driver
// can be left refusing every transfer after a run of timeouts with both
// lines high, which recover() does not touch. Clocks and a STOP go out too.
void reset();
void loop(uint32_t now_ms);
// How many of the tap tag's two addresses answered when last asked (each
// reset() asks), or -1 on a board with no tap tag. With the reader lost
// this is what tells a dead bus (0) from a dead reader (2).
int tap_answering();
// One address asked whether it is there: what Wire said (0 it answered,
// 2 or 4 it did not, 5 the bus timed out).
int probe(uint8_t address);
}  // namespace bus
