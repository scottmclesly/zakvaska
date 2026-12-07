// The JSON commands a host sends the node over USB (docs/node-protocol.md,
// section 1), the limits on what they may carry, and the replies.
//
// Plain C++, tested on the host. Nothing here stores, joins or flashes
// anything: it says what a line asks for and whether it is sound.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace nodecmd {

// The longest command line taken: an OTA piece of 4096 bytes is 5464
// characters of base64 and a little JSON around it.
constexpr size_t MAX_LINE = 8192;

constexpr size_t SSID_MAX = 32;
constexpr size_t PSK_MIN = 8, PSK_MAX = 63;
constexpr size_t URL_MIN = 8, URL_MAX = 120;
constexpr size_t TOKEN_MIN = 16, TOKEN_MAX = 64;
constexpr size_t SERVER_ID_MIN = 6, SERVER_ID_MAX = 32;
constexpr size_t OTA_CHUNK = 4096;

enum class Kind {
    NotACommand,  // not a JSON object with a "cmd": nothing is said back
    Unknown,      // a command this firmware does not have
    Hello,
    Scan,
    Provision,
    Forget,
    OtaBegin,
    OtaChunk,
    OtaEnd,
};

struct Command {
    Kind kind = Kind::NotACommand;
    std::string name;  // as sent, for the reply's "re"
    bool bad = false;  // a known command with a missing or unsound field

    // provision
    bool has_ssid = false;
    std::string ssid, psk, server_url, server_id, token;

    // ota_begin
    uint32_t size = 0;
    std::string sha256;  // 64 hex digits, lower case
    // ota_chunk
    uint32_t index = 0;
    std::vector<uint8_t> data;
};

// What a line from the host is. `len` is the line without its newline.
Command parse(const char* line, size_t len);
inline Command parse(const std::string& line) { return parse(line.data(), line.size()); }

bool valid_ssid(const std::string& s);
bool valid_psk(const std::string& s);        // empty (open), or 8..63
bool valid_server_url(const std::string& s);   // and not this machine: no localhost, 127.*, 0.0.0.0
bool valid_server_id(const std::string& s);    // empty (none), or 6..32 of [a-z0-9]
bool valid_token(const std::string& s);
bool valid_sha256(const std::string& s);     // 64 hex digits

// Standard base64 with padding, nothing else in it. False on anything odd.
bool base64_decode(const char* text, size_t len, std::vector<uint8_t>& out);

// ----------------------------------------------------------------- replies
std::string reply_ok(const std::string& re, const std::string& extra_members = "");
std::string reply_error(const std::string& re, const char* error, const std::string& extra_members = "");

struct Hello {
    std::string node = "counter-node";  // which node this is: the box node says "box-node"
    std::string fw, chip, mac;
    std::string state;        // unprovisioned | connecting | online | idle
    bool route_wifi = false;
    bool joined = false;      // ssid, ip and rssi are said only when joined
    std::string ssid, ip;
    int rssi = 0;
    std::string server_url;   // said only when set
    bool paired = false;
    int networks = 0;
    std::string slot;
    bool pending = false;
    int flash_mb = 0;
};
// Never carries a password or the token: there is no field to put one in.
std::string hello_reply(const Hello& h);

struct Seen {
    std::string ssid;
    int rssi = 0;
    int channel = 0;
    bool secure = false;
};
// Strongest first, each SSID once at its best, hidden ones left out, at
// most `max`.
std::vector<Seen> tidy_scan(const std::vector<Seen>& raw, size_t max = 24);
std::string scan_reply(const std::vector<Seen>& raw);

}  // namespace nodecmd
