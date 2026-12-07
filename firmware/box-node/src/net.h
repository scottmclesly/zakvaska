// Wi-Fi: the stored networks, joining and giving up, mDNS, posting the
// node's lines to Zakvaska and pulling a new image from it
// (docs/node-protocol.md, sections 1 to 3 and 5).
//
// All of it runs in a task of its own. Nothing in here is called from a BLE
// callback, and the loop task (the scale, the tag reader, USB) never waits
// on the network: it hands commands in and takes host lines out through
// queues.
#pragma once

#include <string>

#include "nodecmd.h"

namespace net {

void begin();

// USB commands that need the radio. The reply is printed by the Wi-Fi task
// when the work is done. False when it cannot take another just now.
bool scan();
bool provision(const nodecmd::Command& cmd);
bool forget(bool from_button);

// For the hello reply: state, route, ssid, ip, rssi, server_url, paired,
// networks and mac. Never a password or the token.
void fill(nodecmd::Hello& hello);
bool networks_stored();

// Host lines that came in the server's answers, for the loop task to put
// through the same guard as USB's. False when there are none.
bool next_host_line(std::string& line);

// "http://<address>:<port>" of the server as last reached (or as given at
// provisioning, until it has been), for the tap tag's link. "" when there
// is none yet.
std::string server_base();

}  // namespace net
