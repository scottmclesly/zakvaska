// Counter node: the Cosori scale's weight, and which jar's tag is on the
// reader (src/nfc.cpp), as JSON lines.
//
// Scans for the scale, does the VSV3 handshake (lib/vsv3, docs/cosori-protocol.md),
// and says one line per settled weight and per tare:
//
//   {"type":"weight","g":518.0,"stable":true,"ts":123456}
//   {"type":"tare","ts":123999}
//   {"type":"live","g":431.0,"stable":false,"ts":124180}     about five a second
//   {"type":"status","state":"scanning","ts":130000}
//
// `ts` is milliseconds since boot: the node has no clock. Whoever receives
// the line stamps the real time. The scale switches itself off after two idle
// minutes and stops advertising; this goes back to scanning and picks it up the
// moment someone wakes it.
//
// The lines go out on USB serial, or, once the node has been given a network
// and a server (docs/node-protocol.md), to Zakvaska over Wi-Fi: src/out.cpp
// decides which, src/net.cpp does the Wi-Fi in a task of its own, and
// src/ota.cpp takes new firmware. This file is the scale, the USB port and
// the BOOT button; it never waits on the network.
#include <Arduino.h>
#include <NimBLEDevice.h>
#include <esp_random.h>

#include "bus.h"
#include "config.h"
#include "leds.h"
#include "hostline.h"
#include "net.h"
#include "nfc.h"
#include "nodecmd.h"
#include "ota.h"
#include "out.h"
#include "pins.h"
#include "st25dv.h"
#include "vsv3.h"

#ifndef BUILD_EPOCH
#define BUILD_EPOCH 1796083200UL
#endif

using vsv3::Bytes;

namespace {

enum class State { Scanning, Found, Handshake, Ready };
State state = State::Scanning;

// Filled by the scan callback (BLE host task), read by loop().
portMUX_TYPE found_mux = portMUX_INITIALIZER_UNLOCKED;
volatile bool found_flag = false;
NimBLEAddress found_addr;
uint8_t found_mac[6];  // reversed, as the handshake wants it

struct Chunk {
    uint16_t len;
    uint8_t data[244];
};
QueueHandle_t rx_queue;          // notifications, handed from the BLE task to loop()
volatile bool disconnected_flag = false;

NimBLEClient* client = nullptr;
NimBLERemoteCharacteristic* write_char = nullptr;
vsv3::Session session;
vsv3::Assembler assembler;
vsv3::WeightFilter filter;

uint32_t state_since = 0, last_frame_ms = 0, last_heartbeat = 0, last_unit_nag = 0, last_live_ms = 0;
bool last_live_stable = false;
uint16_t last_unit = vsv3::UNIT_GRAMS;
// A command line may be 8 kB (a piece of new firmware). One over, to tell a
// line that fits from one that was cut.
char serial_line[nodecmd::MAX_LINE + 2];
size_t serial_len = 0;
bool serial_cut = false;
uint32_t boot_down_since = 0;
bool boot_fired = false;

// ------------------------------------------------------------------ output
void set_led(bool on) {
#if PIN_LED >= 0
    digitalWrite(PIN_LED, on != (PIN_LED_ACTIVE_LOW != 0));
#else
    (void)on;
#endif
}

// An event line: on USB, or queued for the server, never both (src/out.h).
// Nothing here waits on the network.
void emit(const char* json) { out::event(json); }

void emit_status(const char* what) {
    out::status(what);
    last_heartbeat = millis();
}

void emit_weight(int32_t decigrams) {
    char line[96];
    snprintf(line, sizeof line, "{\"type\":\"weight\",\"g\":%s%ld.%ld,\"stable\":true,\"ts\":%lu}",
             decigrams < 0 ? "-" : "", (long)(abs(decigrams) / 10), (long)(abs(decigrams) % 10),
             (unsigned long)millis());
    emit(line);
}

// The weight as it moves, for someone pouring: every reading would be eleven
// lines a second, so this sends about every other one, and at once when the
// scale's stable flag turns.
void emit_live(const vsv3::Measurement& m) {
    const uint32_t now = millis();
    if (now - last_live_ms < LIVE_EVERY_MS && m.stable == last_live_stable) return;
    last_live_ms = now;
    last_live_stable = m.stable;
    const int32_t dg = m.decigrams();
    char line[96];
    snprintf(line, sizeof line, "{\"type\":\"live\",\"g\":%s%ld.%ld,\"stable\":%s,\"ts\":%lu}",
             dg < 0 ? "-" : "", (long)(abs(dg) / 10), (long)(abs(dg) % 10), m.stable ? "true" : "false",
             (unsigned long)now);
    emit(line);
}

void emit_tare() {
    char line[64];
    snprintf(line, sizeof line, "{\"type\":\"tare\",\"ts\":%lu}", (unsigned long)millis());
    emit(line);
}

// ------------------------------------------------------------------ BLE callbacks
// These run in the BLE host task. They only hand things to loop().
bool is_the_scale(const NimBLEAdvertisedDevice* dev, uint8_t mac_reversed[6]) {
    bool by_data = false;
    if (dev->haveManufacturerData()) {
        const std::string m = dev->getManufacturerData();  // company id (2, little-endian) + data
        // data: 1 header byte, the MAC reversed, 2 bytes of model id
        if (m.size() == 11 && (uint8_t)m[0] == (SCALE_COMPANY_ID & 0xFF) && (uint8_t)m[1] == (SCALE_COMPANY_ID >> 8) &&
            (uint8_t)m[9] == (SCALE_MODEL_ID >> 8) && (uint8_t)m[10] == (SCALE_MODEL_ID & 0xFF)) {
            memcpy(mac_reversed, m.data() + 3, 6);
            by_data = true;
        }
    }
    if (by_data) return true;
    if (dev->haveName() && dev->getName() == SCALE_NAME) {
        memcpy(mac_reversed, dev->getAddress().getVal(), 6);  // NimBLE keeps addresses last byte first
        return true;
    }
    return false;
}

class ScanCallbacks : public NimBLEScanCallbacks {
    void onResult(const NimBLEAdvertisedDevice* dev) override {
        uint8_t mac[6];
        if (found_flag || !dev->isConnectable() || !is_the_scale(dev, mac)) return;
        portENTER_CRITICAL(&found_mux);
        found_addr = dev->getAddress();
        memcpy(found_mac, mac, 6);
        found_flag = true;
        portEXIT_CRITICAL(&found_mux);
        NimBLEDevice::getScan()->stop();
    }
} scan_callbacks;

class ClientCallbacks : public NimBLEClientCallbacks {
    void onDisconnect(NimBLEClient*, int) override { disconnected_flag = true; }
} client_callbacks;

void on_notify(NimBLERemoteCharacteristic*, uint8_t* data, size_t len, bool) {
    Chunk c;
    c.len = len > sizeof c.data ? sizeof c.data : len;
    memcpy(c.data, data, c.len);
    xQueueSend(rx_queue, &c, 0);
}

// ------------------------------------------------------------------ link
bool write_frame(const Bytes& frame) {
    if (!write_char || frame.empty()) return false;
    const size_t chunk = max<int>(20, client->getMTU() - 3);
    for (size_t at = 0; at < frame.size(); at += chunk)
        if (!write_char->writeValue(frame.data() + at, min(chunk, frame.size() - at), false)) return false;
    return true;
}

void start_scan() {
    found_flag = false;
    state = State::Scanning;
    state_since = millis();
    set_led(false);
    NimBLEDevice::getScan()->start(0, false, true);  // until stopped; forget earlier results
    emit_status("scanning");
}

void drop_link(const char* why) {
    emit_status(why);
    if (client && client->isConnected()) client->disconnect();
    write_char = nullptr;
    xQueueReset(rx_queue);
    assembler.clear();
    delay(200);
    start_scan();
}

void connect_to_scale() {
    NimBLEAddress addr;
    uint8_t mac[6];
    portENTER_CRITICAL(&found_mux);
    addr = found_addr;
    memcpy(mac, found_mac, 6);
    portEXIT_CRITICAL(&found_mux);

    emit_status("connecting");
    disconnected_flag = false;
    xQueueReset(rx_queue);
    assembler.clear();
    filter.reset();
    if (!client) {
        client = NimBLEDevice::createClient();
        client->setClientCallbacks(&client_callbacks, false);
        client->setConnectTimeout(5000);
    }
    if (!client->connect(addr)) return drop_link("connect_failed");

    NimBLERemoteService* service = client->getService("fff0");
    NimBLERemoteCharacteristic* notify_char = service ? service->getCharacteristic("fff1") : nullptr;
    write_char = service ? service->getCharacteristic("fff2") : nullptr;
    if (!notify_char || !write_char || !notify_char->subscribe(true, on_notify)) return drop_link("not_the_scale");

    uint8_t iv[16];
    esp_fill_random(iv, sizeof iv);
    const Bytes hello = session.start(mac, vsv3::random_dh(esp_random), iv, BUILD_EPOCH + millis() / 1000,
                                      SCALE_TIMEZONE_BYTE);
    if (!write_frame(hello)) return drop_link("write_failed");
    state = State::Handshake;
    state_since = last_frame_ms = millis();
}

// Whether a command is one the host may have sent on to the scale.
bool may_send(uint16_t op) { return hostline::may_send(op); }

void emit_ack(uint16_t op, bool ok, const char* why = "") {
    out::eventf("{\"type\":\"ack\",\"op\":\"%04x\",\"ok\":%s%s%s%s,\"ts\":%lu}", op, ok ? "true" : "false",
                *why ? ",\"why\":\"" : "", why, *why ? "\"" : "", (unsigned long)millis());
}

// A food confirmed on the scale itself, with its SET key: say which.
void emit_food(const Bytes& payload) {
    if (payload.empty() || payload.size() < 1u + payload[0]) return;
    String name;
    for (size_t i = 1; i <= payload[0]; i++) {
        const char c = payload[i];
        if (c == '"' || c == '\\') name += '\\';
        if ((uint8_t)c >= 0x20) name += c;  // UTF-8 goes through as it is
    }
    out::eventf("{\"type\":\"food\",\"name\":\"%s\",\"ts\":%lu}", name.c_str(), (unsigned long)millis());
}

void on_payload(const vsv3::Frame& frame, const Bytes& payload) {
    if (frame.command == vsv3::CMD_TARE_REPORT) {
        emit_tare();
        return;
    }
    if (frame.is_reply() && may_send(frame.command)) {
        emit_ack(frame.command, true);
        return;
    }
    if (frame.command == vsv3::CMD_FOOD_REPORT && !frame.is_reply()) {
        emit_food(payload);
        return;
    }
    if (frame.command != vsv3::CMD_MEASUREMENT || frame.is_reply()) return;
    vsv3::Measurement m;
    if (!vsv3::decode_measurement(payload, m)) return;
    if (!m.grams()) {
        // Ounces only resolve 0.1 oz; converting back would invent precision.
        if (m.unit != last_unit || millis() - last_unit_nag > 2000) {
            last_unit_nag = millis();
#if SCALE_SET_GRAMS
            write_frame(session.command(vsv3::CMD_SET_UNIT, {vsv3::UNIT_GRAMS & 0xFF, vsv3::UNIT_GRAMS >> 8}));
#endif
            if (m.unit != last_unit) emit_status("not_grams");
        }
        last_unit = m.unit;
        filter.reset();
        return;
    }
    if (last_unit != vsv3::UNIT_GRAMS) emit_status("grams");
    last_unit = m.unit;
    emit_live(m);
    nfc::weight(m.decigrams(), m.stable, millis());
    int32_t decigrams;
    if (filter.feed(m, millis(), decigrams)) emit_weight(decigrams);
}

void pump_notifications() {
    Chunk c;
    while (xQueueReceive(rx_queue, &c, 0) == pdTRUE) {
        assembler.push(c.data, c.len);
        Bytes raw, out;
        while (assembler.pop(raw)) {
            vsv3::Frame frame;
            if (!vsv3::parse_frame(raw, frame)) continue;
            last_frame_ms = millis();
            switch (session.handle(frame, out)) {
                case vsv3::Session::Result::SendBind:
                    write_frame(out);
                    break;
                case vsv3::Session::Result::Ready:
                    state = State::Ready;
                    state_since = millis();
                    last_unit = vsv3::UNIT_GRAMS;
                    set_led(true);
                    emit_status("ready");
                    break;
                case vsv3::Session::Result::Failed:
                    return drop_link("handshake_refused");
                case vsv3::Session::Result::Payload:
                    on_payload(frame, out);
                    break;
                case vsv3::Session::Result::Ignored:
                    break;
            }
        }
    }
}

// "send 4444 0857617465720000 0b" : pass one command on to the scale. What
// may be passed, and what counts as a sound line, is hostline's to say
// (lib/hostline, tested on the host): two opcodes, and a checksum that must
// add up, so half a food menu never reaches the scale.
void send_line(const std::string& line) {
    const hostline::Parsed parsed = hostline::parse_send(line, SERIAL_LINE_MAX);
    if (parsed.verdict == hostline::Verdict::NotOurs) return;  // not ours to pass on: say nothing
    if (parsed.verdict == hostline::Verdict::Bad) return emit_ack(parsed.opcode, false, "bad_line");
    if (state != State::Ready) return emit_ack(parsed.opcode, false, "not_connected");
    if (!write_frame(session.command(parsed.opcode, parsed.payload))) emit_ack(parsed.opcode, false, "write_failed");
}

// A plain host line, from USB or from the server's answer to a post: the one
// way in for both, so both meet the same guard. "tare" zeroes the scale;
// "send ..." is above. Anything else is ignored. A JSON command is not a
// The tap link the app last sent, kept until the node restarts.
std::string given_tap_link;

// host line: the server cannot provision, forget or flash through this.
void host_line(const std::string& line) {
    if (line == "tare") {
        if (state == State::Ready) write_frame(session.command(vsv3::CMD_TARE));
    } else if (line.compare(0, 5, "send ") == 0) {
        send_line(line);
    } else if (line.compare(0, 4, "led ") == 0) {
        leds::line(line);  // the stick only; a bad one is ignored and the stick keeps what it had
    } else if (line.compare(0, 8, "taplink ") == 0) {
        bool ours = false;
        const std::string url = hostline::parse_taplink(line, SERIAL_LINE_MAX, ours);
        if (url.empty())
            out::eventf("{\"type\":\"taptag\",\"state\":\"failed\",\"why\":\"bad_line\",\"ts\":%lu}",
                        (unsigned long)millis());
        else
            given_tap_link = url;
    } else {
        bool ours = false;
        const hostline::Sticker job = hostline::parse_sticker(line, SERIAL_LINE_MAX, ours);
        if (!ours) return;
        if (!job.ok) {
            out::eventf("{\"type\":\"sticker\",\"ok\":false,\"why\":\"bad_line\",\"ts\":%lu}", (unsigned long)millis());
            return;
        }
        nfc::sticker(job);
    }
}

// The tap tag holds the link to the server's /tap: the one the app gave
// (a `taplink` line, which is how it gets there over USB), else where the
// node last reached the server. Checked once a second; written only when it
// changes.
void keep_tap_link(uint32_t now) {
    static uint32_t last = 0;
    if (now - last < 1000) return;
    last = now;
    if (!given_tap_link.empty()) return st25dv::set_link(given_tap_link);
    const std::string base = net::server_base();
    if (!base.empty()) st25dv::set_link(base + "/tap");
}

// {"cmd":...} on USB: exactly one reply line each. Those that need the radio
// are handed to the Wi-Fi task, which replies when it is done.
void command(const nodecmd::Command& cmd) {
    using nodecmd::Kind;
    switch (cmd.kind) {
        case Kind::NotACommand:
            return;
        case Kind::Unknown:
            return out::reply(nodecmd::reply_error(cmd.name, "unknown"));
        case Kind::Hello: {
            nodecmd::Hello hello;
            hello.fw = FW_VERSION;
            hello.chip = BOARD_NAME;
            hello.slot = ota::slot();
            hello.pending = ota::pending();
            hello.flash_mb = ota::flash_mb();
            net::fill(hello);
            out::reply(nodecmd::hello_reply(hello));
            ota::hello_answered(net::networks_stored());
            return;
        }
        case Kind::Scan:
            if (!net::scan()) out::reply(nodecmd::reply_error("scan", "busy"));
            return;
        case Kind::Provision:
            // The command is never echoed, whole or in part: it holds a password.
            if (cmd.bad) out::reply(nodecmd::reply_error("provision", "bad_request"));
            else if (!net::provision(cmd)) out::reply(nodecmd::reply_error("provision", "busy"));
            return;
        case Kind::Forget:
            if (!net::forget(false)) out::reply(nodecmd::reply_error("forget", "busy"));
            return;
        case Kind::OtaBegin: {
            const std::string reply = ota::usb_begin(cmd, millis());
            if (!reply.empty()) out::reply(reply);  // empty: said when the slot has been erased
            return;
        }
        case Kind::OtaChunk:
            return out::reply(ota::usb_chunk(cmd, millis()));
        case Kind::OtaEnd: {
            bool restart = false;
            out::reply(ota::usb_end(restart));
            if (restart) {
                delay(400);  // the reply leaves first
                ESP.restart();
            }
            return;
        }
    }
}

// During an update the pieces arrive back to back, several to a buffer. One
// is taken per pass: writing it to flash holds this task for a moment, and
// the scale, the reader and the button are served before the next.
void read_serial() {
    int waiting = Serial.available();  // asked once: each ask is a lock, and a piece is 5 kB
    while (waiting-- > 0) {
        const char ch = Serial.read();
        if (ch != '\n' && ch != '\r') {
            if (serial_len <= nodecmd::MAX_LINE) serial_line[serial_len++] = ch;
            else serial_cut = true;
            continue;
        }
        const bool cut = serial_cut || serial_len > nodecmd::MAX_LINE;
        const size_t len = serial_len;
        serial_len = 0;
        serial_cut = false;
        if (len == 0) continue;
        if (serial_line[0] == '{') {
            if (cut) continue;  // a cut command is no command
            command(nodecmd::parse(serial_line, len));
            if (ota::receiving()) return;
        } else {
            // A send line that was cut is longer than hostline believes, and
            // is refused there, out loud.
            host_line(std::string(serial_line, len));
        }
    }
}

// BOOT held for five seconds: forget the networks, the server and the token.
void watch_boot_button(uint32_t now) {
    if (digitalRead(PIN_BOOT) != LOW) {
        boot_down_since = 0;
        boot_fired = false;
        return;
    }
    if (!boot_down_since) boot_down_since = now | 1;
    else if (!boot_fired && now - boot_down_since >= BOOT_HOLD_MS) {
        boot_fired = true;
        net::forget(true);
    }
}

}  // namespace

void setup() {
    // A piece of new firmware is a line of 5.5 kB and a host sends several
    // back to back. How many is worked out from what was really given here.
    ota::set_rx_buffer(Serial.setRxBufferSize(USB_RX_BUFFER));
    Serial.setTxBufferSize(4096);   // a scan's reply is the longest thing said: about 1.5 kB
    Serial.begin(115200);
#if ARDUINO_USB_CDC_ON_BOOT
    Serial.setTxTimeoutMs(0);  // never stall the BLE work because nobody is listening on USB
#endif
#if PIN_LED >= 0
    pinMode(PIN_LED, OUTPUT);
#endif
    pinMode(PIN_BOOT, INPUT_PULLUP);
    set_led(false);
    out::begin();
    ota::begin();
    delay(300);
    const bool crypto_ok = vsv3::self_test();
    out::usb_only(crypto_ok ? "{\"type\":\"hello\",\"node\":\"counter-node\",\"fw\":\"" FW_VERSION "\",\"board\":\"" BOARD_NAME
                              "\",\"selftest\":\"ok\"}"
                            : "{\"type\":\"hello\",\"node\":\"counter-node\",\"fw\":\"" FW_VERSION "\",\"board\":\"" BOARD_NAME
                              "\",\"selftest\":\"failed\"}");
    while (!crypto_ok) {  // never talk to the scale with crypto that gets known answers wrong
        delay(HEARTBEAT_MS);
        out::usb_only("{\"type\":\"status\",\"state\":\"selftest_failed\"}");
    }

    net::begin();  // its own task from here on: joining, posting and updating never hold this one up
    bus::begin();  // I2C, and whether the tap tag answers on it
    st25dv::begin();
    nfc::begin();  // the reader, on its own transport (I2C or UART)
    leds::begin();

    rx_queue = xQueueCreate(24, sizeof(Chunk));
    NimBLEDevice::init("");
    NimBLEScan* scan = NimBLEDevice::getScan();
    scan->setScanCallbacks(&scan_callbacks, false);
    scan->setActiveScan(true);  // the name is in the scan response
    scan->setInterval(BLE_SCAN_INTERVAL_MS);  // shared with Wi-Fi: see config.h
    scan->setWindow(BLE_SCAN_WINDOW_MS);
    scan->setMaxResults(0);     // report, don't collect
    start_scan();
}

void loop() {
    read_serial();
    std::string from_server;
    while (net::next_host_line(from_server)) host_line(from_server);
    const uint32_t now = millis();
    nfc::loop(now);
    bus::loop(now);
    keep_tap_link(now);
    st25dv::loop(now);
    leds::loop(now);
    watch_boot_button(now);
    ota::tick(now);

    switch (state) {
        case State::Scanning:
            if (found_flag) {
                state = State::Found;
            } else if (!NimBLEDevice::getScan()->isScanning()) {
                NimBLEDevice::getScan()->start(0, false, true);
            }
            break;
        case State::Found:
            connect_to_scale();
            break;
        case State::Handshake:
            pump_notifications();
            if (state == State::Handshake) {
                if (disconnected_flag) drop_link("disconnected");
                else if (now - state_since > HANDSHAKE_TIMEOUT_MS) drop_link("handshake_timeout");
            }
            break;
        case State::Ready:
            pump_notifications();
            if (state == State::Ready) {
                if (disconnected_flag) drop_link("disconnected");
                else if (millis() - last_frame_ms > SILENCE_TIMEOUT_MS) drop_link("scale_off");
            }
            break;
    }

    if (millis() - last_heartbeat > HEARTBEAT_MS)
        emit_status(state == State::Ready ? "ready" : state == State::Scanning ? "scanning" : "connecting");
    delay(ota::receiving() ? 1 : 5);  // an update has a piece waiting; still a pause, so every task runs
}
