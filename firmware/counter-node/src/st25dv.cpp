#include "st25dv.h"

#include <Arduino.h>
#include <Wire.h>

#include "bus.h"
#include "config.h"
#include "ndef.h"
#include "out.h"
#include "pins.h"

#if HAS_TAP_TAG

namespace st25dv {
namespace {

constexpr uint8_t USER = 0x53;  // user memory, as the I2C side sees it
constexpr uint32_t BLOCK_WAIT_MS = 20;  // the most one block's programming may take before it is a failure
constexpr uint32_t RETRY_MS = 30000;

enum class Stage { Idle, Write, Verify };
Stage stage = Stage::Idle;
std::string wanted, held;  // the link asked for; the link known to be on the tag
ndef::Bytes area;
size_t next_block = 0;
uint32_t block_sent = 0, retry_at = 0;
bool absent_said = false, busy = false;

void say(const char* state, const char* why = "") {
    out::eventf("{\"type\":\"taptag\",\"state\":\"%s\"%s%s%s,\"url\":\"%s\",\"ts\":%lu}", state,
                *why ? ",\"why\":\"" : "", why, *why ? "\"" : "", wanted.c_str(), (unsigned long)millis());
}

bool read(uint16_t address, uint8_t* out, size_t n) {
    while (n) {
        const size_t chunk = n > 32 ? 32 : n;
        Wire.beginTransmission(USER);
        Wire.write(static_cast<uint8_t>(address >> 8));
        Wire.write(static_cast<uint8_t>(address & 0xFF));
        if (Wire.endTransmission(false) != 0) return false;
        if (Wire.requestFrom(USER, (uint8_t)chunk) != chunk) return false;
        for (size_t i = 0; i < chunk; i++) out[i] = Wire.read();
        out += chunk;
        address += chunk;
        n -= chunk;
    }
    return true;
}

bool ready() {
    Wire.beginTransmission(USER);
    return Wire.endTransmission() == 0;
}

bool differs(size_t block, const uint8_t* now) { return memcmp(now + 4 * block, area.data() + 4 * block, 4) != 0; }

void fail(const char* why, uint32_t now) {
    say("failed", why);
    stage = Stage::Idle;
    retry_at = now + RETRY_MS;
    busy = false;
}

void start(uint32_t now) {
    area = ndef::st25dv_area(wanted);
    if (area.empty()) return fail("too_long", now);
    if (!ready()) {
        if (!absent_said) {
            out::eventf("{\"type\":\"taptag\",\"state\":\"absent\",\"ts\":%lu}", (unsigned long)millis());
            absent_said = true;
        }
        retry_at = now + RETRY_MS;
        return;
    }
    absent_said = false;
    uint8_t now_on[ndef::TAP_MAX_BYTES + ndef::ST25DV_CC_BYTES + 4];
    if (!read(0, now_on, area.size())) return fail("read", now);
    bool same = true;
    for (size_t b = 0; b < area.size() / 4; b++) same = same && !differs(b, now_on);
    if (same) {
        held = wanted;
        say("same");
        return;
    }
    busy = true;
    stage = Stage::Write;
    next_block = 0;
    block_sent = 0;
}

}  // namespace

void begin() {}

void set_link(const std::string& url) {
    if (url == wanted) return;
    wanted = url;
    retry_at = 0;
    if (!busy) stage = Stage::Idle;
}

void loop(uint32_t now) {
    if (wanted.empty() || (!busy && wanted == held)) return;
    switch (stage) {
        case Stage::Idle:
            if ((int32_t)(now - retry_at) >= 0) start(now);
            return;
        case Stage::Write: {
            if (block_sent && !ready()) {  // the last block is still being programmed
                if (now - block_sent > BLOCK_WAIT_MS) fail("write", now);
                return;
            }
            // Skip blocks already right. The capability container is block 0
            // and 1: written only if it is not already ST's.
            uint8_t here[4];
            while (next_block < area.size() / 4) {
                if (!read(4 * next_block, here, 4)) return fail("read", now);
                if (memcmp(here, area.data() + 4 * next_block, 4) != 0) break;
                next_block++;
            }
            if (next_block >= area.size() / 4) {
                stage = Stage::Verify;
                return;
            }
            const uint16_t address = 4 * next_block;
            Wire.beginTransmission(USER);
            Wire.write(static_cast<uint8_t>(address >> 8));
            Wire.write(static_cast<uint8_t>(address & 0xFF));
            Wire.write(area.data() + address, 4);
            if (Wire.endTransmission() != 0) return fail("write", now);
            block_sent = now | 1;
            next_block++;
            return;
        }
        case Stage::Verify: {
            if (!ready()) return;
            uint8_t back[ndef::TAP_MAX_BYTES + ndef::ST25DV_CC_BYTES + 4];
            if (!read(0, back, area.size()) || memcmp(back, area.data(), area.size()) != 0) return fail("verify", now);
            held = wanted;
            busy = false;
            stage = Stage::Idle;
            say("written");
            return;
        }
    }
}

}  // namespace st25dv

#else

namespace st25dv {
void begin() {}
void set_link(const std::string&) {}
void loop(uint32_t) {}
}  // namespace st25dv

#endif
