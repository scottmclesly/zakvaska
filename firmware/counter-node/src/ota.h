// Firmware updates: the spare slot, the pieces of an image arriving over
// USB, and whether a new image has proved itself (docs/node-protocol.md,
// section 5). The Wi-Fi pull (src/net.cpp) writes through the same few
// calls, so there is one place that sets the boot partition, and it does so
// only after reading the slot back and finding the SHA-256 it was promised.
//
// Nothing here erases or writes NVS.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

#include "nodecmd.h"

namespace ota {

void begin();  // at boot, before anything can answer a hello

bool available();        // there is a second slot to write to
uint32_t slot_size();    // the spare slot's, 0 when there is none
const char* slot();      // the running partition's label
bool pending();          // this image has not yet proved itself
int flash_mb();

// Proving. hello_answered and tick are the loop task's; post_succeeded may
// come from the Wi-Fi task.
void hello_answered(bool networks_stored);
void post_succeeded();
void tick(uint32_t now_ms);

// One writer at a time, USB or Wi-Fi.
bool claim();
void release();
bool busy();
bool open();
bool write(const uint8_t* data, size_t len);
// nullptr when the slot holds exactly `size` bytes with this SHA-256 and is
// now the one to boot; otherwise the error ("sha256", "write") and nothing
// is switched. Either way the writer is closed and released.
const char* finish(uint32_t size, const std::string& sha256_hex);
void abandon();

// The USB commands. Each returns the one reply line. `restart` is set when
// the reply should be followed by a restart into the new image. usb_begin
// returns nothing when the slot has to be erased first: tick() says the
// reply when that is done.
void set_rx_buffer(uint32_t bytes);  // the USB receive buffer, which the window must fit
bool receiving();                    // an update over USB is under way
std::string usb_begin(const nodecmd::Command& cmd, uint32_t now_ms);
std::string usb_chunk(const nodecmd::Command& cmd, uint32_t now_ms);
std::string usb_end(bool& restart);

}  // namespace ota
