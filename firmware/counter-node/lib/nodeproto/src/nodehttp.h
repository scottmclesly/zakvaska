// The server's address, the headers the node says who it is with, and the
// server's answer to a post (docs/node-protocol.md, sections 3 and 5).
//
// Plain C++, tested on the host.
#pragma once

#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace nodehttp {

struct Url {
    std::string host;   // a name or a dotted address, as written
    uint16_t port = 80;
    std::string base;   // "" or "/something", never ending in a slash
    bool local() const; // the host ends in .local: ask mDNS, not DNS
    bool loopback() const;  // localhost, 127.*, 0.0.0.0: the sender's own machine, not a server
    std::string mdns_name() const;  // the host without its .local
};

// "http://host[:port][/base]". Plain http only; no user, query or fragment.
bool parse_url(const std::string& text, Url& out);

// Where the posts really go: an address and a port.
struct Target {
    std::string host;
    uint16_t port = 0;
    bool found() const { return !host.empty() && port != 0; }
};

// The address to ask: the target, the stored url's base and a path that
// begins with a slash.
std::string build_url(const Url& url, const Target& target, const std::string& path);

// "Finding the server". One answer to a browse for _zakvaska._tcp.
struct Advert {
    std::string id;       // its TXT `id`, "" when it has none
    std::string address;  // dotted IPv4, "" when the answer had none
    uint16_t port = 0;
};
// The instance whose id is the node's stored server_id: its address and
// port. Not found when the node has no server_id, when nobody answered with
// it, or when the one who did gave no address or port; an app with another
// id is never taken instead. Then, and only then, the stored url is used.
Target pick_server(const std::vector<Advert>& adverts, const std::string& server_id);

constexpr const char* LINES_PATH = "/api/nodes/lines";

struct Ident {
    std::string token, mac, fw, chip, slot;
    bool pending = false;
};
using Headers = std::vector<std::pair<std::string, std::string>>;
Headers lines_headers(const Ident& who);      // every post of lines
Headers firmware_headers(const Ident& who);   // the GET of a new image

// aa:bb:cc:dd:ee:ff
std::string format_mac(const uint8_t mac[6]);

struct Answer {
    std::vector<std::string> commands;  // host lines, for the same guard as USB's
    bool ota = false;                   // an update was offered, and is sound
    bool ota_bad = false;               // one was offered that cannot be used
    std::string ota_url, ota_version, ota_sha256;
    uint32_t ota_size = 0;
};
// A 2xx with a body that is not this JSON is still a 2xx: no commands.
Answer parse_answer(const std::string& body);

}  // namespace nodehttp
