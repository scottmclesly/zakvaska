#include "net.h"

#include <Arduino.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <WiFi.h>
#include <esp_http_client.h>
#include <esp_mac.h>
#include <mdns.h>

#include <atomic>
#include <vector>

#include "config.h"
#include "linequeue.h"
#include "netpolicy.h"
#include "nodehttp.h"
#include "ota.h"
#include "out.h"
#include "pins.h"

namespace net {
namespace {

const char* const NVS_NAMESPACE = "zk_net";

enum class State { Unprovisioned, Connecting, Online, Idle };
const char* state_name(State s) {
    switch (s) {
        case State::Unprovisioned: return "unprovisioned";
        case State::Connecting: return "connecting";
        case State::Online: return "online";
        case State::Idle: return "idle";
    }
    return "idle";
}

// What the loop task asks of this one.
struct Control {
    enum class Kind { Scan, Provision, Forget } kind;
    bool from_button = false;
    bool has_ssid = false;
    std::string ssid, psk, server_url, server_id, token;
};
QueueHandle_t controls;    // Control*
QueueHandle_t host_lines;  // std::string*

// ---- owned by the Wi-Fi task ----
State state = State::Unprovisioned;
netpolicy::Store store;
netpolicy::GiveUp give_up;
linequeue::Route route;
std::string server_url, server_id, token, mac;
nodehttp::Url server;
bool server_ok = false;
// Where the server was last found. In RAM only: nothing resolved is ever
// written back to flash.
nodehttp::Target browsed;   // the _zakvaska._tcp instance with our server_id
bool browse_due = false;    // on joining Wi-Fi, and after every third failed post
int failed_posts = 0;
std::string resolved_host;  // what mDNS said the stored url's .local host is
std::string unsent;         // a post's body that has not arrived yet
bool mdns_started = false;

esp_http_client_handle_t client = nullptr;
std::string client_url;
bool client_warm = false;  // the connection has carried a post: it may have gone stale since
struct Response {
    std::string body;
    bool overflow = false;
} response;

// ---- set by Wi-Fi events (another task) ----
std::atomic<bool> ev_got_ip{false}, ev_dropped{false};
std::atomic<int> ev_reason{0};

// ---- what hello reads, from the loop task ----
SemaphoreHandle_t info_mutex;
struct Info {
    State state = State::Unprovisioned;
    bool route_wifi = false, joined = false, paired = false;
    std::string ssid, ip, server_url;
    int rssi = 0, networks = 0;
} info;
// Where the server was last reached ("http://192.168.1.20:8421"), for the
// tap tag's link. Under info_mutex; written by this task, read by the loop.
std::string reached_at;
uint32_t info_at = 0;

void publish() {
    Info now;
    now.state = state;
    now.route_wifi = route.wifi();
    now.joined = state == State::Online;
    if (now.joined) {
        now.ssid = WiFi.SSID().c_str();
        now.ip = WiFi.localIP().toString().c_str();
        now.rssi = WiFi.RSSI();
    }
    now.server_url = server_url;
    now.paired = !token.empty() && !route.unpaired();
    now.networks = (int)store.size();
    xSemaphoreTake(info_mutex, portMAX_DELAY);
    info = now;
    xSemaphoreGive(info_mutex);
    info_at = millis();
}

void set_state(State to) {
    state = to;
    publish();
}

// ------------------------------------------------------------------ flash
// The zk_net namespace and nothing else. Passwords and the token go in and
// come out here; they are never printed.
void load() {
    Preferences prefs;
    if (!prefs.begin(NVS_NAMESPACE, true)) return;  // never written: nothing stored
    std::vector<netpolicy::Network> nets;
    for (int i = 0; i < (int)netpolicy::Store::MAX; i++) {
        char key[8];
        snprintf(key, sizeof key, "ssid%d", i);
        if (!prefs.isKey(key)) continue;
        netpolicy::Network n;
        n.ssid = prefs.getString(key, "").c_str();
        snprintf(key, sizeof key, "psk%d", i);
        n.psk = prefs.getString(key, "").c_str();
        snprintf(key, sizeof key, "seq%d", i);
        n.joined = prefs.getUInt(key, 0);
        nets.push_back(n);
    }
    store.load(nets, prefs.getUInt("counter", 0));
    server_url = prefs.getString("url", "").c_str();
    server_id = prefs.getString("sid", "").c_str();
    token = prefs.getString("token", "").c_str();
    prefs.end();
}

void save() {
    Preferences prefs;
    if (!prefs.begin(NVS_NAMESPACE, false)) return;
    const std::vector<netpolicy::Network>& nets = store.networks();
    for (int i = 0; i < (int)netpolicy::Store::MAX; i++) {
        char ssid[8], psk[8], seq[8];
        snprintf(ssid, sizeof ssid, "ssid%d", i);
        snprintf(psk, sizeof psk, "psk%d", i);
        snprintf(seq, sizeof seq, "seq%d", i);
        if (i < (int)nets.size()) {
            prefs.putString(ssid, nets[i].ssid.c_str());
            prefs.putString(psk, nets[i].psk.c_str());
            prefs.putUInt(seq, nets[i].joined);
        } else {
            prefs.remove(ssid);
            prefs.remove(psk);
            prefs.remove(seq);
        }
    }
    prefs.putUInt("counter", store.counter());
    prefs.putString("url", server_url.c_str());
    prefs.putString("sid", server_id.c_str());
    prefs.putString("token", token.c_str());
    prefs.end();
}

void wipe() {
    Preferences prefs;
    if (prefs.begin(NVS_NAMESPACE, false)) {
        prefs.clear();  // this namespace only
        prefs.end();
    }
}

// ------------------------------------------------------------------- http
void drop_client() {
    if (client) esp_http_client_cleanup(client);
    client = nullptr;
    client_warm = false;
    client_url.clear();
}

void set_server(const std::string& url, const std::string& id, const std::string& new_token) {
    server_url = url;
    server_id = id;
    token = new_token;
    server_ok = nodehttp::parse_url(server_url, server);
    resolved_host.clear();
    browsed = nodehttp::Target();
    browse_due = true;
    failed_posts = 0;
    drop_client();
}

// The route fell back, or must: print what was waiting, forget the post.
void to_usb() {
    route.link_down();
    out::set_route(false, unsent);
    unsent.clear();
}

nodehttp::Ident ident() {
    nodehttp::Ident who;
    who.token = token;
    who.mac = mac;
    who.fw = FW_VERSION;
    who.chip = BOARD_NAME;
    who.slot = ota::slot();
    who.pending = ota::pending();
    return who;
}

// Browse for the app's service and take the instance that says our
// server_id: its address and its port. Which one is ours is nodehttp's to
// say (lib/nodeproto, tested on the host).
nodehttp::Target browse() {
    std::vector<nodehttp::Advert> adverts;
    mdns_result_t* results = nullptr;
    if (mdns_query_ptr("_zakvaska", "_tcp", MDNS_BROWSE_MS, 8, &results) != ESP_OK) return nodehttp::Target();
    for (const mdns_result_t* r = results; r; r = r->next) {
        nodehttp::Advert a;
        a.port = r->port;
        for (size_t i = 0; i < r->txt_count; i++) {
            if (!r->txt[i].key || strcmp(r->txt[i].key, "id") != 0 || !r->txt[i].value) continue;
            a.id.assign(r->txt[i].value, r->txt_value_len ? r->txt_value_len[i] : strlen(r->txt[i].value));
        }
        for (const mdns_ip_addr_t* addr = r->addr; addr; addr = addr->next) {
            if (addr->addr.type != ESP_IPADDR_TYPE_V4) continue;
            a.address = IPAddress(addr->addr.u_addr.ip4.addr).toString().c_str();
            break;
        }
        adverts.push_back(a);
    }
    if (results) mdns_query_results_free(results);
    return nodehttp::pick_server(adverts, server_id);
}

// Where to post. The browse's answer first; the stored url only when the
// browse found nobody with our id (a .local host there is asked of mDNS and
// remembered until a post fails).
bool find_server(nodehttp::Target& target) {
    if (browse_due && mdns_started && !server_id.empty()) {
        browse_due = false;
        browsed = browse();
    }
    if (browsed.found()) {
        target = browsed;
        return true;
    }
    if (!server_ok) return false;
    target.port = server.port;
    if (!server.local()) {
        target.host = server.host;
        return true;
    }
    if (resolved_host.empty() && mdns_started) {
        const IPAddress ip = MDNS.queryHost(server.mdns_name().c_str(), MDNS_QUERY_MS);
        if (ip != IPAddress((uint32_t)0)) resolved_host = ip.toString().c_str();
    }
    target.host = resolved_host;
    return target.found();
}

esp_err_t on_http(esp_http_client_event_t* event) {
    if (event->event_id == HTTP_EVENT_ON_DATA && event->data_len > 0) {
        Response* r = static_cast<Response*>(event->user_data);
        // Twice a post: room for a few pages of the scale's menu as commands.
        if (r->body.size() + event->data_len <= 2 * linequeue::POST_MAX) r->body.append((const char*)event->data, event->data_len);
        else r->overflow = true;
    }
    return ESP_OK;
}

// One post of lines. The HTTP status, or -1 when there was no answer.
int post(const std::string& body) {
    nodehttp::Target target;
    if (!find_server(target)) return -1;
    const std::string url = nodehttp::build_url(server, target, nodehttp::LINES_PATH);
    if (!client || url != client_url) {
        drop_client();
        esp_http_client_config_t config = {};
        config.url = url.c_str();
        config.method = HTTP_METHOD_POST;
        config.timeout_ms = POST_TIMEOUT_MS;
        config.event_handler = on_http;
        config.user_data = &response;
        config.keep_alive_enable = true;
        config.buffer_size = 2048;
        config.buffer_size_tx = 1024;
        client = esp_http_client_init(&config);
        if (!client) return -1;
        client_url = url;
    }
    for (const auto& header : nodehttp::lines_headers(ident()))
        esp_http_client_set_header(client, header.first.c_str(), header.second.c_str());
    esp_http_client_set_post_field(client, body.data(), (int)body.size());

    response.body.clear();
    response.overflow = false;
    esp_err_t err = esp_http_client_perform(client);
    if (err != ESP_OK && client_warm) {
        // A server that closed the idle connection (uvicorn does after 5 s)
        // looks like this. Once more on a new one before calling it a failure.
        esp_http_client_close(client);
        response.body.clear();
        response.overflow = false;
        err = esp_http_client_perform(client);
    }
    if (err != ESP_OK) {
        esp_http_client_close(client);
        client_warm = false;
        resolved_host.clear();  // it may have moved: ask mDNS again next time
        return -1;
    }
    client_warm = true;
    const int status = esp_http_client_get_status_code(client);
    if (status >= 200 && status < 300) {
        const std::string base = "http://" + target.host + ":" + std::to_string(target.port);
        xSemaphoreTake(info_mutex, portMAX_DELAY);
        reached_at = base;
        xSemaphoreGive(info_mutex);
    }
    return status;
}

// ---------------------------------------------------------------- the pull
void ota_failed(const char* error) {
    char extra[64];
    snprintf(extra, sizeof extra, "\"error\":\"%s\"", error);
    out::status("ota_failed", extra);
}

// GET the image into the spare slot. nullptr, or why not.
const char* fetch_image(const nodehttp::Answer& offer) {
    nodehttp::Target target;
    if (!find_server(target)) return "connect";
    const std::string url = nodehttp::build_url(server, target, offer.ota_url);
    esp_http_client_config_t config = {};
    config.url = url.c_str();
    config.method = HTTP_METHOD_GET;
    config.timeout_ms = OTA_HTTP_TIMEOUT_MS;
    config.buffer_size = 4096;
    esp_http_client_handle_t get = esp_http_client_init(&config);
    if (!get) return "connect";
    for (const auto& header : nodehttp::firmware_headers(ident()))
        esp_http_client_set_header(get, header.first.c_str(), header.second.c_str());

    const char* error = nullptr;
    static uint8_t buf[4096];
    uint32_t got = 0;
    if (esp_http_client_open(get, 0) != ESP_OK) {
        error = "connect";
    } else {
        const int64_t length = esp_http_client_fetch_headers(get);
        const int code = esp_http_client_get_status_code(get);
        if (code == 401) error = "unpaired";
        else if (code != 200) error = "http";
        else if (length > 0 && (uint64_t)length != offer.ota_size) error = "size";
        while (!error) {
            const int n = esp_http_client_read(get, (char*)buf, sizeof buf);
            if (n < 0) error = "read";
            else if (n == 0) {
                if (!esp_http_client_is_complete_data_received(get)) error = "read";
                break;
            } else if (got + (uint32_t)n > offer.ota_size) error = "size";
            else if (!ota::write(buf, n)) error = "write";
            else got += n;
            vTaskDelay(1);  // the scale's task runs between pieces
        }
        if (!error && got != offer.ota_size) error = "size";
    }
    esp_http_client_close(get);
    esp_http_client_cleanup(get);
    return error;
}

void pull_update(const nodehttp::Answer& offer) {
    // The version is only for the reader of the line; anything in it that
    // is not plainly part of a version is left out.
    std::string version;
    for (const char c : offer.ota_version)
        if (isalnum((unsigned char)c) || c == '.' || c == '-' || c == '+' || c == '_') version += c;
    char extra[64];
    snprintf(extra, sizeof extra, "\"version\":\"%s\"", version.c_str());
    out::status("ota_start", extra);
    if (!ota::available()) return ota_failed("no_ota");
    if (offer.ota_size > ota::slot_size()) return ota_failed("too_big");
    if (!ota::claim()) return ota_failed("busy");
    if (!ota::open()) {
        ota::abandon();
        return ota_failed("write");
    }
    const char* error = fetch_image(offer);
    if (error) {
        ota::abandon();
        return ota_failed(error);
    }
    error = ota::finish(offer.ota_size, offer.ota_sha256);
    if (error) return ota_failed(error);

    out::status("ota_done", extra);
    post(out::take());  // so the server hears it before the restart; once, no retry
    delay(300);
    ESP.restart();
}

// ------------------------------------------------------------------- posts
void serve() {
    if (!server_ok || token.empty()) return;
    const uint32_t now = millis();
    if (!route.due(now, !unsent.empty() || out::waiting())) return;
    if (unsent.empty()) unsent = out::take();

    const int code = post(unsent);
    const bool ok = code >= 200 && code < 300;
    const linequeue::Route::Post how = ok            ? linequeue::Route::Post::Ok
                                       : code == 401 ? linequeue::Route::Post::Unauthorized
                                                     : linequeue::Route::Post::Failed;
    route.posted(how, millis());
    // Any answer at all means the server is where we thought. Three posts
    // with none: it may have moved, so look for it again.
    if (code > 0) failed_posts = 0;
    else if (++failed_posts % linequeue::Route::FAILS_TO_USB == 0) browse_due = true;
    if (!ok) {
        if (how == linequeue::Route::Post::Unauthorized) out::status("unpaired");
        if (!route.wifi()) {
            out::set_route(false, unsent);
            unsent.clear();
        }
        publish();
        return;
    }
    unsent.clear();
    ota::post_succeeded();
    if (!out::route_wifi()) {
        out::set_route(true);
        publish();
    }

    const nodehttp::Answer answer = nodehttp::parse_answer(response.overflow ? std::string() : response.body);
    for (const std::string& line : answer.commands) {
        std::string* copy = new std::string(line);
        if (xQueueSend(host_lines, &copy, 0) != pdTRUE) delete copy;
    }
    if (answer.ota) pull_update(answer);
    else if (answer.ota_bad) ota_failed("bad_request");
}

// ------------------------------------------------------------------- Wi-Fi
void on_wifi_event(arduino_event_id_t event, arduino_event_info_t event_info) {
    if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
        ev_got_ip = true;
    } else if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) {
        ev_reason = event_info.wifi_sta_disconnected.reason;
        ev_dropped = true;
    } else if (event == ARDUINO_EVENT_WIFI_STA_LOST_IP) {
        ev_reason = 0;
        ev_dropped = true;
    }
}

bool look(std::vector<nodecmd::Seen>& seen) {
    seen.clear();
    WiFi.scanDelete();
    if (WiFi.scanNetworks(true, false, false, SCAN_MS_PER_CHANNEL) == WIFI_SCAN_FAILED) return false;
    const uint32_t start = millis();
    int16_t n = WIFI_SCAN_RUNNING;
    while ((n = WiFi.scanComplete()) == WIFI_SCAN_RUNNING && millis() - start < SCAN_TIMEOUT_MS) vTaskDelay(pdMS_TO_TICKS(50));
    if (n < 0) return false;
    for (int i = 0; i < n; i++) {
        const wifi_auth_mode_t auth = WiFi.encryptionType(i);
        // Networks that want a user name as well as a password cannot be
        // joined with what `provision` carries.
        if (auth == WIFI_AUTH_WPA2_ENTERPRISE || auth == WIFI_AUTH_WPA3_ENT_192) continue;
        nodecmd::Seen s;
        s.ssid = WiFi.SSID(i).c_str();
        s.rssi = WiFi.RSSI(i);
        s.channel = WiFi.channel(i);
        s.secure = auth != WIFI_AUTH_OPEN;
        seen.push_back(s);
    }
    WiFi.scanDelete();
    return true;
}

struct Joined {
    bool ok = false;
    int auth = 0, not_found = 0;
};

Joined join(const std::string& ssid, const std::string& psk, uint32_t timeout_ms) {
    Joined result;
    WiFi.disconnect(false, false);
    vTaskDelay(pdMS_TO_TICKS(150));
    ev_got_ip = false;
    ev_dropped = false;
    const char* pass = psk.empty() ? nullptr : psk.c_str();
    const uint32_t start = millis();
    WiFi.begin(ssid.c_str(), pass);
    while (millis() - start < timeout_ms) {
        if (ev_got_ip) {
            result.ok = true;
            ev_dropped = false;
            return result;
        }
        if (ev_dropped.exchange(false)) {
            const netpolicy::JoinFault fault = netpolicy::join_fault(ev_reason);
            if (fault == netpolicy::JoinFault::Auth) result.auth++;
            if (fault == netpolicy::JoinFault::NotFound) result.not_found++;
            // Sharing the radio with the scale's link, one refusal proves
            // little. Two of a kind is an answer.
            if (result.auth >= 2 || result.not_found >= 2) break;
            vTaskDelay(pdMS_TO_TICKS(400));
            WiFi.begin(ssid.c_str(), pass);
        }
        vTaskDelay(pdMS_TO_TICKS(50));
    }
    WiFi.disconnect(false, false);
    vTaskDelay(pdMS_TO_TICKS(100));
    ev_dropped = false;
    return result;
}

void now_online(const std::string& ssid) {
    give_up.joined();
    if (store.joined(ssid)) save();
    if (!mdns_started && MDNS.begin(MDNS_HOSTNAME)) {
        mdns_started = true;
        // The node's own service. _zakvaska._tcp is the app's, and is only
        // ever browsed for from here.
        MDNS.addService("zakvaska-node", "tcp", 80);
        MDNS.addServiceTxt("zakvaska-node", "tcp", "fw", FW_VERSION);
        MDNS.addServiceTxt("zakvaska-node", "tcp", "mac", mac.c_str());
    }
    resolved_host.clear();
    browsed = nodehttp::Target();
    browse_due = true;
    failed_posts = 0;
    route.fresh();
    set_state(State::Online);
    char extra[48];
    snprintf(extra, sizeof extra, "\"ip\":\"%s\"", WiFi.localIP().toString().c_str());
    out::status("wifi_up", extra);
}

void go_idle() {
    WiFi.disconnect(false, false);
    set_state(State::Idle);
    out::status("idle");
}

// One round: every stored network, strongest in sight first.
void round() {
    std::vector<nodecmd::Seen> seen;
    look(seen);  // a scan that fails still leaves the stored order to try
    std::vector<netpolicy::Store::Sighting> sightings;
    for (const nodecmd::Seen& s : seen) sightings.push_back({s.ssid, s.rssi});
    for (const netpolicy::Network& candidate : store.order(sightings)) {
        if (uxQueueMessagesWaiting(controls)) return;  // somebody is asking: answer first, then start over
        if (join(candidate.ssid, candidate.psk, JOIN_TIMEOUT_MS).ok) return now_online(candidate.ssid);
    }
    if (give_up.round_failed(millis())) go_idle();
}

// --------------------------------------------------------------- commands
void do_scan() {
    std::vector<nodecmd::Seen> seen;
    if (look(seen)) out::reply(nodecmd::scan_reply(seen));
    else out::reply(nodecmd::reply_error("scan", "timeout"));
}

std::string joined_members() {
    char text[64];
    snprintf(text, sizeof text, "\"ip\":\"%s\",\"rssi\":%d", WiFi.localIP().toString().c_str(), (int)WiFi.RSSI());
    return text;
}

void do_provision(const Control& c) {
    if (!c.has_ssid) {
        // Only the server and the token: there has to be a network already.
        if (store.empty()) return out::reply(nodecmd::reply_error("provision", "bad_request"));
        to_usb();
        set_server(c.server_url, c.server_id, c.token);
        save();
        route.fresh();
        publish();
        return out::reply(nodecmd::reply_ok("provision", state == State::Online ? joined_members() : ""));
    }

    if (state == State::Online) {
        to_usb();
        out::status("wifi_down");
    }
    set_state(State::Connecting);
    const Joined joined = join(c.ssid, c.psk, PROVISION_TIMEOUT_MS);
    if (!joined.ok) {
        // Nothing was stored, so nothing needs undoing: back to what it had.
        give_up.reset();
        set_state(store.empty() ? State::Unprovisioned : State::Connecting);
        return out::reply(nodecmd::reply_error("provision", netpolicy::provision_error(joined.auth, joined.not_found)));
    }
    store.remember(c.ssid, c.psk);
    set_server(c.server_url, c.server_id, c.token);
    save();
    now_online(c.ssid);
    out::reply(nodecmd::reply_ok("provision", joined_members()));
}

void do_forget(const Control& c) {
    to_usb();
    wipe();
    store.clear();
    set_server("", "", "");
    give_up.reset();
    route = linequeue::Route();
    WiFi.disconnect(false, true);
    vTaskDelay(pdMS_TO_TICKS(100));
    ev_dropped = false;
    set_state(State::Unprovisioned);
    if (!c.from_button) out::reply(nodecmd::reply_ok("forget"));
    out::status("forgotten");
}

void handle_controls() {
    Control* c = nullptr;
    while (xQueueReceive(controls, &c, 0) == pdTRUE) {
        switch (c->kind) {
            case Control::Kind::Scan: do_scan(); break;
            case Control::Kind::Provision: do_provision(*c); break;
            case Control::Kind::Forget: do_forget(*c); break;
        }
        delete c;
    }
}

void task(void*) {
    WiFi.persistent(false);  // the driver keeps no copy of a password: zk_net is the only place
    WiFi.onEvent(on_wifi_event);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(false);  // dropping and retrying is this task's to decide
    set_state(store.empty() ? State::Unprovisioned : State::Connecting);

    for (;;) {
        handle_controls();
        switch (state) {
            case State::Unprovisioned:
                break;
            case State::Connecting:
                round();
                break;
            case State::Online:
                if (ev_dropped.exchange(false)) {
                    to_usb();
                    drop_client();
                    out::status("wifi_down");
                    give_up.reset();
                    set_state(State::Connecting);
                } else {
                    serve();
                }
                break;
            case State::Idle:
                if (give_up.time_to_retry(millis())) set_state(State::Connecting);
                break;
        }
        if (millis() - info_at > 1000) publish();
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}

bool send(Control* c) {
    if (xQueueSend(controls, &c, 0) == pdTRUE) return true;
    delete c;
    return false;
}

}  // namespace

void begin() {
    uint8_t raw[6] = {0};
    esp_read_mac(raw, ESP_MAC_WIFI_STA);
    mac = nodehttp::format_mac(raw);
    info_mutex = xSemaphoreCreateMutex();
    controls = xQueueCreate(4, sizeof(Control*));
    host_lines = xQueueCreate(32, sizeof(std::string*));
    load();
    server_ok = nodehttp::parse_url(server_url, server);
    info.state = store.empty() ? State::Unprovisioned : State::Connecting;
    info.networks = (int)store.size();
    info.server_url = server_url;
    info.paired = !token.empty();
#if !ZK_NO_WIFI_TASK  // a bench build to tell the radio's doing from the rest: never shipped
    xTaskCreate(task, "zk_net", 10240, nullptr, 1, nullptr);
#endif
}

bool scan() {
    Control* c = new Control();
    c->kind = Control::Kind::Scan;
    return send(c);
}

bool provision(const nodecmd::Command& cmd) {
    Control* c = new Control();
    c->kind = Control::Kind::Provision;
    c->has_ssid = cmd.has_ssid;
    c->ssid = cmd.ssid;
    c->psk = cmd.psk;
    c->server_url = cmd.server_url;
    c->server_id = cmd.server_id;
    c->token = cmd.token;
    return send(c);
}

bool forget(bool from_button) {
    Control* c = new Control();
    c->kind = Control::Kind::Forget;
    c->from_button = from_button;
    return send(c);
}

void fill(nodecmd::Hello& hello) {
    xSemaphoreTake(info_mutex, portMAX_DELAY);
    const Info now = info;
    xSemaphoreGive(info_mutex);
    hello.mac = mac;
    hello.state = state_name(now.state);
    hello.route_wifi = now.route_wifi;
    hello.joined = now.joined;
    hello.ssid = now.ssid;
    hello.ip = now.ip;
    hello.rssi = now.rssi;
    hello.server_url = now.server_url;
    hello.paired = now.paired;
    hello.networks = now.networks;
}

bool networks_stored() {
    xSemaphoreTake(info_mutex, portMAX_DELAY);
    const bool any = info.networks > 0;
    xSemaphoreGive(info_mutex);
    return any;
}

bool next_host_line(std::string& line) {
    std::string* got = nullptr;
    if (xQueueReceive(host_lines, &got, 0) != pdTRUE) return false;
    line = std::move(*got);
    delete got;
    return true;
}

std::string server_base() {
    xSemaphoreTake(info_mutex, portMAX_DELAY);
    std::string base = reached_at;
    if (base.empty()) {
        // Not reached yet: the address it was given, unless that is a
        // .local name, which a phone cannot be relied on to find.
        nodehttp::Url given;
        if (nodehttp::parse_url(info.server_url, given) && !given.local())
            base = "http://" + given.host + ":" + std::to_string(given.port);
    }
    xSemaphoreGive(info_mutex);
    return base;
}

}  // namespace net
