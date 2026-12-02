#include "nodehttp.h"

#include <cstdio>

#include "nodecmd.h"
#include "zkjson.h"

namespace nodehttp {

namespace {
char lower(char c) { return c >= 'A' && c <= 'Z' ? static_cast<char>(c - 'A' + 'a') : c; }

bool host_char(char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-' || c == '_';
}
}  // namespace

bool Url::local() const {
    static const char tail[] = ".local";
    if (host.size() <= 6) return false;
    for (size_t i = 0; i < 6; i++)
        if (lower(host[host.size() - 6 + i]) != tail[i]) return false;
    return true;
}

bool Url::loopback() const {
    std::string h;
    for (const char c : host) h += lower(c);
    return h == "localhost" || h == "localhost.localdomain" || h == "0.0.0.0" || h.compare(0, 4, "127.") == 0;
}

std::string Url::mdns_name() const { return local() ? host.substr(0, host.size() - 6) : host; }

bool parse_url(const std::string& text, Url& out) {
    if (text.compare(0, 7, "http://") != 0) return false;
    size_t at = 7;
    Url url;
    while (at < text.size() && host_char(text[at])) url.host += text[at++];
    if (url.host.empty() || url.host.front() == '.' || url.host.back() == '.') return false;
    if (at < text.size() && text[at] == ':') {
        at++;
        unsigned long port = 0;
        size_t digits = 0;
        while (at < text.size() && text[at] >= '0' && text[at] <= '9' && digits < 6) {
            port = port * 10 + static_cast<unsigned long>(text[at++] - '0');
            digits++;
        }
        if (digits == 0 || port == 0 || port > 65535) return false;
        url.port = static_cast<uint16_t>(port);
    }
    if (at < text.size()) {
        if (text[at] != '/') return false;
        url.base = text.substr(at);
        for (const char c : url.base)
            if (c == '?' || c == '#' || c == '@' || static_cast<unsigned char>(c) <= 0x20 || static_cast<unsigned char>(c) >= 0x7F)
                return false;
        while (!url.base.empty() && url.base.back() == '/') url.base.pop_back();
    }
    out = url;
    return true;
}

std::string build_url(const Url& url, const Target& target, const std::string& path) {
    std::string out = "http://" + target.host;
    if (target.port != 80) out += ":" + std::to_string(target.port);
    return out + url.base + path;
}

Target pick_server(const std::vector<Advert>& adverts, const std::string& server_id) {
    Target target;
    if (server_id.empty()) return target;
    for (const Advert& a : adverts) {
        if (a.id != server_id || a.address.empty() || a.port == 0) continue;
        target.host = a.address;
        target.port = a.port;
        break;
    }
    return target;
}

Headers lines_headers(const Ident& who) {
    return Headers{
        {"X-Node-Token", who.token},
        {"X-Node-Mac", who.mac},
        {"X-Node-Fw", who.fw},
        {"X-Node-Chip", who.chip},
        {"X-Node-Slot", who.slot},
        {"X-Node-Pending", who.pending ? "1" : "0"},
        {"Content-Type", "text/plain"},
    };
}

Headers firmware_headers(const Ident& who) {
    return Headers{
        {"X-Node-Token", who.token},
        {"X-Node-Mac", who.mac},
    };
}

std::string format_mac(const uint8_t mac[6]) {
    char buf[18];
    snprintf(buf, sizeof buf, "%02x:%02x:%02x:%02x:%02x:%02x", mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
    return buf;
}

Answer parse_answer(const std::string& body) {
    Answer answer;
    const zkjson::View object = zkjson::view(body);
    if (!zkjson::is_object(object)) return answer;

    zkjson::View v;
    if (zkjson::find(object, "commands", v)) {
        std::vector<zkjson::View> items;
        if (zkjson::elements(v, items, 64)) {
            for (const zkjson::View& item : items) {
                std::string line;
                // A line with a newline in it would be two lines to the guard.
                if (zkjson::as_string(item, line, nodecmd::MAX_LINE) && !line.empty() &&
                    line.find('\n') == std::string::npos && line.find('\r') == std::string::npos)
                    answer.commands.push_back(line);
            }
        }
    }

    if (zkjson::find(object, "ota", v) && !(v.n == 4 && std::string(v.p, 4) == "null")) {
        zkjson::View f;
        long long size = 0;
        const bool sound = zkjson::find(v, "url", f) && zkjson::as_string(f, answer.ota_url, 200) &&
                           answer.ota_url.size() > 1 && answer.ota_url[0] == '/' &&
                           zkjson::find(v, "size", f) && zkjson::as_int(f, size) && size > 0 && size <= 0x7FFFFFFFLL &&
                           zkjson::find(v, "sha256", f) && zkjson::as_string(f, answer.ota_sha256, 64) &&
                           nodecmd::valid_sha256(answer.ota_sha256);
        if (zkjson::find(v, "version", f)) zkjson::as_string(f, answer.ota_version, 32);
        for (const char c : answer.ota_url)
            if (static_cast<unsigned char>(c) <= 0x20 || static_cast<unsigned char>(c) >= 0x7F) answer.ota_bad = true;
        if (sound && !answer.ota_bad) {
            answer.ota = true;
            answer.ota_size = static_cast<uint32_t>(size);
            for (char& c : answer.ota_sha256)
                if (c >= 'A' && c <= 'F') c = static_cast<char>(c - 'A' + 'a');
        } else {
            answer.ota_bad = true;
        }
    }
    return answer;
}

}  // namespace nodehttp
