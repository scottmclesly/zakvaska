// The box's camera: the Grove Vision AI V2 the XIAO sits on, running
// Seeed's SSCMA firmware, asked over I2C (0x62) for one frame at a time.
// The protocol is lib/boxnode/src/sscma.*; this is only the I2C.
//
// It shares the bus with the air sensor. Everything here runs from loop(),
// never at the same time as a sensor read.
#include "camera.h"

#include <Arduino.h>
#include <Wire.h>

#include <string>
#include <vector>

#include "config.h"
#include "encode.h"
#include "sscma.h"

#if USE_CAMERA && CAMERA_VISION_AI

namespace camera {

namespace {

bool up = false;

bool transfer(const std::vector<uint8_t>& frame) {
    Wire.beginTransmission(sscma::ADDRESS);
    Wire.write(frame.data(), frame.size());
    return Wire.endTransmission() == 0;
}

bool send_line(const char* line) {
    const size_t len = strlen(line);
    for (size_t at = 0; at < len; at += sscma::MAX_PAYLOAD) {
        const size_t n = std::min(len - at, sscma::MAX_PAYLOAD);
        delay(2);
        if (!transfer(sscma::frame(sscma::CMD_WRITE, n, reinterpret_cast<const uint8_t*>(line + at)))) return false;
    }
    return true;
}

// How many bytes it has for us; -1 if it did not answer.
int available() {
    delay(2);
    if (!transfer(sscma::frame(sscma::CMD_AVAILABLE, 0))) return -1;
    delay(2);
    if (Wire.requestFrom(sscma::ADDRESS, static_cast<uint8_t>(2)) != 2) return -1;
    const int hi = Wire.read();
    return hi << 8 | Wire.read();
}

// Up to `n` (at most MAX_PAYLOAD) bytes onto the end of `into`.
bool read_into(std::string& into, size_t n) {
    delay(2);
    if (!transfer(sscma::frame(sscma::CMD_READ, n))) return false;
    delay(2);
    if (Wire.requestFrom(sscma::ADDRESS, static_cast<uint8_t>(n)) != n) return false;
    while (Wire.available()) into += static_cast<char>(Wire.read());
    return true;
}

// Reads what it has until `done` says so or `ms` runs out.
template <typename Done>
bool pump(std::string& buffer, uint32_t ms, Done done) {
    const uint32_t start = millis();
    while (millis() - start < ms) {
        const int n = available();
        if (n < 0) return false;
        if (n == 0) {
            delay(10);
            continue;
        }
        for (int left = n; left > 0;) {
            const size_t step = std::min(static_cast<size_t>(left), sscma::MAX_PAYLOAD);
            if (!read_into(buffer, step)) return false;
            left -= step;
        }
        if (buffer.size() > VISION_MAX_REPLY) buffer.clear();  // something is wrong; start over
        for (const std::string& reply : sscma::take_replies(buffer))
            if (done(reply)) return true;
    }
    return false;
}

}  // namespace

bool begin() {
    if (up) return true;
    if (available() < 0) return false;  // no Vision AI board answering
    std::string buffer;
    pump(buffer, 200, [](const std::string&) { return false; });  // whatever it had queued
    // 640x480, the largest the SSCMA firmware gives. Said at every start: it
    // is not kept by the board across a restart.
    if (!send_line(sscma::SENSOR_640)) return false;
    pump(buffer, 1500, [](const std::string& r) { return r.find("\"SENSOR\"") != std::string::npos; });
    up = true;
    return true;
}

bool ready() { return up; }

bool capture(Frame& out) {
    out = Frame();
    if (!up) return false;
    std::string buffer, image;
    buffer.reserve(20000);
    const bool got = send_line(sscma::SAMPLE) && pump(buffer, VISION_CAPTURE_MS, [&image](const std::string& r) {
        image = sscma::sample_image(r);
        return !image.empty();
    });
    auto* jpeg = new std::vector<uint8_t>();
    if (!got || !encode::base64_decode(image, *jpeg) || jpeg->size() < 4 || (*jpeg)[0] != 0xFF || (*jpeg)[1] != 0xD8) {
        delete jpeg;
        up = false;  // started again at the next retry
        return false;
    }
    out.data = jpeg->data();
    out.len = jpeg->size();
    out.handle = jpeg;
    return true;
}

void release(Frame& frame) {
    delete static_cast<std::vector<uint8_t>*>(frame.handle);
    frame = Frame();
}

}  // namespace camera

#endif
