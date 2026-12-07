// Readings and photographs, by whichever route src/out.cpp has: printed on
// USB for a bridge, or queued for the next post to Zakvaska over Wi-Fi
// (src/net.cpp). The lines are the same either way.
#include "transport.h"

#include <Arduino.h>

#include "config.h"
#include "encode.h"
#include "out.h"

namespace transport {

namespace {

// The photograph on its way, a chunk per pass of loop(): the sensors are
// never held up behind it.
camera::Frame outgoing;
uint32_t image_id = 0;
size_t next_chunk = 0;
uint32_t running_crc = 0;
uint32_t stuck_since = 0;

void give_up() {
    // Nobody is taking the lines (a USB host that stopped reading, or a
    // queue for Wi-Fi that will not drain). There is no image_end, so the
    // other end knows it never had the whole thing.
    camera::release(outgoing);
    say(boxline::status_line("image_dropped", millis()));
}

void pump_image() {
    if (!outgoing.handle) return;
    const size_t chunks = encode::chunk_count(outgoing.len, IMAGE_CHUNK_BYTES);
    const bool last = next_chunk >= chunks;
    std::string line;
    const uint8_t* at = nullptr;
    size_t len = 0;
    if (!last) {
        at = outgoing.data + next_chunk * IMAGE_CHUNK_BYTES;
        len = encode::chunk_len(outgoing.len, IMAGE_CHUNK_BYTES, next_chunk);
        line = boxline::chunk_line(image_id, next_chunk, at, len);
    } else {
        line = boxline::image_end_line(image_id, running_crc);
    }
    if (!out::offer(line, SERIAL_CHUNK_WAIT_MS)) {
        if (!stuck_since) stuck_since = millis() | 1;
        else if (millis() - stuck_since > IMAGE_STALL_MS) give_up();
        return;
    }
    stuck_since = 0;
    if (last) {
        camera::release(outgoing);
        return;
    }
    running_crc = encode::crc32(at, len, running_crc);
    next_chunk++;
}

}  // namespace

void say(const std::string& line) { out::event(line.c_str()); }

void loop(uint32_t now) {
    (void)now;
    pump_image();
}

void send_reading(const boxline::Reading& reading) { say(boxline::reading_line(NODE_NAME, reading)); }

bool wants_image() { return outgoing.handle == nullptr; }

void send_image(camera::Frame& frame, uint32_t now) {
    (void)now;
    if (outgoing.handle) camera::release(outgoing);  // never two at once; wants_image() said no
    outgoing = frame;
    frame = camera::Frame();
    image_id++;
    next_chunk = 0;
    running_crc = 0;
    stuck_since = 0;
    say(boxline::image_line(image_id, outgoing.len, IMAGE_CHUNK_BYTES));
}

}  // namespace transport
