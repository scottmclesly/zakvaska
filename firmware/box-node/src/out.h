// Everything the node says, and which way it goes.
//
// One route at a time (docs/node-protocol.md, section 3): while posts to the
// server succeed, event lines wait in a queue for the next post and are not
// printed on USB, so a bridge on the same port forwards nothing twice.
// Replies to commands and status lines are always printed.
//
// Safe from any task. Never blocks on Wi-Fi: the queue is all that is
// touched here, and src/net.cpp's task empties it.
#pragma once

#include <string>

namespace out {

void begin();

// A reply to a JSON command: USB only, always, and whole.
void reply(const std::string& line);

// {"type":"status","state":<state>[,<extra members>],"ts":..}: always
// printed, and posted too while the route is Wi-Fi.
void status(const char* state, const char* extra_members = "");

// An event line (box, image, status ...): printed, or
// queued for the server, never both.
void event(const char* line);
void eventf(const char* format, ...) __attribute__((format(printf, 1, 2)));

// A line for USB only, whatever the route (the boot hello).
void usb_only(const char* line);

// A long event line that may wait (a piece of a photograph). On USB it is
// printed if the port takes it within `patience_ms`; on Wi-Fi it is queued
// only if there is room without pushing anything out. False when it was not
// taken: try again on a later pass.
bool offer(const std::string& line, uint32_t patience_ms);

// ---- for the Wi-Fi task ----
bool route_wifi();
// Changing the route says so. Falling back to USB prints what was waiting
// (and `unsent`, a post's body that never arrived), live lines left out.
void set_route(bool wifi, const std::string& unsent = "");
bool waiting();
std::string take();  // the next post's body; "" when nothing waits

}  // namespace out
