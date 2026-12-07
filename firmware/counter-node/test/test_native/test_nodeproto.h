// Host tests for the node's side of docs/node-protocol.md: the JSON
// commands and their limits, the three stored networks, the line queue and
// the route, the pieces of an update, the server's address and answer.
// Included by test_vsv3.cpp. Every network name, password and token here is
// made up.
#pragma once

#include <unity.h>

#include <algorithm>
#include <cstring>
#include <string>
#include <vector>

#include "hostline.h"
#include "linequeue.h"
#include "netpolicy.h"
#include "nodecmd.h"
#include "nodehttp.h"
#include "otaflow.h"
#include "vsv3.h"
#include "zkjson.h"
#include "zksha256.h"

namespace nodeproto_tests {

using nodecmd::Kind;

inline bool has(const std::string& text, const char* piece) { return text.find(piece) != std::string::npos; }

const char* const TOKEN = "abcdefghijklmnopqrstuvwx_-012345";  // 32, the length token_urlsafe(24) gives
const char* const URL = "http://host.local:8420";

inline std::string provision(const std::string& ssid, const std::string& psk, const std::string& url = URL,
                             const std::string& token = TOKEN) {
    return "{\"cmd\":\"provision\",\"ssid\":\"" + ssid + "\",\"psk\":\"" + psk + "\",\"server_url\":\"" + url +
           "\",\"token\":\"" + token + "\"}";
}

// ------------------------------------------------------------------ json
inline void test_json_reads_only_sound_objects() {
    using namespace zkjson;
    TEST_ASSERT_TRUE(is_object(view(std::string("{}"))));
    TEST_ASSERT_TRUE(is_object(view(std::string(" {\"a\":1,\"b\":[1,2,{\"c\":null}],\"d\":\"x\\\"y\"} "))));
    for (const char* bad : {"", "[]", "{", "{\"a\"}", "{\"a\":}", "{\"a\":1,}", "{\"a\":1}x", "{'a':1}", "{\"a\":01e}",
                            "{\"a\":\"unfinished}", "{\"a\":tru}", "{\"a\":1 \"b\":2}"})
        TEST_ASSERT_FALSE_MESSAGE(is_object(view(std::string(bad))), bad);
    // nesting deeper than anything the node is sent is refused, not followed
    std::string deep;
    for (int i = 0; i < 40; i++) deep += "{\"a\":";
    deep += "1";
    for (int i = 0; i < 40; i++) deep += "}";
    TEST_ASSERT_FALSE(is_object(view(deep)));
}

inline void test_json_values() {
    using namespace zkjson;
    const std::string text = "{\"s\":\"a\\u00e9\\n\\\"b\",\"n\":-42,\"f\":1.5,\"t\":true,\"arr\":[\"x\",\"y\"],\"s\":\"second\"}";
    View v;
    std::string s;
    long long n;
    bool b;
    TEST_ASSERT_TRUE(find(view(text), "s", v) && as_string(v, s, 32));
    TEST_ASSERT_EQUAL_STRING("a\xc3\xa9\n\"b", s.c_str());  // and the first "s" wins
    TEST_ASSERT_FALSE(as_string(v, s, 3));                  // longer than allowed
    TEST_ASSERT_TRUE(find(view(text), "n", v) && as_int(v, n));
    TEST_ASSERT_EQUAL_INT(-42, static_cast<int>(n));
    TEST_ASSERT_TRUE(find(view(text), "f", v));
    TEST_ASSERT_FALSE(as_int(v, n));  // not a whole number
    TEST_ASSERT_FALSE(as_string(v, s, 32));
    TEST_ASSERT_TRUE(find(view(text), "t", v) && as_bool(v, b) && b);
    std::vector<View> items;
    TEST_ASSERT_TRUE(find(view(text), "arr", v) && elements(v, items, 4));
    TEST_ASSERT_EQUAL_size_t(2, items.size());
    TEST_ASSERT_FALSE(elements(v, items, 1));  // more than asked for is a refusal
    TEST_ASSERT_FALSE(find(view(text), "missing", v));
    TEST_ASSERT_EQUAL_STRING("a\\\"b\\\\c\\u000a", escape("a\"b\\c\n").c_str());
}

// -------------------------------------------------------------- commands
inline void test_plain_host_lines_are_not_commands() {
    for (const char* line : {"", "tare", "send 4444 0857617465720000 0b", "{", "{}", "{\"type\":\"live\",\"g\":1.0}",
                             "{\"cmd\":5}", "{\"cmd\":\"\"}", "{\"cmd\":\"hello\"", "[{\"cmd\":\"hello\"}]",
                             "{\"cmd\":\"hello\"} trailing"})
        TEST_ASSERT_TRUE_MESSAGE(nodecmd::parse(std::string(line)).kind == Kind::NotACommand, line);
    // and a JSON command is never a send line to the guard
    TEST_ASSERT_TRUE(hostline::parse_send("{\"cmd\":\"hello\"}", 1400).verdict == hostline::Verdict::NotOurs);
}

inline void test_the_simple_commands() {
    TEST_ASSERT_TRUE(nodecmd::parse(std::string("{\"cmd\":\"hello\"}")).kind == Kind::Hello);
    TEST_ASSERT_TRUE(nodecmd::parse(std::string(" { \"cmd\" : \"scan\" } ")).kind == Kind::Scan);
    TEST_ASSERT_TRUE(nodecmd::parse(std::string("{\"cmd\":\"forget\"}")).kind == Kind::Forget);
    TEST_ASSERT_TRUE(nodecmd::parse(std::string("{\"extra\":1,\"cmd\":\"ota_end\"}")).kind == Kind::OtaEnd);
    const nodecmd::Command odd = nodecmd::parse(std::string("{\"cmd\":\"reb\\\"oot\"}"));
    TEST_ASSERT_TRUE(odd.kind == Kind::Unknown);
    TEST_ASSERT_EQUAL_STRING("{\"re\":\"reb\\\"oot\",\"ok\":false,\"error\":\"unknown\"}",
                             nodecmd::reply_error(odd.name, "unknown").c_str());
    TEST_ASSERT_EQUAL_STRING("{\"re\":\"forget\",\"ok\":true}", nodecmd::reply_ok("forget").c_str());
    TEST_ASSERT_EQUAL_STRING("{\"re\":\"ota_chunk\",\"ok\":false,\"error\":\"order\",\"want\":7}",
                             nodecmd::reply_error("ota_chunk", "order", "\"want\":7").c_str());
}

inline void test_provision_with_a_network() {
    const nodecmd::Command c = nodecmd::parse(provision("Kitchen Net", "correct horse"));
    TEST_ASSERT_TRUE(c.kind == Kind::Provision && !c.bad && c.has_ssid);
    TEST_ASSERT_EQUAL_STRING("Kitchen Net", c.ssid.c_str());
    TEST_ASSERT_EQUAL_STRING("correct horse", c.psk.c_str());
    TEST_ASSERT_EQUAL_STRING(URL, c.server_url.c_str());
    TEST_ASSERT_EQUAL_STRING(TOKEN, c.token.c_str());
    // an open network is an empty password, said out loud
    TEST_ASSERT_FALSE(nodecmd::parse(provision("Cafe", "")).bad);
}

inline void test_provision_limits() {
    const std::string s32(32, 's'), s33(33, 's'), p63(63, 'p'), p64(64, 'p');
    const std::string t16(16, 't'), t15(15, 't'), t64(64, 't'), t65(65, 't');
    const std::string url120 = "http://" + std::string(113, 'h'), url121 = "http://" + std::string(114, 'h');
    TEST_ASSERT_FALSE(nodecmd::parse(provision(s32, p63, url120, t64)).bad);
    TEST_ASSERT_FALSE(nodecmd::parse(provision("a", "12345678", "http://h", t16)).bad);
    const std::string bad[] = {
        provision("", "12345678"),             // no name
        provision(s33, "12345678"),            // name too long
        provision("Net", "1234567"),           // seven characters is not a WPA password
        provision("Net", p64),                 // too long
        provision("Net", "12345678", "https://host.local:8420"),   // the node speaks plain http only
        provision("Net", "12345678", "http://"),                   // too short, and no host
        provision("Net", "12345678", url121),
        provision("Net", "12345678", "http://host.local:0"),
        provision("Net", "12345678", "http://user@host.local"),
        provision("Net", "12345678", URL, t15),
        provision("Net", "12345678", URL, t65),
        provision("Net", "12345678", URL, "has a space in it....."),
        provision("Net", "12345678", URL, "has+plus+and/slash+in+it"),
        "{\"cmd\":\"provision\",\"ssid\":\"Net\",\"server_url\":\"http://host.local:8420\",\"token\":\"abcdefghijklmnop\"}",  // no psk
        "{\"cmd\":\"provision\",\"ssid\":\"Net\",\"psk\":\"12345678\",\"token\":\"abcdefghijklmnop\"}",                       // no server
        "{\"cmd\":\"provision\",\"ssid\":\"Net\",\"psk\":\"12345678\",\"server_url\":\"http://host.local:8420\"}",            // no token
        "{\"cmd\":\"provision\",\"ssid\":7,\"psk\":\"12345678\",\"server_url\":\"http://host.local:8420\",\"token\":\"abcdefghijklmnop\"}",
        "{\"cmd\":\"provision\",\"psk\":\"12345678\",\"server_url\":\"http://host.local:8420\",\"token\":\"abcdefghijklmnop\"}",  // a password for nothing
        "{\"cmd\":\"provision\"}",
    };
    for (const std::string& line : bad) {
        const nodecmd::Command c = nodecmd::parse(line);
        TEST_ASSERT_TRUE_MESSAGE(c.kind == Kind::Provision && c.bad, line.c_str());
    }
}

inline void test_a_server_on_this_machine_is_a_bad_request() {
    // "localhost" said to a node means the node. The app never sends one.
    for (const char* url : {"http://localhost:8421", "http://LOCALHOST", "http://127.0.0.1:8421", "http://127.1.2.3",
                            "http://0.0.0.0:8421", "http://[::1]:8421", "http://::1"}) {
        TEST_ASSERT_FALSE_MESSAGE(nodecmd::valid_server_url(url), url);
        TEST_ASSERT_TRUE_MESSAGE(nodecmd::parse(provision("Net", "12345678", url)).bad, url);
    }
    for (const char* url : {"http://localhost.local:8421", "http://1127.0.0.1", "http://12.7.0.1", "http://host127.local"})
        TEST_ASSERT_TRUE_MESSAGE(nodecmd::valid_server_url(url), url);
}

inline std::string provision_with_id(const std::string& id) {
    return "{\"cmd\":\"provision\",\"ssid\":\"Net\",\"psk\":\"12345678\",\"server_url\":\"http://host.local:8421\","
           "\"server_id\":\"" + id + "\",\"token\":\"abcdefghijklmnop\"}";
}

inline void test_provision_server_id() {
    nodecmd::Command c = nodecmd::parse(provision_with_id("k3v9q2xw"));
    TEST_ASSERT_TRUE(c.kind == Kind::Provision && !c.bad);
    TEST_ASSERT_EQUAL_STRING("k3v9q2xw", c.server_id.c_str());
    TEST_ASSERT_FALSE(nodecmd::parse(provision_with_id("")).bad);                    // none
    TEST_ASSERT_TRUE(nodecmd::parse(provision("Net", "12345678")).server_id.empty()); // left out: none
    TEST_ASSERT_FALSE(nodecmd::parse(provision_with_id("abc123")).bad);              // six
    TEST_ASSERT_FALSE(nodecmd::parse(provision_with_id(std::string(32, 'z'))).bad);
    for (const std::string& id : {std::string("abc12"), std::string(33, 'z'), std::string("ABC123"), std::string("abc-123"),
                                  std::string("abc 123"), std::string("abc_123")})
        TEST_ASSERT_TRUE_MESSAGE(nodecmd::parse(provision_with_id(id)).bad, id.c_str());
    TEST_ASSERT_TRUE(nodecmd::parse(std::string(
        "{\"cmd\":\"provision\",\"server_url\":\"http://host.local:8421\",\"server_id\":7,\"token\":\"abcdefghijklmnop\"}")).bad);
    // with no ssid: the server, its id and the token alone
    c = nodecmd::parse(std::string(
        "{\"cmd\":\"provision\",\"server_url\":\"http://host.local:8421\",\"server_id\":\"k3v9q2xw\",\"token\":\"abcdefghijklmnop\"}"));
    TEST_ASSERT_TRUE(!c.bad && !c.has_ssid && c.server_id == "k3v9q2xw");
}

inline void test_which_browse_answer_is_my_server() {
    using nodehttp::Advert;
    const std::vector<Advert> seen = {
        {"neighbour1", "192.168.1.50", 8421},  // somebody else's notebook on the same network
        {"", "192.168.1.51", 8421},            // an app that says no id
        {"k3v9q2xw", "192.168.1.77", 8423},    // mine, on a new lease and a new port
    };
    nodehttp::Target t = nodehttp::pick_server(seen, "k3v9q2xw");
    TEST_ASSERT_TRUE(t.found());
    TEST_ASSERT_EQUAL_STRING("192.168.1.77", t.host.c_str());
    TEST_ASSERT_EQUAL_UINT16(8423, t.port);
    // never somebody else's, however alone it is
    TEST_ASSERT_FALSE(nodehttp::pick_server({seen[0]}, "k3v9q2xw").found());
    TEST_ASSERT_FALSE(nodehttp::pick_server({}, "k3v9q2xw").found());
    // a node with no id stored takes nobody: the stored url is all it has
    TEST_ASSERT_FALSE(nodehttp::pick_server(seen, "").found());
    // an id is the whole id
    TEST_ASSERT_FALSE(nodehttp::pick_server(seen, "k3v9q2x").found());
    TEST_ASSERT_FALSE(nodehttp::pick_server(seen, "K3V9Q2XW").found());
    // mine, but the answer had no address or no port: not usable; a second answer that has is
    t = nodehttp::pick_server({{"k3v9q2xw", "", 8421}, {"k3v9q2xw", "192.168.1.77", 0}}, "k3v9q2xw");
    TEST_ASSERT_FALSE(t.found());
    t = nodehttp::pick_server({{"k3v9q2xw", "", 8421}, {"k3v9q2xw", "192.168.1.78", 8421}}, "k3v9q2xw");
    TEST_ASSERT_EQUAL_STRING("192.168.1.78", t.host.c_str());
}

inline void test_provision_server_only() {
    const nodecmd::Command c = nodecmd::parse(std::string(
        "{\"cmd\":\"provision\",\"server_url\":\"http://192.168.1.10:8420\",\"token\":\"abcdefghijklmnop\"}"));
    TEST_ASSERT_TRUE(c.kind == Kind::Provision && !c.bad && !c.has_ssid);
    TEST_ASSERT_EQUAL_STRING("http://192.168.1.10:8420", c.server_url.c_str());
}

inline void test_hello_reply_says_what_it_should_and_no_secret() {
    nodecmd::Hello h;
    h.fw = "0.5.0";
    h.chip = "esp32s3";
    h.mac = "02:00:00:00:00:01";
    h.state = "unprovisioned";
    h.slot = "ota_0";
    h.flash_mb = 4;
    TEST_ASSERT_EQUAL_STRING(
        "{\"re\":\"hello\",\"ok\":true,\"node\":\"counter-node\",\"fw\":\"0.5.0\",\"chip\":\"esp32s3\","
        "\"mac\":\"02:00:00:00:00:01\",\"state\":\"unprovisioned\",\"route\":\"usb\",\"paired\":false,"
        "\"networks\":0,\"slot\":\"ota_0\",\"pending\":false,\"flash_mb\":4}",
        nodecmd::hello_reply(h).c_str());
    h.state = "online";
    h.route_wifi = h.joined = h.paired = h.pending = true;
    h.ssid = "Kitchen \"Net\"";
    h.ip = "192.168.1.23";
    h.rssi = -52;
    h.server_url = URL;
    h.networks = 2;
    const std::string r = nodecmd::hello_reply(h);
    TEST_ASSERT_TRUE(zkjson::is_object(zkjson::view(r)));
    TEST_ASSERT_TRUE(has(r, "\"route\":\"wifi\"") && has(r, "\"ssid\":\"Kitchen \\\"Net\\\"\"") &&
                     has(r, "\"ip\":\"192.168.1.23\"") && has(r, "\"rssi\":-52") &&
                     has(r, "\"server_url\":\"http://host.local:8420\"") && has(r, "\"paired\":true") &&
                     has(r, "\"networks\":2") && has(r, "\"pending\":true"));
    TEST_ASSERT_FALSE(has(r, "\"type\""));
    TEST_ASSERT_FALSE(has(r, "token") || has(r, "psk"));
    h.node = "box-node";  // the box node shares this code and says its own name
    TEST_ASSERT_TRUE(has(nodecmd::hello_reply(h), "\"node\":\"box-node\",\"fw\""));
}

inline void test_scan_reply() {
    std::vector<nodecmd::Seen> raw = {
        {"Weak", -80, 1, true}, {"Home", -60, 6, true}, {"", -30, 11, true},  // hidden
        {"Home", -48, 149, true},                                             // the same name, better on 5 GHz
        {"Open \"Cafe\"", -55, 3, false},
    };
    const std::vector<nodecmd::Seen> tidy = nodecmd::tidy_scan(raw);
    TEST_ASSERT_EQUAL_size_t(3, tidy.size());
    TEST_ASSERT_EQUAL_STRING("Home", tidy[0].ssid.c_str());
    TEST_ASSERT_EQUAL_INT(-48, tidy[0].rssi);
    TEST_ASSERT_EQUAL_INT(149, tidy[0].channel);
    TEST_ASSERT_EQUAL_STRING("Weak", tidy[2].ssid.c_str());
    TEST_ASSERT_EQUAL_STRING(
        "{\"re\":\"scan\",\"ok\":true,\"networks\":[{\"ssid\":\"Home\",\"rssi\":-48,\"ch\":149,\"secure\":true},"
        "{\"ssid\":\"Open \\\"Cafe\\\"\",\"rssi\":-55,\"ch\":3,\"secure\":false},"
        "{\"ssid\":\"Weak\",\"rssi\":-80,\"ch\":1,\"secure\":true}]}",
        nodecmd::scan_reply(raw).c_str());
    raw.clear();
    for (int i = 0; i < 40; i++) raw.push_back({"net" + std::to_string(i), -40 - i, 1, true});
    TEST_ASSERT_EQUAL_size_t(24, nodecmd::tidy_scan(raw).size());
    TEST_ASSERT_EQUAL_STRING("{\"re\":\"scan\",\"ok\":true,\"networks\":[]}", nodecmd::scan_reply({}).c_str());
}

inline void test_base64() {
    std::vector<uint8_t> out;
    TEST_ASSERT_TRUE(nodecmd::base64_decode("", 0, out) && out.empty());
    TEST_ASSERT_TRUE(nodecmd::base64_decode("Zm9vYmFy", 8, out));
    TEST_ASSERT_EQUAL_size_t(6, out.size());
    TEST_ASSERT_EQUAL_UINT8_ARRAY("foobar", out.data(), 6);
    TEST_ASSERT_TRUE(nodecmd::base64_decode("Zm9vYg==", 8, out) && out.size() == 4);
    TEST_ASSERT_TRUE(nodecmd::base64_decode("Zm9vYmE=", 8, out) && out.size() == 5);
    TEST_ASSERT_TRUE(nodecmd::base64_decode("+/+/", 4, out) && out[0] == 0xFB && out[1] == 0xFF && out[2] == 0xBF);
    for (const char* bad : {"Zm9", "Zm9v=", "Zm=v", "Z===", "====", "Zm9vYg==Zm9v", "Zm9-", "Zm 9", "Zm9v\n"})
        TEST_ASSERT_FALSE_MESSAGE(nodecmd::base64_decode(bad, strlen(bad), out), bad);
}

inline void test_ota_commands_and_their_limits() {
    const std::string sha(64, 'a');
    nodecmd::Command c = nodecmd::parse("{\"cmd\":\"ota_begin\",\"size\":1234567,\"sha256\":\"" + sha + "\"}");
    TEST_ASSERT_TRUE(c.kind == Kind::OtaBegin && !c.bad);
    TEST_ASSERT_EQUAL_UINT32(1234567, c.size);
    c = nodecmd::parse("{\"cmd\":\"ota_begin\",\"size\":10,\"sha256\":\"" + std::string(64, 'A') + "\"}");
    TEST_ASSERT_TRUE(!c.bad && c.sha256 == sha);  // compared in lower case
    for (const std::string& line : {
             std::string("{\"cmd\":\"ota_begin\"}"),
             "{\"cmd\":\"ota_begin\",\"size\":0,\"sha256\":\"" + sha + "\"}",
             "{\"cmd\":\"ota_begin\",\"size\":-5,\"sha256\":\"" + sha + "\"}",
             "{\"cmd\":\"ota_begin\",\"size\":\"12\",\"sha256\":\"" + sha + "\"}",
             "{\"cmd\":\"ota_begin\",\"size\":12.5,\"sha256\":\"" + sha + "\"}",
             "{\"cmd\":\"ota_begin\",\"size\":12,\"sha256\":\"" + std::string(63, 'a') + "\"}",
             "{\"cmd\":\"ota_begin\",\"size\":12,\"sha256\":\"" + std::string(64, 'g') + "\"}",
         })
        TEST_ASSERT_TRUE_MESSAGE(nodecmd::parse(line).bad, line.c_str());

    c = nodecmd::parse(std::string("{\"cmd\":\"ota_chunk\",\"i\":3,\"b64\":\"Zm9vYmFy\"}"));
    TEST_ASSERT_TRUE(c.kind == Kind::OtaChunk && !c.bad);
    TEST_ASSERT_EQUAL_UINT32(3, c.index);
    TEST_ASSERT_EQUAL_size_t(6, c.data.size());
    // a whole piece: 4096 bytes is 5464 characters, and the line fits in 8 kB
    const std::string full =
        "{\"cmd\":\"ota_chunk\",\"i\":641,\"b64\":\"" + std::string(5460, 'A') + "AA==\"}";
    TEST_ASSERT_TRUE(full.size() < nodecmd::MAX_LINE);
    TEST_ASSERT_TRUE(full.size() + 1 <= otaflow::line_max(nodecmd::OTA_CHUNK));
    TEST_ASSERT_EQUAL_UINT32(otaflow::CHUNK, nodecmd::OTA_CHUNK);
    c = nodecmd::parse(full);
    TEST_ASSERT_TRUE(!c.bad && c.data.size() == nodecmd::OTA_CHUNK);
    for (const std::string& line : {
             std::string("{\"cmd\":\"ota_chunk\",\"b64\":\"Zm9vYmFy\"}"),
             std::string("{\"cmd\":\"ota_chunk\",\"i\":0}"),
             std::string("{\"cmd\":\"ota_chunk\",\"i\":0,\"b64\":\"\"}"),
             std::string("{\"cmd\":\"ota_chunk\",\"i\":0,\"b64\":\"Zm9v!mFy\"}"),
             std::string("{\"cmd\":\"ota_chunk\",\"i\":0,\"b64\":12}"),
             "{\"cmd\":\"ota_chunk\",\"i\":0,\"b64\":\"" + std::string(5468, 'A') + "\"}",  // more than a piece
         })
        TEST_ASSERT_TRUE_MESSAGE(nodecmd::parse(line).bad, line.c_str());
}

// -------------------------------------------------------------- networks
inline void test_three_networks_and_who_makes_room() {
    netpolicy::Store store;
    TEST_ASSERT_TRUE(store.empty());
    store.remember("A", "password-a");
    store.remember("B", "password-b");
    store.remember("C", "");
    TEST_ASSERT_EQUAL_size_t(3, store.size());
    // a known name is replaced where it stands, and nobody is dropped
    store.remember("B", "password-b2");
    TEST_ASSERT_EQUAL_size_t(3, store.size());
    TEST_ASSERT_EQUAL_STRING("password-b2", store.find("B")->psk.c_str());
    // A was joined longest ago: it makes room for D
    store.remember("D", "password-d");
    TEST_ASSERT_EQUAL_size_t(3, store.size());
    TEST_ASSERT_NULL(store.find("A"));
    TEST_ASSERT_NOT_NULL(store.find("B"));
    TEST_ASSERT_NOT_NULL(store.find("C"));
    TEST_ASSERT_NOT_NULL(store.find("D"));
    // C is now the oldest, but joining it again saves it; B goes instead
    TEST_ASSERT_TRUE(store.joined("C"));
    TEST_ASSERT_FALSE(store.joined("C"));       // already the most recent: nothing to write
    TEST_ASSERT_FALSE(store.joined("nobody"));
    store.remember("E", "password-e");
    TEST_ASSERT_NULL(store.find("B"));
    TEST_ASSERT_NOT_NULL(store.find("C"));
    store.clear();
    TEST_ASSERT_TRUE(store.empty());
}

inline void test_store_survives_the_flash() {
    netpolicy::Store a, b;
    a.remember("A", "password-a");
    a.remember("B", "password-b");
    a.joined("A");
    b.load(a.networks(), a.counter());
    TEST_ASSERT_EQUAL_size_t(2, b.size());
    b.remember("C", "password-c");
    b.remember("D", "password-d");  // B was joined before A
    TEST_ASSERT_NULL(b.find("B"));
    TEST_ASSERT_NOT_NULL(b.find("A"));
    // a damaged store: an empty name, a repeat, a fourth, and a counter behind
    netpolicy::Store c;
    c.load({{"", "x", 1}, {"A", "1", 9}, {"A", "2", 3}, {"B", "", 2}, {"C", "", 1}, {"D", "", 5}}, 0);
    TEST_ASSERT_EQUAL_size_t(3, c.size());
    TEST_ASSERT_EQUAL_STRING("1", c.find("A")->psk.c_str());
    TEST_ASSERT_NULL(c.find("D"));
    TEST_ASSERT_TRUE(c.counter() >= 9);
}

inline void test_strongest_in_sight_is_tried_first() {
    netpolicy::Store store;
    store.remember("Old", "password-1");
    store.remember("Far", "password-2");
    store.remember("Near", "password-3");
    std::vector<netpolicy::Network> order =
        store.order({{"Far", -80}, {"Somebody Else", -20}, {"Near", -70}, {"Near", -40}});
    TEST_ASSERT_EQUAL_size_t(3, order.size());
    TEST_ASSERT_EQUAL_STRING("Near", order[0].ssid.c_str());
    TEST_ASSERT_EQUAL_STRING("Far", order[1].ssid.c_str());
    TEST_ASSERT_EQUAL_STRING("Old", order[2].ssid.c_str());  // not in sight: last
    // nothing in sight (hidden networks, or a scan that failed): most recent first
    order = store.order({});
    TEST_ASSERT_EQUAL_STRING("Near", order[0].ssid.c_str());
    TEST_ASSERT_EQUAL_STRING("Old", order[2].ssid.c_str());
    TEST_ASSERT_TRUE(netpolicy::Store().order({{"Near", -40}}).empty());
}

inline void test_three_rounds_then_idle_then_every_ten_minutes() {
    netpolicy::GiveUp g;
    TEST_ASSERT_FALSE(g.round_failed(1000));
    TEST_ASSERT_FALSE(g.round_failed(2000));
    TEST_ASSERT_FALSE(g.idle());
    TEST_ASSERT_TRUE(g.round_failed(3000));
    TEST_ASSERT_TRUE(g.idle());
    TEST_ASSERT_FALSE(g.time_to_retry(3000 + 599999));
    TEST_ASSERT_TRUE(g.time_to_retry(3000 + 600000));
    TEST_ASSERT_FALSE(g.idle());
    TEST_ASSERT_TRUE(g.round_failed(700000));  // one round, and idle again
    TEST_ASSERT_FALSE(g.time_to_retry(700000 + 1000));
    g.reset();                                 // a provision: at once, and three rounds again
    TEST_ASSERT_FALSE(g.idle());
    TEST_ASSERT_FALSE(g.round_failed(0));
    TEST_ASSERT_FALSE(g.round_failed(0));
    g.joined();
    TEST_ASSERT_FALSE(g.round_failed(0));
    // across the 49-day rollover of millis()
    netpolicy::GiveUp w;
    w.round_failed(0);
    w.round_failed(0);
    TEST_ASSERT_TRUE(w.round_failed(0xFFFFFF00u));
    TEST_ASSERT_FALSE(w.time_to_retry(0x100));
    TEST_ASSERT_TRUE(w.time_to_retry(0xFFFFFF00u + 600000u));
}

inline void test_why_a_join_failed() {
    using netpolicy::JoinFault;
    TEST_ASSERT_TRUE(netpolicy::join_fault(15) == JoinFault::Auth);
    TEST_ASSERT_TRUE(netpolicy::join_fault(202) == JoinFault::Auth);
    TEST_ASSERT_TRUE(netpolicy::join_fault(201) == JoinFault::NotFound);
    TEST_ASSERT_TRUE(netpolicy::join_fault(8) == JoinFault::Other);  // we left
    TEST_ASSERT_EQUAL_STRING("auth", netpolicy::provision_error(1, 3));
    TEST_ASSERT_EQUAL_STRING("not_found", netpolicy::provision_error(0, 2));
    TEST_ASSERT_EQUAL_STRING("timeout", netpolicy::provision_error(0, 0));
}

// ----------------------------------------------------------------- queue
inline std::string live(int g) { return "{\"type\":\"live\",\"g\":" + std::to_string(g) + ".0,\"stable\":false,\"ts\":1}"; }
inline std::string weight(int g) { return "{\"type\":\"weight\",\"g\":" + std::to_string(g) + ".0,\"stable\":true,\"ts\":1}"; }

inline void test_queue_keeps_order_and_posts_whole_lines() {
    linequeue::LineQueue q;
    TEST_ASSERT_TRUE(q.empty());
    TEST_ASSERT_EQUAL_STRING("", q.take().c_str());
    q.push(weight(1));
    q.push(live(2));
    q.push("{\"type\":\"tag\",\"uid\":\"04a1b2c3\",\"ts\":5}");
    TEST_ASSERT_EQUAL_STRING((weight(1) + "\n" + live(2) + "\n{\"type\":\"tag\",\"uid\":\"04a1b2c3\",\"ts\":5}\n").c_str(),
                             q.take().c_str());
    TEST_ASSERT_TRUE(q.empty());
    TEST_ASSERT_EQUAL_size_t(0, q.bytes());
    TEST_ASSERT_FALSE(q.push(""));
    TEST_ASSERT_FALSE(q.push("two\nlines"));
    TEST_ASSERT_FALSE(q.push(std::string(600, 'x')));  // no line of the node's is this long
}

inline void test_a_post_is_at_most_8k() {
    linequeue::LineQueue q(64 * 1024);
    for (int i = 0; i < 400; i++) q.push(weight(100 + i));
    size_t lines = 0;
    while (!q.empty()) {
        const std::string body = q.take();
        TEST_ASSERT_TRUE(body.size() <= linequeue::POST_MAX);
        TEST_ASSERT_TRUE(!body.empty() && body.back() == '\n');
        for (const char c : body) lines += c == '\n';
    }
    TEST_ASSERT_EQUAL_size_t(400, lines);
}

inline void test_overflow_drops_live_lines_first() {
    const size_t each = weight(100).size() + 1;
    linequeue::LineQueue q(each * 6);
    q.push(weight(100));
    q.push(live(101));
    q.push(live(102));
    q.push(weight(103));
    q.push(live(104));
    q.push(weight(105));
    TEST_ASSERT_EQUAL_size_t(6, q.size());
    // full. A new weight pushes out the oldest live line, not the oldest line.
    TEST_ASSERT_TRUE(q.push(weight(106)));
    TEST_ASSERT_TRUE(q.push(weight(107)));
    TEST_ASSERT_TRUE(q.push(live(108)));  // a newer live line replaces the last older one
    std::string body = q.take();
    TEST_ASSERT_FALSE(has(body, "101") || has(body, "102") || has(body, "104"));
    TEST_ASSERT_TRUE(has(body, "100") && has(body, "103") && has(body, "105") && has(body, "106") &&
                     has(body, "107") && has(body, "108"));
    TEST_ASSERT_EQUAL_UINT32(3, q.dropped());

    // nothing live left to drop: a live line is not worth a weight ...
    linequeue::LineQueue full(each * 3);
    full.push(weight(200));
    full.push(weight(201));
    full.push(weight(202));
    TEST_ASSERT_FALSE(full.push(live(203)));
    TEST_ASSERT_EQUAL_size_t(3, full.size());
    // ... and a new weight pushes out the oldest
    TEST_ASSERT_TRUE(full.push(weight(204)));
    body = full.take();
    TEST_ASSERT_FALSE(has(body, "200") || has(body, "203"));
    TEST_ASSERT_TRUE(has(body, "201") && has(body, "204"));
}

inline void test_falling_back_to_usb_prints_what_was_waiting() {
    linequeue::LineQueue q;
    q.push(weight(1));
    q.push(live(2));
    q.push("{\"type\":\"tare\",\"ts\":9}");
    const std::vector<std::string> lines = q.drain();
    TEST_ASSERT_EQUAL_size_t(2, lines.size());  // the live line is stale by now
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"tare\",\"ts\":9}", lines[1].c_str());
    TEST_ASSERT_TRUE(q.empty());
    const std::vector<std::string> sent = linequeue::lines_worth_printing(weight(1) + "\n" + live(2) + "\n" + weight(3) + "\n");
    TEST_ASSERT_EQUAL_size_t(2, sent.size());
    TEST_ASSERT_EQUAL_STRING(weight(3).c_str(), sent[1].c_str());
}

inline void test_one_route_at_a_time() {
    using linequeue::Route;
    Route r;
    TEST_ASSERT_FALSE(r.wifi());
    TEST_ASSERT_TRUE(r.due(0, false));                       // the first post goes at once
    TEST_ASSERT_TRUE(r.posted(Route::Post::Ok, 1000));       // and it changes the route
    TEST_ASSERT_TRUE(r.wifi());
    TEST_ASSERT_FALSE(r.due(1100, true));                    // lines wait 200 ms to go together
    TEST_ASSERT_TRUE(r.due(1200, true));
    TEST_ASSERT_FALSE(r.due(1200, false));                   // nothing to say: a heartbeat every 10 s
    TEST_ASSERT_FALSE(r.due(10999, false));
    TEST_ASSERT_TRUE(r.due(11000, false));
    // two failures are not yet a change of route, and are tried again soon
    TEST_ASSERT_FALSE(r.posted(Route::Post::Failed, 11000));
    TEST_ASSERT_TRUE(r.due(11200, false));
    TEST_ASSERT_FALSE(r.posted(Route::Post::Failed, 11200));
    TEST_ASSERT_TRUE(r.wifi());
    TEST_ASSERT_FALSE(r.posted(Route::Post::Ok, 11400));     // a success in between starts the count again
    TEST_ASSERT_FALSE(r.posted(Route::Post::Failed, 12000));
    TEST_ASSERT_FALSE(r.posted(Route::Post::Failed, 12200));
    TEST_ASSERT_TRUE(r.posted(Route::Post::Failed, 12400));  // the third in a row
    TEST_ASSERT_FALSE(r.wifi());
    // on usb: a post every 10 s, lines or no lines
    TEST_ASSERT_FALSE(r.due(13000, true));
    TEST_ASSERT_TRUE(r.due(22400, false));
    TEST_ASSERT_FALSE(r.posted(Route::Post::Failed, 22400));
    TEST_ASSERT_TRUE(r.posted(Route::Post::Ok, 32400));
    TEST_ASSERT_TRUE(r.wifi());
}

inline void test_401_stops_posting_for_a_minute() {
    using linequeue::Route;
    Route r;
    r.posted(Route::Post::Ok, 0);
    TEST_ASSERT_TRUE(r.posted(Route::Post::Unauthorized, 1000));  // off wifi at once: these lines are nobody's
    TEST_ASSERT_TRUE(r.unpaired());
    TEST_ASSERT_FALSE(r.due(1000 + 59999, true));
    TEST_ASSERT_FALSE(r.link_down());
    TEST_ASSERT_FALSE(r.due(1000 + 59999, true));                 // losing Wi-Fi does not shorten the minute
    TEST_ASSERT_TRUE(r.due(1000 + 60000, false));
    r.posted(Route::Post::Unauthorized, 61000);
    r.fresh();                                                    // a new token: at once
    TEST_ASSERT_TRUE(r.due(61001, false));
    TEST_ASSERT_FALSE(r.unpaired());
    // Wi-Fi dropping takes the route with it, and the next post is at once
    Route d;
    d.posted(Route::Post::Ok, 0);
    TEST_ASSERT_TRUE(d.link_down());
    TEST_ASSERT_FALSE(d.wifi());
    TEST_ASSERT_TRUE(d.due(1, false));
}

// ------------------------------------------------------------------- ota
inline void test_sha256_in_pieces() {
    zksha256::Sha256 sha;
    TEST_ASSERT_EQUAL_STRING("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", sha.finish_hex().c_str());
    sha.reset();
    sha.update((const uint8_t*)"abc", 3);
    TEST_ASSERT_EQUAL_STRING("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", sha.finish_hex().c_str());
    sha.reset();
    const char* two_blocks = "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq";
    sha.update((const uint8_t*)two_blocks, strlen(two_blocks));
    TEST_ASSERT_EQUAL_STRING("248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1", sha.finish_hex().c_str());
    // a million 'a', fed in the uneven pieces an image arrives in, and
    // checked against the node's other SHA-256 (lib/vsv3) on the same bytes
    const std::string million(1000000, 'a');
    sha.reset();
    size_t at = 0;
    for (size_t step = 1; at < million.size(); step = step * 7 % 4099 + 1) {
        const size_t n = std::min(step, million.size() - at);
        sha.update((const uint8_t*)million.data() + at, n);
        at += n;
    }
    const std::string hex = sha.finish_hex();
    TEST_ASSERT_EQUAL_STRING("cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0", hex.c_str());
    uint8_t whole[32], pieces[32];
    vsv3::sha256((const uint8_t*)million.data(), million.size(), whole);
    sha.reset();
    sha.update((const uint8_t*)million.data(), 4096);
    sha.update((const uint8_t*)million.data() + 4096, million.size() - 4096);
    sha.finish(pieces);
    TEST_ASSERT_EQUAL_HEX8_ARRAY(whole, pieces, 32);
}

inline void test_ota_pieces_in_order() {
    using otaflow::Verdict;
    otaflow::OtaFlow f;
    const uint32_t size = 4096 * 2 + 100;
    TEST_ASSERT_TRUE(f.chunk(0, 4096, 0) == Verdict::BadRequest);  // nothing begun
    TEST_ASSERT_TRUE(f.end() == Verdict::BadRequest);
    TEST_ASSERT_TRUE(f.begin(size, 0x1E0000, false, 0) == Verdict::Ok);
    TEST_ASSERT_TRUE(f.chunk(1, 4096, 10) == Verdict::Order);      // out of turn
    TEST_ASSERT_EQUAL_UINT32(0, f.want());
    TEST_ASSERT_TRUE(f.chunk(0, 4096, 10) == Verdict::Ok);
    f.wrote(4096);
    TEST_ASSERT_TRUE(f.chunk(0, 4096, 20) == Verdict::Order);      // sent twice: the reply was lost
    TEST_ASSERT_EQUAL_UINT32(1, f.want());
    TEST_ASSERT_TRUE(f.end() == Verdict::Order);                   // not all here yet
    TEST_ASSERT_TRUE(f.chunk(1, 1000, 20) == Verdict::BadRequest); // a short piece that is not the last
    TEST_ASSERT_TRUE(f.chunk(1, 4096, 20) == Verdict::Ok);
    f.wrote(4096);
    TEST_ASSERT_TRUE(f.chunk(2, 4096, 30) == Verdict::BadRequest); // the last is what is left, no more
    TEST_ASSERT_TRUE(f.chunk(2, 100, 30) == Verdict::Ok);
    f.wrote(100);
    TEST_ASSERT_TRUE(f.chunk(3, 1, 40) == Verdict::Order);         // nothing is wanted after the last
    TEST_ASSERT_TRUE(f.end() == Verdict::Ok);
    TEST_ASSERT_EQUAL_UINT32(size, f.received());
    f.finish();
    TEST_ASSERT_FALSE(f.active());
}

inline void test_ota_refusals() {
    using otaflow::Verdict;
    otaflow::OtaFlow f;
    TEST_ASSERT_TRUE(f.begin(1000, 0, false, 0) == Verdict::NoOta);              // one slot: needs a full flash
    TEST_ASSERT_TRUE(f.begin(0x1E0001, 0x1E0000, false, 0) == Verdict::TooBig);
    TEST_ASSERT_TRUE(f.begin(1000, 0x1E0000, true, 0) == Verdict::Busy);         // Wi-Fi is fetching one
    TEST_ASSERT_FALSE(f.active());
    TEST_ASSERT_TRUE(f.begin(0x1E0000, 0x1E0000, false, 0) == Verdict::Ok);      // exactly the slot fits
    TEST_ASSERT_TRUE(f.begin(1000, 0x1E0000, false, 5000) == Verdict::Busy);     // one at a time
    TEST_ASSERT_EQUAL_STRING("too_big", otaflow::name(Verdict::TooBig));
    TEST_ASSERT_EQUAL_STRING("no_ota", otaflow::name(Verdict::NoOta));
    TEST_ASSERT_EQUAL_STRING("order", otaflow::name(Verdict::Order));
    TEST_ASSERT_EQUAL_STRING("busy", otaflow::name(Verdict::Busy));
}

inline void test_ota_is_abandoned_after_30_s_of_silence() {
    using otaflow::Verdict;
    otaflow::OtaFlow f;
    f.begin(10000, 0x1E0000, false, 1000);
    TEST_ASSERT_FALSE(f.abandoned(30999));
    TEST_ASSERT_TRUE(f.chunk(0, 4096, 30999) == Verdict::Ok);  // a piece starts the 30 s again
    f.wrote(4096);
    TEST_ASSERT_FALSE(f.abandoned(60000));
    TEST_ASSERT_TRUE(f.abandoned(60999));
    TEST_ASSERT_FALSE(f.abandoned(61000));                     // said once
    TEST_ASSERT_FALSE(f.active());
    TEST_ASSERT_TRUE(f.chunk(1, 4096, 61000) == Verdict::BadRequest);
    // and a host that died mid-way does not lock the next one out for ever
    f.begin(10000, 0x1E0000, false, 100000);
    TEST_ASSERT_TRUE(f.begin(20000, 0x1E0000, false, 130000) == Verdict::Ok);
    TEST_ASSERT_EQUAL_UINT32(20000, f.size());
    TEST_ASSERT_EQUAL_UINT32(0, f.want());
}

inline void test_ota_window_fits_the_receive_buffer() {
    using otaflow::line_max;
    using otaflow::window_for;
    // A piece's line as the host really writes it, index at its longest.
    const std::string line =
        "{\"cmd\":\"ota_chunk\",\"i\":4294967295,\"b64\":\"" + std::string(5464, 'A') + "\"}\n";
    TEST_ASSERT_TRUE(line.size() <= line_max(4096));
    TEST_ASSERT_TRUE(line_max(4096) < nodecmd::MAX_LINE);
    TEST_ASSERT_EQUAL_UINT32(4, window_for(32768));
    TEST_ASSERT_EQUAL_UINT32(1, window_for(12288));   // the 0.5.0 buffer: one line, and room
    TEST_ASSERT_EQUAL_UINT32(0, window_for(4096));    // not even one: no window is offered
    TEST_ASSERT_EQUAL_UINT32(0, window_for(0));
    TEST_ASSERT_EQUAL_UINT32(otaflow::WINDOW_MAX, window_for(1u << 20));  // never more than eight
    // Whatever the buffer, a full window leaves a quarter of it free.
    for (uint32_t buffer = 256; buffer <= 131072; buffer += 1024) {
        const uint32_t held = window_for(buffer) * line_max(4096);
        TEST_ASSERT_TRUE(held <= buffer - buffer / 4);
    }
    TEST_ASSERT_EQUAL_UINT32(2, window_for(16384, 3072));  // sized from the piece, not a constant
}

// A window of pieces sent back to back, one of them lost on the way: every
// piece is answered in the order it came, nothing out of turn is written,
// and the ones behind the gap all ask for the same piece.
inline void test_ota_goes_back_to_the_piece_it_lost() {
    using otaflow::Verdict;
    otaflow::OtaFlow f;
    const uint32_t c = otaflow::CHUNK;
    TEST_ASSERT_TRUE(f.begin(c * 6, 0x1E0000, false, 0) == Verdict::Ok);
    const auto take = [&](uint32_t i) {
        const Verdict v = f.chunk(i, c, 100);
        if (v == Verdict::Ok) f.wrote(c);
        return v;
    };
    TEST_ASSERT_TRUE(take(0) == Verdict::Ok);
    TEST_ASSERT_TRUE(take(1) == Verdict::Ok);
    // 2 never arrived; 3, 4 and 5 were already on their way
    for (uint32_t i = 3; i <= 5; i++) {
        TEST_ASSERT_TRUE(take(i) == Verdict::Order);
        TEST_ASSERT_EQUAL_UINT32(2, f.want());
        TEST_ASSERT_EQUAL_UINT32(c * 2, f.received());  // and not a byte of them was counted
    }
    TEST_ASSERT_TRUE(f.end() == Verdict::Order);
    // the host goes back to 2 and carries on from there
    for (uint32_t i = 2; i <= 5; i++) TEST_ASSERT_TRUE(take(i) == Verdict::Ok);
    // a piece from before the gap, sent twice, is not written twice
    TEST_ASSERT_TRUE(take(1) == Verdict::Order);
    TEST_ASSERT_EQUAL_UINT32(6, f.want());
    TEST_ASSERT_EQUAL_UINT32(c * 6, f.received());
    TEST_ASSERT_TRUE(f.end() == Verdict::Ok);
}

// Out of turn is not "a piece": it does not start the 30 s again.
inline void test_ota_pieces_out_of_turn_do_not_keep_it_alive() {
    using otaflow::Verdict;
    otaflow::OtaFlow f;
    f.begin(otaflow::CHUNK * 4, 0x1E0000, false, 0);
    TEST_ASSERT_TRUE(f.chunk(2, otaflow::CHUNK, 29000) == Verdict::Order);
    TEST_ASSERT_TRUE(f.abandoned(30000));
}

// While the slot is erased nothing is taken and the 30 s do not run.
inline void test_ota_waits_for_the_slot_to_be_erased() {
    using otaflow::Verdict;
    otaflow::OtaFlow f;
    const uint32_t c = otaflow::CHUNK;
    TEST_ASSERT_TRUE(f.begin(c * 2, 0x1E0000, false, 1000) == Verdict::Ok);
    f.opening();
    TEST_ASSERT_TRUE(f.is_opening());
    TEST_ASSERT_TRUE(f.chunk(0, c, 2000) == Verdict::Busy);
    TEST_ASSERT_TRUE(f.end() == Verdict::Busy);
    TEST_ASSERT_FALSE(f.abandoned(90000));                                   // a slow erase is not silence
    TEST_ASSERT_TRUE(f.begin(c, 0x1E0000, false, 90000) == Verdict::Busy);   // and cannot be begun over
    f.opened(90000);
    TEST_ASSERT_FALSE(f.is_opening());
    TEST_ASSERT_FALSE(f.abandoned(119999));                                  // 30 s from when it was ready
    TEST_ASSERT_TRUE(f.chunk(0, c, 119999) == Verdict::Ok);
    f.wrote(c);
    TEST_ASSERT_TRUE(f.abandoned(149999));
    // given up while opening (the erase failed): free at once
    TEST_ASSERT_TRUE(f.begin(c, 0x1E0000, false, 200000) == Verdict::Ok);
    f.opening();
    f.finish();
    TEST_ASSERT_FALSE(f.active());
    TEST_ASSERT_TRUE(f.begin(c, 0x1E0000, false, 200001) == Verdict::Ok);
    TEST_ASSERT_FALSE(f.is_opening());
}

inline void test_proving_a_new_image() {
    using Act = otaflow::Prover::Act;
    otaflow::Prover p;
    // flashed whole by esptool: not pending, nothing to prove, never rolls back
    p.begin(false, 300000);
    TEST_ASSERT_TRUE(p.hello_answered(false) == Act::None);
    TEST_ASSERT_TRUE(p.post_succeeded() == Act::None);
    TEST_ASSERT_TRUE(p.tick(999999) == Act::None);
    // pending, with networks: a hello is not enough, a 2xx is
    p.begin(true, 300000);
    TEST_ASSERT_TRUE(p.hello_answered(true) == Act::None);
    TEST_ASSERT_TRUE(p.pending());
    TEST_ASSERT_TRUE(p.tick(299999) == Act::None);
    TEST_ASSERT_TRUE(p.post_succeeded() == Act::Keep);
    TEST_ASSERT_FALSE(p.pending());
    TEST_ASSERT_TRUE(p.post_succeeded() == Act::None);  // once
    TEST_ASSERT_TRUE(p.tick(300000) == Act::None);
    // pending, no network stored: for it alone a hello counts
    p.begin(true, 300000);
    TEST_ASSERT_TRUE(p.hello_answered(false) == Act::Keep);
    TEST_ASSERT_TRUE(p.tick(300000) == Act::None);
    // neither within five minutes: back, and said once
    p.begin(true, 300000);
    TEST_ASSERT_TRUE(p.tick(299999) == Act::None);
    TEST_ASSERT_TRUE(p.tick(300000) == Act::RollBack);
    TEST_ASSERT_TRUE(p.tick(300001) == Act::None);
    TEST_ASSERT_TRUE(p.post_succeeded() == Act::None);  // too late
    // the image built to fail never keeps itself, whatever happens
    p.begin(true, 45000, true);
    TEST_ASSERT_TRUE(p.hello_answered(false) == Act::None);
    TEST_ASSERT_TRUE(p.post_succeeded() == Act::None);
    TEST_ASSERT_TRUE(p.pending());
    TEST_ASSERT_TRUE(p.tick(44999) == Act::None);
    TEST_ASSERT_TRUE(p.tick(45000) == Act::RollBack);
}

// ------------------------------------------------------------------ http
inline void test_server_urls() {
    nodehttp::Url u;
    TEST_ASSERT_TRUE(nodehttp::parse_url("http://host.local:8420", u));
    TEST_ASSERT_EQUAL_STRING("host.local", u.host.c_str());
    TEST_ASSERT_EQUAL_UINT16(8420, u.port);
    TEST_ASSERT_EQUAL_STRING("", u.base.c_str());
    TEST_ASSERT_TRUE(u.local());
    TEST_ASSERT_EQUAL_STRING("host", u.mdns_name().c_str());
    TEST_ASSERT_EQUAL_STRING("http://192.168.1.10:8420/api/nodes/lines",
                             nodehttp::build_url(u, {"192.168.1.10", u.port}, nodehttp::LINES_PATH).c_str());

    TEST_ASSERT_TRUE(nodehttp::parse_url("http://192.168.1.10", u));
    TEST_ASSERT_EQUAL_UINT16(80, u.port);
    TEST_ASSERT_FALSE(u.local());
    TEST_ASSERT_EQUAL_STRING("http://192.168.1.10/api/nodes/firmware/esp32s3.bin",
                             nodehttp::build_url(u, {u.host, u.port}, "/api/nodes/firmware/esp32s3.bin").c_str());

    TEST_ASSERT_TRUE(nodehttp::parse_url("http://Bakery-Mac.LOCAL:8420/zakvaska/", u));
    TEST_ASSERT_TRUE(u.local());
    TEST_ASSERT_EQUAL_STRING("Bakery-Mac", u.mdns_name().c_str());
    TEST_ASSERT_EQUAL_STRING("/zakvaska", u.base.c_str());  // no slash twice
    // the browse said another port: it wins, and the base stays
    TEST_ASSERT_EQUAL_STRING("http://10.0.0.2:8421/zakvaska/api/nodes/lines",
                             nodehttp::build_url(u, {"10.0.0.2", 8421}, nodehttp::LINES_PATH).c_str());

    TEST_ASSERT_TRUE(nodehttp::parse_url("http://notlocal.example", u));
    TEST_ASSERT_FALSE(u.local());
    TEST_ASSERT_TRUE(nodehttp::parse_url("http://local", u));
    TEST_ASSERT_FALSE(u.local());

    for (const char* bad : {"", "http://", "https://host.local", "host.local:8420", "http://:8420", "http://host:",
                            "http://host:0", "http://host:65536", "http://host:80x", "http://user:pw@host",
                            "http://host/path?query=1", "http://host/#frag", "http://ho st", "http://[fe80::1]:8420",
                            "http://.local", "ftp://host"})
        TEST_ASSERT_FALSE_MESSAGE(nodehttp::parse_url(bad, u), bad);
}

inline void test_headers() {
    nodehttp::Ident who;
    who.token = TOKEN;
    who.mac = "02:00:00:00:00:01";
    who.fw = "0.5.0";
    who.chip = "esp32s3";
    who.slot = "ota_0";
    nodehttp::Headers h = nodehttp::lines_headers(who);
    TEST_ASSERT_EQUAL_size_t(7, h.size());
    const char* names[] = {"X-Node-Token", "X-Node-Mac", "X-Node-Fw", "X-Node-Chip", "X-Node-Slot", "X-Node-Pending", "Content-Type"};
    const char* values[] = {TOKEN, "02:00:00:00:00:01", "0.5.0", "esp32s3", "ota_0", "0", "text/plain"};
    for (size_t i = 0; i < h.size(); i++) {
        TEST_ASSERT_EQUAL_STRING(names[i], h[i].first.c_str());
        TEST_ASSERT_EQUAL_STRING(values[i], h[i].second.c_str());
    }
    who.pending = true;
    TEST_ASSERT_EQUAL_STRING("1", nodehttp::lines_headers(who)[5].second.c_str());
    h = nodehttp::firmware_headers(who);
    TEST_ASSERT_EQUAL_size_t(2, h.size());
    TEST_ASSERT_EQUAL_STRING("X-Node-Token", h[0].first.c_str());
    TEST_ASSERT_EQUAL_STRING("X-Node-Mac", h[1].first.c_str());
    const uint8_t mac[6] = {0x02, 0x00, 0xAB, 0xCD, 0xEF, 0x01};
    TEST_ASSERT_EQUAL_STRING("02:00:ab:cd:ef:01", nodehttp::format_mac(mac).c_str());
}

inline void test_the_servers_answer() {
    const std::string sha(64, 'b');
    nodehttp::Answer a = nodehttp::parse_answer(
        "{\"commands\":[\"tare\",\"send 4444 0857617465720000 0b\"],\"ota\":{\"url\":\"/api/nodes/firmware/esp32s3.bin\","
        "\"version\":\"0.5.1\",\"size\":1234567,\"sha256\":\"" + sha + "\"}}");
    TEST_ASSERT_EQUAL_size_t(2, a.commands.size());
    TEST_ASSERT_EQUAL_STRING("tare", a.commands[0].c_str());
    TEST_ASSERT_TRUE(a.ota && !a.ota_bad);
    TEST_ASSERT_EQUAL_STRING("/api/nodes/firmware/esp32s3.bin", a.ota_url.c_str());
    TEST_ASSERT_EQUAL_STRING("0.5.1", a.ota_version.c_str());
    TEST_ASSERT_EQUAL_UINT32(1234567, a.ota_size);
    TEST_ASSERT_EQUAL_STRING(sha.c_str(), a.ota_sha256.c_str());

    // the usual answer, and things that are still a 2xx with nothing to do
    for (const char* quiet : {"{\"commands\":[]}", "{}", "", "OK", "{\"commands\":null,\"ota\":null}", "{\"commands\":\"tare\"}"}) {
        a = nodehttp::parse_answer(quiet);
        TEST_ASSERT_TRUE_MESSAGE(a.commands.empty() && !a.ota && !a.ota_bad, quiet);
    }
    // what is not a line is not passed on as one
    a = nodehttp::parse_answer("{\"commands\":[\"tare\",5,\"\",\"tare\\nsend 4444 00 00\",{\"x\":1},\"tare\"]}");
    TEST_ASSERT_EQUAL_size_t(2, a.commands.size());
    // an offer that cannot be used is said to be bad, and is not taken
    for (const std::string& offer : {
             std::string("{\"ota\":{}}"),
             "{\"ota\":{\"url\":\"http://elsewhere.example/fw.bin\",\"size\":10,\"sha256\":\"" + sha + "\"}}",  // only the node's own server
             "{\"ota\":{\"url\":\"/fw.bin\",\"size\":0,\"sha256\":\"" + sha + "\"}}",
             std::string("{\"ota\":{\"url\":\"/fw.bin\",\"size\":10,\"sha256\":\"short\"}}"),
             "{\"ota\":{\"url\":\"/fw bin\",\"size\":10,\"sha256\":\"" + sha + "\"}}",
         }) {
        a = nodehttp::parse_answer(offer);
        TEST_ASSERT_TRUE_MESSAGE(!a.ota && a.ota_bad, offer.c_str());
    }
}

inline void test_commands_from_the_server_meet_the_same_guard() {
    // Whatever the answer carries, each line is only ever handed to
    // hostline: a JSON command in it is not a host line, and a destructive
    // opcode is refused as it is from USB.
    const nodehttp::Answer a = nodehttp::parse_answer(
        "{\"commands\":[\"send a087 01 01\",\"{\\\"cmd\\\":\\\"forget\\\"}\",\"send 4444 0857617465720000 0b\"]}");
    TEST_ASSERT_EQUAL_size_t(3, a.commands.size());
    TEST_ASSERT_TRUE(hostline::parse_send(a.commands[0], 1400).verdict == hostline::Verdict::NotOurs);
    TEST_ASSERT_TRUE(hostline::parse_send(a.commands[1], 1400).verdict == hostline::Verdict::NotOurs);
    TEST_ASSERT_TRUE(hostline::parse_send(a.commands[2], 1400).verdict == hostline::Verdict::Send);
}

inline void run_all() {
    RUN_TEST(test_json_reads_only_sound_objects);
    RUN_TEST(test_json_values);
    RUN_TEST(test_plain_host_lines_are_not_commands);
    RUN_TEST(test_the_simple_commands);
    RUN_TEST(test_provision_with_a_network);
    RUN_TEST(test_provision_limits);
    RUN_TEST(test_a_server_on_this_machine_is_a_bad_request);
    RUN_TEST(test_provision_server_id);
    RUN_TEST(test_which_browse_answer_is_my_server);
    RUN_TEST(test_provision_server_only);
    RUN_TEST(test_hello_reply_says_what_it_should_and_no_secret);
    RUN_TEST(test_scan_reply);
    RUN_TEST(test_base64);
    RUN_TEST(test_ota_commands_and_their_limits);
    RUN_TEST(test_three_networks_and_who_makes_room);
    RUN_TEST(test_store_survives_the_flash);
    RUN_TEST(test_strongest_in_sight_is_tried_first);
    RUN_TEST(test_three_rounds_then_idle_then_every_ten_minutes);
    RUN_TEST(test_why_a_join_failed);
    RUN_TEST(test_queue_keeps_order_and_posts_whole_lines);
    RUN_TEST(test_a_post_is_at_most_8k);
    RUN_TEST(test_overflow_drops_live_lines_first);
    RUN_TEST(test_falling_back_to_usb_prints_what_was_waiting);
    RUN_TEST(test_one_route_at_a_time);
    RUN_TEST(test_401_stops_posting_for_a_minute);
    RUN_TEST(test_sha256_in_pieces);
    RUN_TEST(test_ota_pieces_in_order);
    RUN_TEST(test_ota_refusals);
    RUN_TEST(test_ota_is_abandoned_after_30_s_of_silence);
    RUN_TEST(test_ota_window_fits_the_receive_buffer);
    RUN_TEST(test_ota_goes_back_to_the_piece_it_lost);
    RUN_TEST(test_ota_pieces_out_of_turn_do_not_keep_it_alive);
    RUN_TEST(test_ota_waits_for_the_slot_to_be_erased);
    RUN_TEST(test_proving_a_new_image);
    RUN_TEST(test_server_urls);
    RUN_TEST(test_headers);
    RUN_TEST(test_the_servers_answer);
    RUN_TEST(test_commands_from_the_server_meet_the_same_guard);
}

}  // namespace nodeproto_tests
