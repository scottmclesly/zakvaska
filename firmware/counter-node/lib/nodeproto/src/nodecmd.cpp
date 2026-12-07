#include "nodecmd.h"

#include <algorithm>
#include <cstdio>

#include "nodehttp.h"
#include "zkjson.h"

namespace nodecmd {

namespace {

bool get_string(zkjson::View object, const char* key, std::string& out, size_t max, bool& present) {
    zkjson::View v;
    present = zkjson::find(object, key, v);
    if (!present) return false;
    return zkjson::as_string(v, out, max);
}

bool get_uint(zkjson::View object, const char* key, uint32_t& out) {
    zkjson::View v;
    long long n;
    if (!zkjson::find(object, key, v) || !zkjson::as_int(v, n) || n < 0 || n > 0x7FFFFFFFLL) return false;
    out = static_cast<uint32_t>(n);
    return true;
}

int hex_digit(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

void parse_provision(zkjson::View object, Command& cmd) {
    bool present = false;
    std::string text;
    // Each field is read to one byte past its limit, so "too long" is seen
    // and refused, not cut to fit.
    if (get_string(object, "ssid", text, SSID_MAX + 1, present)) cmd.ssid = text;
    else if (present) cmd.bad = true;
    cmd.has_ssid = present;

    bool psk_present = false;
    if (get_string(object, "psk", text, PSK_MAX + 1, psk_present)) cmd.psk = text;
    else if (psk_present) cmd.bad = true;

    if (get_string(object, "server_url", text, URL_MAX + 1, present)) cmd.server_url = text;
    else cmd.bad = true;
    if (get_string(object, "token", text, TOKEN_MAX + 1, present)) cmd.token = text;
    else cmd.bad = true;
    if (get_string(object, "server_id", text, SERVER_ID_MAX + 1, present)) cmd.server_id = text;
    else if (present) cmd.bad = true;  // optional, but not to be got wrong
    if (cmd.bad) return;

    if (cmd.has_ssid) {
        if (!psk_present || !valid_ssid(cmd.ssid) || !valid_psk(cmd.psk)) cmd.bad = true;
    } else if (psk_present) {
        cmd.bad = true;  // a password with no network to go with it
    }
    if (!valid_server_url(cmd.server_url) || !valid_server_id(cmd.server_id) || !valid_token(cmd.token)) cmd.bad = true;
}

}  // namespace

bool valid_ssid(const std::string& s) { return !s.empty() && s.size() <= SSID_MAX; }

bool valid_psk(const std::string& s) { return s.empty() || (s.size() >= PSK_MIN && s.size() <= PSK_MAX); }

bool valid_server_url(const std::string& s) {
    if (s.size() < URL_MIN || s.size() > URL_MAX || s.compare(0, 7, "http://") != 0) return false;
    for (const char c : s)
        if (static_cast<unsigned char>(c) <= 0x20 || static_cast<unsigned char>(c) >= 0x7F) return false;
    nodehttp::Url url;
    // It has to be an address the node can ask, and "this machine" said to a
    // node means the node. (::1 is refused with every other bracketed host.)
    return nodehttp::parse_url(s, url) && !url.loopback();
}

bool valid_server_id(const std::string& s) {
    if (s.empty()) return true;
    if (s.size() < SERVER_ID_MIN || s.size() > SERVER_ID_MAX) return false;
    for (const char c : s)
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9'))) return false;
    return true;
}

bool valid_token(const std::string& s) {
    if (s.size() < TOKEN_MIN || s.size() > TOKEN_MAX) return false;
    for (const char c : s) {
        const bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-';
        if (!ok) return false;
    }
    return true;
}

bool valid_sha256(const std::string& s) {
    if (s.size() != 64) return false;
    for (const char c : s)
        if (hex_digit(c) < 0) return false;
    return true;
}

bool base64_decode(const char* text, size_t len, std::vector<uint8_t>& out) {
    out.clear();
    if (len % 4 != 0) return false;
    out.reserve(len / 4 * 3);
    for (size_t i = 0; i < len; i += 4) {
        uint32_t group = 0;
        int pad = 0;
        for (int j = 0; j < 4; j++) {
            const char c = text[i + j];
            int v;
            if (c >= 'A' && c <= 'Z') v = c - 'A';
            else if (c >= 'a' && c <= 'z') v = c - 'a' + 26;
            else if (c >= '0' && c <= '9') v = c - '0' + 52;
            else if (c == '+') v = 62;
            else if (c == '/') v = 63;
            else if (c == '=' && i + 4 == len && j >= 2) {
                v = 0;
                pad++;
            } else {
                out.clear();
                return false;
            }
            if (pad && c != '=') {  // "=A": padding is only ever at the end
                out.clear();
                return false;
            }
            group = group << 6 | static_cast<uint32_t>(v);
        }
        out.push_back(static_cast<uint8_t>(group >> 16));
        if (pad < 2) out.push_back(static_cast<uint8_t>(group >> 8));
        if (pad < 1) out.push_back(static_cast<uint8_t>(group));
    }
    return true;
}

Command parse(const char* line, size_t len) {
    Command cmd;
    size_t at = 0;
    while (at < len && (line[at] == ' ' || line[at] == '\t')) at++;
    if (at >= len || line[at] != '{') return cmd;
    const zkjson::View object{line, len};
    zkjson::View name;
    if (!zkjson::find(object, "cmd", name) || !zkjson::as_string(name, cmd.name, 32) || cmd.name.empty()) {
        cmd.name.clear();
        return cmd;
    }

    if (cmd.name == "hello") cmd.kind = Kind::Hello;
    else if (cmd.name == "scan") cmd.kind = Kind::Scan;
    else if (cmd.name == "forget") cmd.kind = Kind::Forget;
    else if (cmd.name == "ota_end") cmd.kind = Kind::OtaEnd;
    else if (cmd.name == "provision") {
        cmd.kind = Kind::Provision;
        parse_provision(object, cmd);
    } else if (cmd.name == "ota_begin") {
        cmd.kind = Kind::OtaBegin;
        bool present = false;
        if (!get_uint(object, "size", cmd.size) || cmd.size == 0 ||
            !get_string(object, "sha256", cmd.sha256, 64, present) || !valid_sha256(cmd.sha256))
            cmd.bad = true;
        for (char& c : cmd.sha256)
            if (c >= 'A' && c <= 'F') c = static_cast<char>(c - 'A' + 'a');
    } else if (cmd.name == "ota_chunk") {
        cmd.kind = Kind::OtaChunk;
        zkjson::View b64;
        // Straight from the line: base64 has nothing in it that JSON escapes.
        if (!get_uint(object, "i", cmd.index) || !zkjson::find(object, "b64", b64) || b64.n < 2 || b64.p[0] != '"' ||
            !base64_decode(b64.p + 1, b64.n - 2, cmd.data) || cmd.data.empty() || cmd.data.size() > OTA_CHUNK)
            cmd.bad = true;
    } else {
        cmd.kind = Kind::Unknown;
    }
    return cmd;
}

std::string reply_ok(const std::string& re, const std::string& extra_members) {
    std::string out = "{\"re\":\"" + zkjson::escape(re) + "\",\"ok\":true";
    if (!extra_members.empty()) out += "," + extra_members;
    return out + "}";
}

std::string reply_error(const std::string& re, const char* error, const std::string& extra_members) {
    std::string out = "{\"re\":\"" + zkjson::escape(re) + "\",\"ok\":false,\"error\":\"" + zkjson::escape(error) + "\"";
    if (!extra_members.empty()) out += "," + extra_members;
    return out + "}";
}

std::string hello_reply(const Hello& h) {
    using zkjson::escape;
    std::string m = "\"node\":\"" + escape(h.node) + "\",\"fw\":\"" + escape(h.fw) + "\",\"chip\":\"" + escape(h.chip) +
                    "\",\"mac\":\"" + escape(h.mac) + "\",\"state\":\"" + escape(h.state) + "\",\"route\":\"" +
                    (h.route_wifi ? "wifi" : "usb") + "\"";
    if (h.joined)
        m += ",\"ssid\":\"" + escape(h.ssid) + "\",\"ip\":\"" + escape(h.ip) + "\",\"rssi\":" + std::to_string(h.rssi);
    if (!h.server_url.empty()) m += ",\"server_url\":\"" + escape(h.server_url) + "\"";
    m += std::string(",\"paired\":") + (h.paired ? "true" : "false") + ",\"networks\":" + std::to_string(h.networks) +
         ",\"slot\":\"" + escape(h.slot) + "\",\"pending\":" + (h.pending ? "true" : "false") +
         ",\"flash_mb\":" + std::to_string(h.flash_mb);
    return reply_ok("hello", m);
}

std::vector<Seen> tidy_scan(const std::vector<Seen>& raw, size_t max) {
    std::vector<Seen> best;
    for (const Seen& s : raw) {
        if (s.ssid.empty()) continue;  // hidden
        auto same = std::find_if(best.begin(), best.end(), [&](const Seen& b) { return b.ssid == s.ssid; });
        if (same == best.end()) best.push_back(s);
        else if (s.rssi > same->rssi) *same = s;
    }
    std::stable_sort(best.begin(), best.end(), [](const Seen& a, const Seen& b) { return a.rssi > b.rssi; });
    if (best.size() > max) best.resize(max);
    return best;
}

std::string scan_reply(const std::vector<Seen>& raw) {
    std::string list = "\"networks\":[";
    bool first = true;
    for (const Seen& s : tidy_scan(raw)) {
        if (!first) list += ",";
        first = false;
        list += "{\"ssid\":\"" + zkjson::escape(s.ssid) + "\",\"rssi\":" + std::to_string(s.rssi) +
                ",\"ch\":" + std::to_string(s.channel) + ",\"secure\":" + (s.secure ? "true" : "false") + "}";
    }
    return reply_ok("scan", list + "]");
}

}  // namespace nodecmd
