// Counter node: the Cosori scale's weight, and which jar's tag is on the
// reader (src/nfc.cpp), as JSON lines.
//
// Scans for the scale, does the VSV3 handshake (lib/vsv3, docs/cosori-protocol.md),
// and prints one line per settled weight and per tare on USB serial:
//
//   {"type":"weight","g":518.0,"stable":true,"ts":123456}
//   {"type":"tare","ts":123999}
//   {"type":"live","g":431.0,"stable":false,"ts":124180}     about five a second
//   {"type":"status","state":"scanning","ts":130000}
//
// `ts` is milliseconds since boot: there is no clock without Wi-Fi. The bridge
// on the Mac stamps the real time. The scale switches itself off after two idle
// minutes and stops advertising; this goes back to scanning and picks it up the
// moment someone wakes it.
#include <Arduino.h>
#include <NimBLEDevice.h>
#include <esp_random.h>

#include "config.h"
#include "nfc.h"
#include "pins.h"
#include "vsv3.h"

#if USE_WIFI
#include <HTTPClient.h>
#include <WiFi.h>

#include "secrets.h"
#endif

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
String serial_line;

// ------------------------------------------------------------------ output
void set_led(bool on) {
#if PIN_LED >= 0
    digitalWrite(PIN_LED, on != (PIN_LED_ACTIVE_LOW != 0));
#else
    (void)on;
#endif
}

void emit(const char* json) {
    Serial.println(json);
#if USE_WIFI
    if (WiFi.status() == WL_CONNECTED) {
        HTTPClient http;
        http.setConnectTimeout(1500);
        http.setTimeout(1500);
        if (http.begin(ZAKVASKA_URL "/api/sensors/scale")) {
            http.addHeader("Content-Type", "application/json");
            http.POST(String(json));
            http.end();
        }
    }
#endif
}

void emit_status(const char* what) {
    char line[96];
    snprintf(line, sizeof line, "{\"type\":\"status\",\"state\":\"%s\",\"ts\":%lu}", what, (unsigned long)millis());
    Serial.println(line);  // status is for whoever is watching the port, not for Zakvaska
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
// scale's stable flag turns. USB serial only: it is not posted over Wi-Fi.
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
    Serial.println(line);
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

// What the host may have sent on to the scale, and nothing else: this is a
// serial port that anything on the Mac can write to.
bool may_send(uint16_t op) { return op == vsv3::CMD_SET_FOOD || op == vsv3::CMD_SET_ALL_FOODS; }

void emit_ack(uint16_t op, bool ok, const char* why = "") {
    Serial.printf("{\"type\":\"ack\",\"op\":\"%04x\",\"ok\":%s%s%s%s,\"ts\":%lu}\n", op, ok ? "true" : "false",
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
    Serial.printf("{\"type\":\"food\",\"name\":\"%s\",\"ts\":%lu}\n", name.c_str(), (unsigned long)millis());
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

int hex_digit(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

// "send 4444 0857617465720000... 5f" : pass one command on to the scale, if
// it is one of the two this will pass (see may_send). The payload is hex,
// and the last two digits are the sum of its bytes. A line that arrived
// damaged (a long one can overrun the USB buffer) does not add up, and is
// refused: half a food menu must never reach the scale.
void send_line(const String& line) {
    const uint16_t op = (uint16_t)strtoul(line.substring(5, 9).c_str(), nullptr, 16);
    if (line.length() < 9 || !may_send(op)) return;  // not ours to pass on: say nothing
    const int last_space = line.lastIndexOf(' ');
    const String hex = last_space > 9 ? line.substring(10, last_space) : String();
    const String sum = last_space >= 9 ? line.substring(last_space + 1) : String();
    bool sound = line.length() < SERIAL_LINE_MAX && hex.length() % 2 == 0 && sum.length() == 2 &&
                 hex_digit(sum[0]) >= 0 && hex_digit(sum[1]) >= 0;
    Bytes payload;
    uint8_t total = 0;
    for (unsigned i = 0; sound && i < hex.length(); i += 2) {
        const int hi = hex_digit(hex[i]), lo = hex_digit(hex[i + 1]);
        if (hi < 0 || lo < 0) sound = false;
        payload.push_back((uint8_t)(hi << 4 | lo));
        total += payload.back();
    }
    if (!sound || total != (uint8_t)(hex_digit(sum[0]) << 4 | hex_digit(sum[1]))) return emit_ack(op, false, "bad_line");
    if (state != State::Ready) return emit_ack(op, false, "not_connected");
    if (!write_frame(session.command(op, payload))) emit_ack(op, false, "write_failed");
}

// "tare" on the serial port zeroes the scale; "send ..." is above. Anything
// else is ignored.
void read_serial() {
    while (Serial.available()) {
        const char ch = Serial.read();
        if (ch != '\n' && ch != '\r') {
            if (serial_line.length() < SERIAL_LINE_MAX) serial_line += ch;
            continue;
        }
        if (serial_line == "tare" && state == State::Ready) write_frame(session.command(vsv3::CMD_TARE));
        else if (serial_line.startsWith("send ")) send_line(serial_line);
        serial_line = "";
    }
}

}  // namespace

void setup() {
    Serial.setRxBufferSize(4096);  // a page of the scale's food menu is a 1 kB line
    Serial.begin(115200);
#if ARDUINO_USB_CDC_ON_BOOT
    Serial.setTxTimeoutMs(0);  // never stall the BLE work because nobody is listening on USB
#endif
#if PIN_LED >= 0
    pinMode(PIN_LED, OUTPUT);
#endif
    set_led(false);
    delay(300);
    const bool crypto_ok = vsv3::self_test();
    Serial.printf("{\"type\":\"hello\",\"node\":\"counter-node\",\"fw\":\"" FW_VERSION "\",\"board\":\"" BOARD_NAME
                  "\",\"selftest\":\"%s\"}\n", crypto_ok ? "ok" : "failed");
    while (!crypto_ok) {  // never talk to the scale with crypto that gets known answers wrong
        delay(HEARTBEAT_MS);
        Serial.println("{\"type\":\"status\",\"state\":\"selftest_failed\"}");
    }

#if USE_WIFI
    WiFi.mode(WIFI_STA);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);  // carries on without it; reconnects by itself
#endif

    nfc::begin();

    rx_queue = xQueueCreate(24, sizeof(Chunk));
    NimBLEDevice::init("");
    NimBLEScan* scan = NimBLEDevice::getScan();
    scan->setScanCallbacks(&scan_callbacks, false);
    scan->setActiveScan(true);  // the name is in the scan response
    scan->setInterval(100);
    scan->setWindow(60);
    scan->setMaxResults(0);     // report, don't collect
    start_scan();
}

void loop() {
    read_serial();
    const uint32_t now = millis();
    nfc::loop(now);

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
    delay(5);
}
