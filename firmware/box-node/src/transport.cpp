#include "transport.h"

#include <Arduino.h>

#include "config.h"
#include "encode.h"

#if USE_WIFI
#include <HTTPClient.h>
#include <WiFi.h>

#include "secrets.h"
#endif

namespace transport {

namespace {

// A whole line or, if the host stops taking it, as much as went and a
// newline to end the damage: the next line then starts clean and the broken
// one fails to parse at the other end. The port's own timeout is zero
// (main.cpp), so with nobody listening this returns at once.
bool write_line(const std::string& line, uint32_t wait_ms) {
    const uint8_t* at = reinterpret_cast<const uint8_t*>(line.data());
    size_t left = line.size();
    const uint32_t started = millis();
    while (left) {
        const size_t wrote = Serial.write(at, left);
        at += wrote;
        left -= wrote;
        if (!left) break;
        if (millis() - started >= wait_ms) {
            Serial.write('\n');
            return false;
        }
        delay(1);
    }
    return Serial.write('\n') == 1;
}

#if USE_WIFI
bool wifi_up = false;
uint32_t last_nudge_ms = 0;
// What was last said about each kind of POST: -1 nothing yet, 0 failed, 1 went.
int reading_said = -1, image_said = -1;

// Said when it changes, not every thirty seconds.
void say_post(int& said, const char* what, int code) {
    const int ok = code >= 200 && code < 300;
    if (ok == said) return;
    said = ok;
    say(boxline::status_line(ok ? "posted" : "post_failed", what, code, millis()));
}

int post(const char* path, const char* content_type, const uint8_t* body, size_t len, uint16_t timeout_ms) {
    HTTPClient http;
    http.setConnectTimeout(HTTP_CONNECT_TIMEOUT_MS);
    http.setTimeout(timeout_ms);
    http.setReuse(false);
    if (!http.begin(String(ZAKVASKA_URL) + path)) return -1;
    http.addHeader("Content-Type", content_type);
    http.addHeader("X-Device", NODE_NAME);
    const int code = http.POST(const_cast<uint8_t*>(body), len);
    http.end();
    return code;
}

#else

// The photograph on its way down the serial line, a chunk per pass.
camera::Frame outgoing;
uint32_t image_id = 0;
size_t next_chunk = 0;
uint32_t running_crc = 0;

void pump_image() {
    if (!outgoing.handle) return;
    const size_t chunks = encode::chunk_count(outgoing.len, IMAGE_CHUNK_BYTES);
    if (next_chunk < chunks) {
        const uint8_t* at = outgoing.data + next_chunk * IMAGE_CHUNK_BYTES;
        const size_t len = encode::chunk_len(outgoing.len, IMAGE_CHUNK_BYTES, next_chunk);
        if (!write_line(boxline::chunk_line(image_id, next_chunk, at, len), SERIAL_CHUNK_WAIT_MS)) {
            // The host stopped reading. Give this photograph up: there is no
            // image_end, so the other end knows it never had the whole thing.
            camera::release(outgoing);
            say(boxline::status_line("image_dropped", millis()));
            return;
        }
        running_crc = encode::crc32(at, len, running_crc);
        next_chunk++;
        return;
    }
    write_line(boxline::image_end_line(image_id, running_crc), SERIAL_CHUNK_WAIT_MS);
    camera::release(outgoing);
}
#endif

}  // namespace

void say(const std::string& line) { write_line(line, 50); }

void begin() {
#if USE_WIFI
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);  // carries on without it
#endif
}

void loop(uint32_t now) {
#if USE_WIFI
    const bool up = WiFi.status() == WL_CONNECTED;
    if (up != wifi_up) {
        wifi_up = up;
        last_nudge_ms = now;
        say(boxline::status_line(up ? "wifi_up" : "wifi_down", now));
    }
    // The stack reconnects by itself after a drop, but not if the network
    // was never there when the board started. Ask again now and then.
    if (!up && now - last_nudge_ms >= WIFI_RETRY_MS) {
        last_nudge_ms = now;
        WiFi.disconnect();
        WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
#else
    (void)now;
    pump_image();
#endif
}

void send_reading(const boxline::Reading& reading) {
    say(boxline::reading_line(NODE_NAME, reading));
#if USE_WIFI
    if (!wifi_up) return;
    const std::string body = boxline::reading_body(NODE_NAME, reading);
    const int code = post("/api/sensors/box", "application/json", reinterpret_cast<const uint8_t*>(body.data()),
                          body.size(), HTTP_READING_TIMEOUT_MS);
    say_post(reading_said, "reading", code);
#endif
}

bool wants_image() {
#if USE_WIFI
    return wifi_up;
#else
    return outgoing.handle == nullptr;
#endif
}

void send_image(camera::Frame& frame, uint32_t now) {
#if USE_WIFI
    (void)now;
    const int code = wifi_up ? post("/api/sensors/box/image", "image/jpeg", frame.data, frame.len, HTTP_IMAGE_TIMEOUT_MS) : -1;
    camera::release(frame);
    say_post(image_said, "image", code);
#else
    (void)now;
    if (outgoing.handle) camera::release(outgoing);  // never two at once; wants_image() said no
    outgoing = frame;
    frame = camera::Frame();
    image_id++;
    next_chunk = 0;
    running_crc = 0;
    say(boxline::image_line(image_id, outgoing.len, IMAGE_CHUNK_BYTES));
#endif
}

}  // namespace transport
