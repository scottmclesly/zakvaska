#include "nfc.h"

#include <Arduino.h>
#include <Wire.h>

#include "config.h"
#include "out.h"
#include "pins.h"
#include "pn532.h"

#if USE_NFC

namespace nfc {
namespace {

using pn532::Bytes;

// Setting up: Firmware, Sam, Retries. Then round after round: the field
// off and on again (so a tag halted last round answers), the first poll,
// and if that found a tag, halting it and a second poll for another.
enum class Step { Firmware, Sam, Retries, FieldOff, FieldOn, Poll1, Release, Poll2 };
enum class Stage { Idle, WaitAck, WaitReply };

Step step = Step::Firmware;
Stage stage = Stage::Idle;
uint32_t deadline = 0, next_at = 0, last_tag_line = 0;
uint8_t failures = 0;
bool ready = false, said_absent = false;
pn532::PresenceSet presence;
pn532::Tag round_tags[pn532::PresenceSet::SLOTS];  // what this round has found so far
int round_n = 0;

void say_state(const char* state, const char* extra = "") {
    out::eventf("{\"type\":\"nfc\",\"state\":\"%s\"%s,\"ts\":%lu}", state, extra, (unsigned long)millis());
}

void say_tag(const char* type, const pn532::Tag& tag) {
    char uid[21];
    pn532::uid_hex(tag, uid);
    out::eventf("{\"type\":\"%s\",\"uid\":\"%s\",\"ts\":%lu}", type, uid, (unsigned long)millis());
}

bool send(const Bytes& frame) {
    Wire.beginTransmission(pn532::I2C_ADDRESS);
    Wire.write(frame.data(), frame.size());
    return Wire.endTransmission() == 0;
}

// Every read from the PN532 starts with a status byte; bit 0 says a frame
// is waiting. That is what stands in for the IRQ wire, which is not connected.
bool frame_waiting() {
    if (Wire.requestFrom(pn532::I2C_ADDRESS, (uint8_t)1) != 1) return false;
    return Wire.read() & 0x01;
}

size_t read_frame(uint8_t* out, size_t want) {
    const size_t got = Wire.requestFrom(pn532::I2C_ADDRESS, (uint8_t)(want + 1));
    if (got < 2) return 0;
    Wire.read();  // the status byte again
    size_t n = 0;
    while (Wire.available() && n < want) out[n++] = Wire.read();
    return n;
}

void start(Step what) {
    step = what;
    Bytes frame;
    switch (what) {
        case Step::Firmware: frame = pn532::get_firmware_version(); break;
        case Step::Sam: frame = pn532::sam_configuration(); break;
        case Step::Retries: frame = pn532::passive_activation_retries(NFC_ACTIVATION_RETRIES); break;
        case Step::FieldOff: frame = pn532::rf_field(false); break;
        case Step::FieldOn: frame = pn532::rf_field(true); break;
        case Step::Poll1:
        case Step::Poll2: frame = pn532::in_list_passive_target(1); break;
        case Step::Release: frame = pn532::in_release(); break;
    }
    if (send(frame)) {
        stage = Stage::WaitAck;
        deadline = millis() + NFC_ACK_MS;
    } else {
        stage = Stage::Idle;
        failures++;
    }
}

void failed() {
    stage = Stage::Idle;
    failures++;
}

// The reader stopped answering, or never did. Whatever tag was on it is not
// known to be there any more.
void lost(uint32_t now) {
    pn532::Tag here[pn532::PresenceSet::SLOTS];
    for (int i = presence.present(here); i-- > 0;) say_tag("tag_gone", here[i]);
    presence.clear();
    if (ready || !said_absent) say_state("absent");
    ready = false;
    said_absent = true;
    failures = 0;
    step = Step::Firmware;
    next_at = now + NFC_RETRY_MS;
}

// Every tag this round found, as one answer to the presence tracker.
void end_round(uint32_t now) {
    pn532::PresenceSet::Change changes[2 * pn532::PresenceSet::SLOTS];
    const int changed = presence.poll(round_tags, round_n, now, changes);
    for (int i = 0; i < changed; i++)
        say_tag(changes[i].kind == pn532::Presence::Event::Arrived ? "tag" : "tag_gone", changes[i].tag);
    if (changed) last_tag_line = now;
    // Said again now and then, so a bridge that started late (or a
    // Zakvaska that restarted) still learns what is here.
    if (now - last_tag_line >= NFC_REPEAT_MS) {
        pn532::Tag here[pn532::PresenceSet::SLOTS];
        for (int i = presence.present(here); i-- > 0;) say_tag("tag", here[i]);
        last_tag_line = now;
    }
    round_n = 0;
    next_at = now + NFC_POLL_MS;
    step = Step::FieldOff;
}

void on_reply(const Bytes& data, uint32_t now) {
    failures = 0;
    switch (step) {
        case Step::Firmware: {
            if (data.size() < 4 || data[0] != pn532::CMD_GET_FIRMWARE_VERSION + 1) return failed();
            char extra[24];
            snprintf(extra, sizeof extra, ",\"fw\":\"%u.%u\"", data[2], data[3]);
            ready = true;
            said_absent = false;
            say_state("ready", extra);
            start(Step::Sam);
            return;
        }
        case Step::Sam:
            start(Step::Retries);
            return;
        case Step::Retries:
            start(Step::FieldOff);
            return;
        case Step::FieldOff:
            next_at = now + NFC_FIELD_OFF_MS;
            step = Step::FieldOn;
            return;
        case Step::FieldOn:
            next_at = now + NFC_FIELD_ON_MS;
            step = Step::Poll1;
            return;
        case Step::Poll1: {
            round_n = pn532::parse_targets(data, round_tags, 1);
            if (round_n == 0) return end_round(now);
            start(Step::Release);  // halted, so the next poll can hear another
            return;
        }
        case Step::Release:
            start(Step::Poll2);
            return;
        case Step::Poll2: {
            pn532::Tag other;
            if (pn532::parse_targets(data, &other, 1) == 1 && other != round_tags[0]) round_tags[round_n++] = other;
            end_round(now);
            return;
        }
    }
}

// What the reader is, said again. The first word on it goes out as the node
// starts, before there is any Wi-Fi, and so only ever down the USB cable: a
// Zakvaska the node reaches over Wi-Fi would never learn whether the reader
// answered. So it is said again when the lines start going by Wi-Fi, and
// once a minute after that, with whatever tag is on it.
void say_again(uint32_t now) {
    static bool was_wifi = false;
    static uint32_t last_said = 0;
    const bool wifi = out::route_wifi();
    const bool turned = wifi && !was_wifi;
    was_wifi = wifi;
    if (!turned && !(wifi && now - last_said >= NFC_STATE_REPEAT_MS)) return;
    if (!ready && !said_absent) return;  // still finding out: it will say so itself
    last_said = now;
    say_state(ready ? "ready" : "absent");
    pn532::Tag here[pn532::PresenceSet::SLOTS];
    for (int i = presence.present(here); i-- > 0;) say_tag("tag", here[i]);
    if (ready) last_tag_line = now;
}

}  // namespace

void begin() {
    Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 100000);
    Wire.setTimeOut(50);
    next_at = millis() + 500;  // the reader needs a moment after power-up
}

void loop(uint32_t now) {
    uint8_t buf[40];
    say_again(now);
    switch (stage) {
        case Stage::Idle:
            if (failures >= NFC_MAX_FAILURES) return lost(now);
            if ((int32_t)(now - next_at) >= 0) start(step);
            return;
        case Stage::WaitAck:
            if (frame_waiting()) {
                if (read_frame(buf, 6) == 6 && pn532::is_ack(buf, 6)) {
                    stage = Stage::WaitReply;
                    deadline = now + NFC_REPLY_MS;
                } else {
                    failed();
                }
            } else if ((int32_t)(now - deadline) >= 0) {
                failed();
            }
            return;
        case Stage::WaitReply:
            if (frame_waiting()) {
                Bytes data;
                const size_t n = read_frame(buf, sizeof buf - 1);
                stage = Stage::Idle;
                if (pn532::parse_reply(buf, n, data)) on_reply(data, now);
                else failures++;
            } else if ((int32_t)(now - deadline) >= 0) {
                failed();
            }
            return;
    }
}

}  // namespace nfc

#else

namespace nfc {
void begin() {}
void loop(uint32_t) {}
}  // namespace nfc

#endif
