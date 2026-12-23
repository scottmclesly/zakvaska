#include "nfc.h"

#include <Arduino.h>
#include <Wire.h>

#include "config.h"
#include "ndef.h"
#include "bus.h"
#include "ota.h"
#include "out.h"
#include "pins.h"
#include "pn532.h"
#include "pn532_link.h"

#include <esp_system.h>

#if USE_NFC

namespace nfc {
namespace {

using pn532::Bytes;

// Setting up: Firmware, Sam, Retries. Then round after round: the field
// off and on again (so a tag halted last round answers), the first poll,
// and if that found a tag, halting it and a second poll for another.
enum class Step {
    Firmware, Sam, Retries, FieldOff, FieldOn, CheckTx, Poll1, Release, Poll2, ReadCc, WritePage, Verify
};
enum class Stage { Idle, WaitAck, WaitReply };

Step step = Step::Firmware;
Stage stage = Stage::Idle;
uint32_t deadline = 0, next_at = 0, last_tag_line = 0;
uint8_t failures = 0;
bool ready = false, said_absent = false;
// A reader that answered once this boot and then stopped: how many times it
// has been tried again since, and when the node restarts for it (0: not).
bool ever_ready = false;
uint8_t lost_runs = 0;
uint32_t restart_at = 0;
// The reader's health (docs/feed-flow.md, table A). A PN532 can go on
// answering every command and find no tag: on 2026-12-15 it polled for ten
// minutes with a fob on it and read it twenty seconds after the node was
// restarted and set it up again. So it is set up afresh whenever
// `watch` says (at once when something is put on the scale and no tag is
// read; not on a timer, which 0.6.4 did and which froze it within the hour), every reply is checked to be the
// answer to its own command, and what it did is counted and said, so the
// app's log can show the next time it happens. It is never put to sleep:
// 0.6.3 did that every three hours, and the reader stopped answering for
// good thirteen minutes after the first one.
uint32_t checked_at = 0, last_round_at = 0;
uint32_t rounds = 0, reinits = 0, stalls = 0, tx_off = 0;
uint32_t st_polls = 0, st_found = 0, st_timeouts = 0, st_bad = 0, st_sendfail = 0, st_lost = 0;
int last_tx = -1;  // TxControl as last read with the field on, -1 not yet
pn532::ReaderWatch watch;
pn532::PowerCut power;  // row A11; does nothing on a board with no switch
pn532::PresenceSet presence;
pn532::Tag round_tags[pn532::PresenceSet::SLOTS];  // what this round has found so far
int round_n = 0;

// A gift sticker to write, and how far it has got.
struct Job {
    bool active = false;
    pn532::Tag tag;
    ndef::Bytes area;
    uint32_t until = 0;
    size_t page = 0;         // pages written so far
    size_t verified = 0;     // bytes read back so far
    bool after_poll2 = false;  // where the round carries on from when it is done
} job;

void say_state(const char* state, const char* extra = "") {
    out::eventf("{\"type\":\"nfc\",\"state\":\"%s\",\"transport\":\"%s\"%s,\"ts\":%lu}", state, pn532link::name(), extra,
                (unsigned long)millis());
}

// How the reader has been: what Zakvaska logs, so the next time it goes
// deaf the notebook can say when, after how long, and what was tried.
void say_health(const char* state) {
    // With the reader lost, how the bus stands now: what the last send came
    // back with, the two lines, whether the reader's address answers at
    // all, and whether the tap tag beside it on the same wires does. A dead
    // reader on a live bus and a dead bus are told apart by these.
    char bus_now[96] = "";
#if !PN532_UART
    if (!ready && stage == Stage::Idle)
        snprintf(bus_now, sizeof bus_now, ",\"err\":%d,\"sda\":%d,\"scl\":%d,\"probe\":%d,\"tap\":%d",
                 pn532link::last_error, digitalRead(PIN_I2C_SDA), digitalRead(PIN_I2C_SCL),
                 bus::probe(pn532::I2C_ADDRESS), bus::tap_answering());
#endif
    char extra[360];
    const int n = snprintf(
        extra, sizeof extra,
        ",\"up_s\":%lu,\"rounds\":%lu,\"polls\":%lu,\"found\":%lu,\"reinits\":%lu,\"nudges\":%lu,\"cures\":%lu,"
        "\"stalls\":%lu,\"lost\":%lu,\"timeouts\":%lu,\"bad\":%lu,\"sendfail\":%lu,\"tx\":%d,\"tx_off\":%lu,"
        "\"heap\":%lu,\"rr\":%d,\"cuts\":%lu%s",
        (unsigned long)(millis() / 1000), (unsigned long)rounds, (unsigned long)st_polls, (unsigned long)st_found,
        (unsigned long)reinits, (unsigned long)watch.nudges, (unsigned long)watch.cures, (unsigned long)stalls,
        (unsigned long)st_lost, (unsigned long)st_timeouts, (unsigned long)st_bad, (unsigned long)st_sendfail, last_tx,
        (unsigned long)tx_off, (unsigned long)ESP.getFreeHeap(), (int)esp_reset_reason(), (unsigned long)power.cuts,
        bus_now);
    if (n > 0 && n < (int)sizeof extra) say_state(state, extra);
    else say_state(state);
}

bool nothing_here() {
    pn532::Tag here[pn532::PresenceSet::SLOTS];
    return presence.present(here) == 0;
}

// The reader set up from the start again: firmware, SAM, retries. Never in
// the middle of a sticker: the round it would interrupt is the job's.
void set_up_again(uint32_t now) {
    reinits++;
    step = Step::Firmware;
    next_at = now + NFC_POLL_MS;
}

void say_tag(const char* type, const pn532::Tag& tag) {
    char uid[21];
    pn532::uid_hex(tag, uid);
    out::eventf("{\"type\":\"%s\",\"uid\":\"%s\",\"ts\":%lu}", type, uid, (unsigned long)millis());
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
        case Step::CheckTx: frame = pn532::read_register(pn532::CIU_TX_CONTROL); break;
        case Step::Poll1:
        case Step::Poll2: frame = pn532::in_list_passive_target(1); break;
        case Step::Release: frame = pn532::in_release(); break;
        case Step::ReadCc: frame = pn532::ntag_read(3); break;
        case Step::WritePage: {
            const uint8_t page = static_cast<uint8_t>(pn532::NTAG_FIRST_USER_PAGE + job.page);
            frame = pn532::ntag_write(page, job.area.data() + 4 * job.page);
            break;
        }
        case Step::Verify:
            frame = pn532::ntag_read(static_cast<uint8_t>(pn532::NTAG_FIRST_USER_PAGE + job.verified / 4));
            break;
    }
    if (what == Step::Poll1 || what == Step::Poll2) st_polls++;
    if (frame.empty()) {  // a page no sticker may touch: never sent
        stage = Stage::Idle;
        failures++;
        return;
    }
    if (what == Step::Firmware) pn532link::wake();
    if (pn532link::send(frame)) {
        stage = Stage::WaitAck;
        deadline = millis() + NFC_ACK_MS;
    } else {
        stage = Stage::Idle;
        failures++;
        st_sendfail++;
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
    st_lost++;
    // Said with how the bus stood as it was lost: what the last send came
    // back with, and whether either line is held low.
    char bus[96] = "";
#if !PN532_UART
    snprintf(bus, sizeof bus, ",\"err\":%d,\"sda\":%d,\"scl\":%d,\"step\":%d,\"tap\":%d", pn532link::last_error,
             digitalRead(PIN_I2C_SDA), digitalRead(PIN_I2C_SCL), (int)step, bus::tap_answering());
#endif
    if (ready || !said_absent) say_state("absent", bus);
    ready = false;
    said_absent = true;
    failures = 0;
    step = Step::Firmware;
    next_at = now + NFC_RETRY_MS;
    pn532link::reset();  // the link started over, not only the reader woken
#ifdef PIN_PN532_POWER
    // Row A11: its supply is cut, every time it is lost. The one thing that
    // has ever brought back a reader that stopped answering. Not in the
    // middle of a sticker (there is none: the reader is lost).
    const uint32_t back_at = power.begin(now);
    digitalWrite(PIN_PN532_POWER, LOW);
    if ((int32_t)(next_at - back_at) < 0) next_at = back_at;
#endif
    // The reader answered earlier and has not since, whatever the link was
    // told: restart the node, once. A reader that was never there (or is
    // still hung after the restart) never answered this boot, so this does
    // not loop. Not while an update or a sticker is under way, and not on
    // an image that has yet to prove itself: a restart then is a rollback.
    if (ever_ready && ++lost_runs >= NFC_RESTART_AFTER && !restart_at && !job.active && !ota::busy() &&
        !ota::receiving() && !ota::pending()) {
        say_state("restarting");
        restart_at = now + NFC_RESTART_DELAY_MS;  // the line goes out first
    }
}

// Every tag this round found, as one answer to the presence tracker.
void end_round(uint32_t now) {
    pn532::PresenceSet::Change changes[2 * pn532::PresenceSet::SLOTS];
    const int changed = presence.poll(round_tags, round_n, now, changes);
    for (int i = 0; i < changed; i++) {
        const bool arrived = changes[i].kind == pn532::Presence::Event::Arrived;
        if (arrived) {
            const uint32_t cures = watch.cures;
            watch.tag_arrived(now);
            // Read only after the reader was set up again for it: said at
            // once, so the app's log has the moment.
            if (watch.cures != cures) say_health("ready");
        }
        say_tag(arrived ? "tag" : "tag_gone", changes[i].tag);
    }
    if (changed) last_tag_line = now;
    // Said again now and then, so a bridge that started late (or a
    // Zakvaska that restarted) still learns what is here.
    if (now - last_tag_line >= NFC_REPEAT_MS) {
        pn532::Tag here[pn532::PresenceSet::SLOTS];
        for (int i = presence.present(here); i-- > 0;) say_tag("tag", here[i]);
        last_tag_line = now;
    }
    round_n = 0;
    rounds++;
    last_round_at = now;
    next_at = now + NFC_POLL_MS;
    step = Step::FieldOff;
    // Row A6: set up afresh at once when something went on the scale and
    // no tag was read. Row A5: never on a timer.
    if (!job.active) {
        const uint32_t nudges = watch.nudges;
        if (watch.round(!nothing_here(), now)) {
            // For something on the scale and no tag, the link is started
            // over too: what a restart of the node did when that cured it.
            if (watch.nudges != nudges) pn532link::reset();
            set_up_again(now);
        }
    }
}

void sticker_done(bool ok, const char* why) {
    char uid[21];
    pn532::uid_hex(job.tag, uid);
    if (ok)
        out::eventf("{\"type\":\"sticker\",\"uid\":\"%s\",\"ok\":true,\"bytes\":%u,\"ts\":%lu}", uid,
                    (unsigned)job.area.size(), (unsigned long)millis());
    else
        out::eventf("{\"type\":\"sticker\",\"uid\":\"%s\",\"ok\":false,\"why\":\"%s\",\"ts\":%lu}", uid, why,
                    (unsigned long)millis());
    job.active = false;
}

// Back to the round where it was left: the release after the first poll,
// or the end of the round after the second.
void carry_on(uint32_t now) {
    if (job.after_poll2) end_round(now);
    else start(Step::Release);
}

void sticker_failed(const char* why, uint32_t now) {
    sticker_done(false, why);
    carry_on(now);
}

// A poll found `tag`, now selected as Tg 1. If it is the sticker's tag,
// the writing starts here and the round waits for it. True if it did.
bool maybe_write(const pn532::Tag& tag, bool after_poll2, uint32_t now) {
    if (!job.active || tag != job.tag) return false;
    job.after_poll2 = after_poll2;
    // A fob is never written to. A UID of the right length with the wrong
    // answer to selection is not an NTAG either.
    if (!tag.ntag_family()) {
        sticker_failed(tag.mifare_classic() ? "mifare_classic" : "not_ntag", now);
        return true;
    }
    start(Step::ReadCc);
    return true;
}

// A reply to some other command than the one sent: the reader and the node
// are out of step. A failure like any other, so five running start the
// link over.
uint8_t failures_before = 0;
void wrong_reply() {
    st_bad++;
    failures = failures_before;  // on_reply cleared it for an answer; this was not one
    failed();
}

void on_reply(const Bytes& data, uint32_t now) {
    failures_before = failures;
    failures = 0;
    switch (step) {
        case Step::Firmware: {
            if (data.size() < 4 || data[0] != pn532::CMD_GET_FIRMWARE_VERSION + 1) return wrong_reply();
            if (!ready) {  // said when it comes back, not each time it is set up again
                char extra[24];
                snprintf(extra, sizeof extra, ",\"fw\":\"%u.%u\"", data[2], data[3]);
                say_state("ready", extra);
            }
            ready = true;
            ever_ready = true;
            lost_runs = 0;
            said_absent = false;
            start(Step::Sam);
            return;
        }
        case Step::Sam:
            if (!pn532::reply_is(data, pn532::CMD_SAM_CONFIGURATION)) return wrong_reply();
            start(Step::Retries);
            return;
        case Step::Retries:
            if (!pn532::reply_is(data, pn532::CMD_RF_CONFIGURATION)) return wrong_reply();
            watch.set_up(now);
            last_round_at = now;
            start(Step::FieldOff);
            return;
        case Step::FieldOff:
            if (!pn532::reply_is(data, pn532::CMD_RF_CONFIGURATION)) return wrong_reply();
            next_at = now + NFC_FIELD_OFF_MS;
            step = Step::FieldOn;
            return;
        case Step::FieldOn:
            if (!pn532::reply_is(data, pn532::CMD_RF_CONFIGURATION)) return wrong_reply();
            next_at = now + NFC_FIELD_ON_MS;
            step = Step::Poll1;
            if (now - checked_at >= NFC_CHECK_MS) step = Step::CheckTx;
            return;
        case Step::CheckTx: {
            checked_at = now;
            uint8_t tx = 0;
            if (!pn532::register_value(data, tx)) return wrong_reply();
            last_tx = tx;
            // The field was put on ten milliseconds ago. If the antenna is
            // not being driven, no tag can answer: set up again.
            if ((tx & pn532::TX_RF_ON) != pn532::TX_RF_ON) {
                tx_off++;
                set_up_again(now);
                return;
            }
            start(Step::Poll1);
            return;
        }
        case Step::Poll1: {
            if (!pn532::reply_is(data, pn532::CMD_IN_LIST_PASSIVE_TARGET)) return wrong_reply();
            round_n = pn532::parse_targets(data, round_tags, 1);
            if (round_n) st_found++;
            if (round_n == 0) return end_round(now);
            if (maybe_write(round_tags[0], false, now)) return;
            start(Step::Release);  // halted, so the next poll can hear another
            return;
        }
        case Step::Release:
            if (!pn532::reply_is(data, pn532::CMD_IN_RELEASE)) return wrong_reply();
            start(Step::Poll2);
            return;
        case Step::Poll2: {
            if (!pn532::reply_is(data, pn532::CMD_IN_LIST_PASSIVE_TARGET)) return wrong_reply();
            pn532::Tag other;
            if (pn532::parse_targets(data, &other, 1) == 1 && other != round_tags[0]) {
                round_tags[round_n++] = other;
                if (maybe_write(other, true, now)) return;
            }
            end_round(now);
            return;
        }
        case Step::ReadCc: {
            Bytes answer;
            if (!pn532::exchange_ok(data, answer) || answer.size() < 4) return sticker_failed("read", now);
            if (!ndef::ntag215_cc_ok(answer.data())) return sticker_failed("not_ntag215", now);
            job.page = 0;
            start(Step::WritePage);
            return;
        }
        case Step::WritePage: {
            Bytes answer;
            if (!pn532::exchange_ok(data, answer)) return sticker_failed("write", now);
            if (++job.page < job.area.size() / 4) return start(Step::WritePage);
            job.verified = 0;
            start(Step::Verify);
            return;
        }
        case Step::Verify: {
            Bytes answer;
            if (!pn532::exchange_ok(data, answer) || answer.size() < 16) return sticker_failed("verify", now);
            const size_t n = std::min<size_t>(16, job.area.size() - job.verified);
            if (memcmp(answer.data(), job.area.data() + job.verified, n) != 0) return sticker_failed("verify", now);
            job.verified += n;
            if (job.verified < job.area.size()) return start(Step::Verify);
            sticker_done(true, "");
            carry_on(now);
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
    say_health(ready ? "ready" : "absent");
    pn532::Tag here[pn532::PresenceSet::SLOTS];
    for (int i = presence.present(here); i-- > 0;) say_tag("tag", here[i]);
    if (ready) last_tag_line = now;
}

}  // namespace

void begin() {
#ifdef PIN_PN532_POWER
    pinMode(PIN_PN532_POWER, OUTPUT);
    digitalWrite(PIN_PN532_POWER, HIGH);  // on, and it stays on unless the reader is lost
#endif
    pn532link::begin();  // on I2C the bus itself is started by src/bus.cpp
    next_at = millis() + 500;  // the reader needs a moment after power-up
}

void weight(int32_t decigrams, bool stable, uint32_t now) { watch.weight(decigrams, stable, now); }

void sticker(const hostline::Sticker& s) {
    pn532::Tag tag;
    tag.uid_len = 7;
    memcpy(tag.uid, s.uid, 7);
    if (job.active) {
        job.tag = tag;  // for sticker_done's UID
        return sticker_done(false, "busy");
    }
    job = Job();
    job.tag = tag;
    job.area = ndef::ntag215_area(s.url);
    if (job.area.empty()) return sticker_done(false, "too_long");
    if (!ready) return sticker_done(false, "no_reader");
    job.until = millis() + STICKER_WAIT_MS;
    job.active = true;
}

void loop(uint32_t now) {
    uint8_t buf[40];
    if (restart_at && (int32_t)(now - restart_at) >= 0) ESP.restart();
#ifdef PIN_PN532_POWER
    if (power.restored(now)) {
        digitalWrite(PIN_PN532_POWER, HIGH);
        pn532link::reset();  // the lines sagged with its supply: started over
    }
#endif
    say_again(now);
    // Row A8: ready, yet no round has finished for a long while. Whatever
    // it is waiting on is not coming: set up again.
    if (ready && !job.active && stage == Stage::Idle && last_round_at && now - last_round_at >= NFC_STALL_MS) {
        last_round_at = now;
        stalls++;
        set_up_again(now);
    }
    if (job.active && stage == Stage::Idle && (int32_t)(now - job.until) >= 0 &&
        step != Step::ReadCc && step != Step::WritePage && step != Step::Verify)
        sticker_done(false, "no_tag");
    switch (stage) {
        case Stage::Idle:
            if (failures >= NFC_MAX_FAILURES) return lost(now);
            if ((int32_t)(now - next_at) >= 0) start(step);
            return;
        case Stage::WaitAck: {
            const size_t n = pn532link::take(buf, 6);
            if (n) {
                if (n == 6 && pn532::is_ack(buf, 6)) {
                    stage = Stage::WaitReply;
                    deadline = now + NFC_REPLY_MS;
                } else {
                    failed();
                }
            } else if ((int32_t)(now - deadline) >= 0) {
                st_timeouts++;
                failed();
            }
            return;
        }
        case Stage::WaitReply: {
            const size_t n = pn532link::take(buf, sizeof buf - 1);
            if (n) {
                Bytes data;
                stage = Stage::Idle;
                if (pn532::parse_reply(buf, n, data)) {
                    on_reply(data, now);
                } else {
                    failures_before = failures;
                    wrong_reply();
                }
            } else if ((int32_t)(now - deadline) >= 0) {
                st_timeouts++;
                failed();
            }
            return;
        }
    }
}

}  // namespace nfc

#else

namespace nfc {
void begin() {}
void loop(uint32_t) {}
void weight(int32_t, bool, uint32_t) {}
void sticker(const hostline::Sticker&) {
    out::eventf("{\"type\":\"sticker\",\"ok\":false,\"why\":\"no_reader\",\"ts\":%lu}", (unsigned long)millis());
}
}  // namespace nfc

#endif
