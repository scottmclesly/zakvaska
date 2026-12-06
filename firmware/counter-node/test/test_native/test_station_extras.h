// Host tests for the weigh station additions: the NDEF layouts (the tap tag
// and a gift sticker), the LED stick's lines and colours, the sticker line's
// guard, and the PN532's NTAG frames. Included by test_vsv3.cpp.
#pragma once

#include <unity.h>

#include <cstring>
#include <string>
#include <vector>

#include "hostline.h"
#include "ledbar.h"
#include "ndef.h"
#include "pn532.h"

namespace station_extras_tests {

// ---------------------------------------------------------------- NDEF
inline void test_a_link_record_abbreviates_its_prefix() {
    const ndef::Bytes m = ndef::uri_message("http://192.168.1.20:8421/tap");
    const uint8_t want[] = {0xD1, 0x01, 22, 'U', 0x03};
    TEST_ASSERT_EQUAL_HEX8_ARRAY(want, m.data(), 5);
    TEST_ASSERT_EQUAL_STRING_LEN("192.168.1.20:8421/tap", reinterpret_cast<const char*>(m.data() + 5), 21);
    TEST_ASSERT_EQUAL_HEX8(0x04, ndef::uri_message("https://a.b/")[4]);
    TEST_ASSERT_EQUAL_size_t(0, ndef::uri_message("").size());
    TEST_ASSERT_EQUAL_size_t(0, ndef::uri_message("https://" + std::string(255, 'x')).size());
}

inline void test_the_tap_tag_area_starts_with_st_s_capability_container() {
    const ndef::Bytes a = ndef::st25dv_area("http://10.0.0.5:8421/tap");
    const uint8_t cc[] = {0xE2, 0x40, 0x00, 0x01, 0x00, 0x00, 0x03, 0xFF, 0x03};
    TEST_ASSERT_EQUAL_HEX8_ARRAY(cc, a.data(), sizeof cc);
    TEST_ASSERT_EQUAL_HEX8(a.size() - 0, a.size());
    TEST_ASSERT_EQUAL(0u, a.size() % 4);
    // CC, 03 len, the message, FE, padding.
    const size_t message = ndef::uri_message("http://10.0.0.5:8421/tap").size();
    TEST_ASSERT_EQUAL_HEX8(message, a[9]);
    TEST_ASSERT_EQUAL_HEX8(0xFE, a[10 + message]);
    TEST_ASSERT_EQUAL_size_t(0, ndef::st25dv_area("http://" + std::string(300, 'x')).size());
}

inline void test_a_sticker_fits_an_ntag215_or_is_refused() {
    const std::string link = "https://scottmclesly.github.io/zakvaska/loaf/#v=1&d=20261205&n=Borodinsky&f=rye.85.wheat.15";
    const ndef::Bytes a = ndef::ntag215_area(link);
    TEST_ASSERT_TRUE(a.size() > 0);
    TEST_ASSERT_TRUE(a.size() <= ndef::NTAG215_NDEF_BYTES);
    TEST_ASSERT_EQUAL(0u, a.size() % 4);
    TEST_ASSERT_EQUAL_HEX8(0x03, a[0]);
    // The longest a short record allows still fits; nothing longer is made.
    TEST_ASSERT_TRUE(ndef::ntag215_area("https://" + std::string(254, 'x')).size() > 0);
    TEST_ASSERT_EQUAL_size_t(0, ndef::ntag215_area("https://" + std::string(255, 'x')).size());
}

inline void test_only_a_writeable_ntag215_capability_container_is_taken() {
    const uint8_t blank[4] = {0xE1, 0x10, 0x3E, 0x00};
    const uint8_t locked[4] = {0xE1, 0x10, 0x3E, 0x0F};
    const uint8_t ntag213[4] = {0xE1, 0x10, 0x12, 0x00};
    const uint8_t nothing[4] = {0, 0, 0, 0};
    TEST_ASSERT_TRUE(ndef::ntag215_cc_ok(blank));
    TEST_ASSERT_FALSE(ndef::ntag215_cc_ok(locked));
    TEST_ASSERT_FALSE(ndef::ntag215_cc_ok(ntag213));
    TEST_ASSERT_FALSE(ndef::ntag215_cc_ok(nothing));
}

// ---------------------------------------------------------------- PN532 / NTAG
inline void test_ntag_frames_never_reach_the_uid_lock_or_config_pages() {
    const uint8_t d[4] = {1, 2, 3, 4};
    for (uint8_t page : {0, 1, 2, 3, 130, 131, 132, 133, 134, 255})
        TEST_ASSERT_EQUAL_size_t(0, pn532::ntag_write(page, d).size());
    const pn532::Bytes w = pn532::ntag_write(4, d);
    const uint8_t want[] = {0xD4, 0x40, 0x01, 0xA2, 0x04, 1, 2, 3, 4};
    TEST_ASSERT_EQUAL_HEX8_ARRAY(want, w.data() + 5, sizeof want);
    TEST_ASSERT_TRUE(pn532::ntag_write(129, d).size() > 0);
    const pn532::Bytes r = pn532::ntag_read(3);
    const uint8_t want_r[] = {0xD4, 0x40, 0x01, 0x30, 0x03};
    TEST_ASSERT_EQUAL_HEX8_ARRAY(want_r, r.data() + 5, sizeof want_r);
}

inline void test_a_tag_says_what_kind_it_is() {
    // An NTAG215: ATQA 00 44, SAK 00, seven bytes of UID.
    const pn532::Bytes ntag{0x4B, 1, 1, 0x00, 0x44, 0x00, 7, 0x04, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66};
    pn532::Tag t;
    TEST_ASSERT_EQUAL(1, pn532::parse_targets(ntag, &t, 1));
    TEST_ASSERT_TRUE(t.ntag_family());
    TEST_ASSERT_FALSE(t.mifare_classic());
    TEST_ASSERT_EQUAL_HEX16(0x0044, t.atqa);
    // A MIFARE Classic 1K fob: ATQA 00 04, SAK 08, four bytes.
    const pn532::Bytes fob{0x4B, 1, 1, 0x00, 0x04, 0x08, 4, 0xDE, 0xAD, 0xBE, 0xEF};
    TEST_ASSERT_EQUAL(1, pn532::parse_targets(fob, &t, 1));
    TEST_ASSERT_FALSE(t.ntag_family());
    TEST_ASSERT_TRUE(t.mifare_classic());
}

inline void test_an_exchange_reply_is_read_only_when_it_succeeded() {
    pn532::Bytes answer;
    TEST_ASSERT_TRUE(pn532::exchange_ok({0x41, 0x00, 0xE1, 0x10, 0x3E, 0x00}, answer));
    TEST_ASSERT_EQUAL_size_t(4, answer.size());
    TEST_ASSERT_FALSE(pn532::exchange_ok({0x41, 0x01}, answer));  // timeout
    TEST_ASSERT_FALSE(pn532::exchange_ok({0x4B, 0x00}, answer));
}

// ---------------------------------------------------------------- UART framing
inline void feed(pn532::Framer& f, const pn532::Bytes& bytes, std::vector<pn532::Bytes>& got) {
    for (uint8_t b : bytes) {
        f.push(b);
        pn532::Bytes frame;
        if (f.pop(frame)) got.push_back(frame);
    }
}

inline void test_uart_bytes_are_cut_into_frames() {
    // Boot chatter, an ACK, then the firmware version reply, in one stream.
    pn532::Bytes stream{'r', 'o', 'm', 0x0A, 0x55};
    const pn532::Bytes ack{0x00, 0x00, 0xFF, 0x00, 0xFF, 0x00};
    const pn532::Bytes fw{0x00, 0x00, 0xFF, 0x06, 0xFA, 0xD5, 0x03, 0x32, 0x01, 0x06, 0x07, 0xE8, 0x00};
    stream.insert(stream.end(), ack.begin(), ack.end());
    stream.insert(stream.end(), fw.begin(), fw.end());
    pn532::Framer f;
    std::vector<pn532::Bytes> got;
    feed(f, stream, got);
    TEST_ASSERT_EQUAL(2, got.size());
    TEST_ASSERT_TRUE(pn532::is_ack(got[0].data(), got[0].size()));
    pn532::Bytes data;
    TEST_ASSERT_TRUE(pn532::parse_reply(got[1].data(), got[1].size(), data));
    TEST_ASSERT_EQUAL_HEX8(0x03, data[0]);
}

inline void test_a_frame_without_its_preamble_is_still_read() {
    const pn532::Bytes fw{0x00, 0xFF, 0x06, 0xFA, 0xD5, 0x03, 0x32, 0x01, 0x06, 0x07, 0xE8, 0x00};
    pn532::Framer f;
    std::vector<pn532::Bytes> got;
    feed(f, fw, got);
    TEST_ASSERT_EQUAL(1, got.size());
    TEST_ASSERT_EQUAL_HEX8(0x00, got[0][0]);
}

inline void test_a_damaged_uart_frame_is_dropped() {
    pn532::Bytes bad{0x00, 0x00, 0xFF, 0x06, 0xFA, 0xD5, 0x03, 0x32, 0x01, 0x06, 0x07, 0xE9, 0x00};
    const pn532::Bytes ack{0x00, 0x00, 0xFF, 0x00, 0xFF, 0x00};
    bad.insert(bad.end(), ack.begin(), ack.end());
    pn532::Framer f;
    std::vector<pn532::Bytes> got;
    feed(f, bad, got);
    TEST_ASSERT_EQUAL(1, got.size());  // only the ACK after it
    TEST_ASSERT_TRUE(pn532::is_ack(got[0].data(), got[0].size()));
}

inline void test_the_hsu_wakeup() {
    const pn532::Bytes w = pn532::hsu_wakeup();
    TEST_ASSERT_EQUAL_HEX8(0x55, w[0]);
    TEST_ASSERT_EQUAL_HEX8(0x55, w[1]);
    for (size_t i = 2; i < w.size(); i++) TEST_ASSERT_EQUAL_HEX8(0x00, w[i]);
    TEST_ASSERT_TRUE(w.size() >= 5);  // at least what Seeed's library sends
}

// ---------------------------------------------------------------- sticker line
inline std::string sticker_line(const std::string& uid, const std::string& url) {
    unsigned sum = 0;
    for (char c : url) sum += static_cast<uint8_t>(c);
    char tail[4];
    snprintf(tail, sizeof tail, "%02x", sum & 0xFF);
    return "sticker " + uid + " " + url + " " + tail;
}

inline void test_a_sound_sticker_line_is_taken() {
    bool ours = false;
    const auto s = hostline::parse_sticker(sticker_line("04a1b2c3d4e5f6", "https://x.io/loaf/#d=1"), 1400, ours);
    TEST_ASSERT_TRUE(ours);
    TEST_ASSERT_TRUE(s.ok);
    TEST_ASSERT_EQUAL_HEX8(0x04, s.uid[0]);
    TEST_ASSERT_EQUAL_HEX8(0xf6, s.uid[6]);
    TEST_ASSERT_EQUAL_STRING("https://x.io/loaf/#d=1", s.url.c_str());
}

inline void test_damaged_sticker_lines_are_refused_out_loud() {
    bool ours = false;
    const std::string good = sticker_line("04a1b2c3d4e5f6", "https://x.io/loaf/#d=1");
    std::string bad_sum = good;
    bad_sum[bad_sum.size() - 1] = bad_sum[bad_sum.size() - 1] == '0' ? '1' : '0';
    for (const std::string& line : {
             bad_sum,
             sticker_line("deadbeef", "https://x.io/"),          // a four-byte UID: a fob, never
             sticker_line("04a1b2c3d4e5zz", "https://x.io/"),    // not hex
             sticker_line("04a1b2c3d4e5f6", "http://192.168.1.2/"),  // not a public page
             sticker_line("04a1b2c3d4e5f6", "https://x.io/\x7f"),
             std::string("sticker 04a1b2c3d4e5f6"),
         }) {
        const auto s = hostline::parse_sticker(line, 1400, ours);
        TEST_ASSERT_TRUE(ours);
        TEST_ASSERT_FALSE(s.ok);
    }
    // Cut off at the reader's limit.
    TEST_ASSERT_FALSE(hostline::parse_sticker(good, good.size(), ours).ok);
    // Not ours at all.
    TEST_ASSERT_FALSE(hostline::parse_sticker("tare", 1400, ours).ok);
    TEST_ASSERT_FALSE(ours);
}

// ---------------------------------------------------------------- LED animation
inline int lit_count(const ledbar::Rgb* out, uint8_t floor) {
    int n = 0;
    for (int i = 0; i < ledbar::COUNT; i++) n += (out[i].r > floor || out[i].g > floor) ? 1 : 0;
    return n;
}

inline void test_the_fill_slides_and_settles() {
    ledbar::Animator a;
    ledbar::State s;
    ledbar::Rgb out[ledbar::COUNT];
    ledbar::parse("led bar 0 a", s);
    a.frame(s, 0, 64, out);
    ledbar::parse("led bar 100 a", s);
    a.frame(s, 20, 64, out);
    const int early = lit_count(out, 8);
    TEST_ASSERT_TRUE(early < 3);  // not all at once
    uint32_t t = 20;
    int last = early;
    for (; t < 400; t += 20) {
        a.frame(s, t, 64, out);
        const int now = lit_count(out, 8);
        TEST_ASSERT_TRUE(now >= last);  // only ever fills on the way up
        last = now;
    }
    for (; t < 3000; t += 20) a.frame(s, t, 64, out);
    TEST_ASSERT_EQUAL(ledbar::COUNT, lit_count(out, 8));
    ledbar::Rgb want[ledbar::COUNT];
    ledbar::render(s, t, 64, want);
    for (int i = 0; i < ledbar::COUNT; i++) TEST_ASSERT_TRUE(out[i] == want[i]);  // settles exactly
}

inline void test_an_empty_amber_bar_shows_its_track_and_off_goes_dark() {
    ledbar::Animator a;
    ledbar::State s;
    ledbar::Rgb out[ledbar::COUNT];
    ledbar::parse("led bar 0 a", s);
    for (uint32_t t = 0; t < 2000; t += 20) a.frame(s, t, 64, out);
    for (int i = 0; i < ledbar::COUNT; i++)  // a faint blue: no colour the bar itself uses
        TEST_ASSERT_TRUE((out[i] == ledbar::Rgb{0, 0, 64 / ledbar::TRACK_DIV}));
    ledbar::parse("led bar 35 a", s);
    for (uint32_t t = 2000; t < 4000; t += 20) a.frame(s, t, 64, out);
    TEST_ASSERT_TRUE(out[0].r > 0 && out[0].b == 0);  // reached: amber
    TEST_ASSERT_TRUE((out[9] == ledbar::Rgb{0, 0, 64 / ledbar::TRACK_DIV}));  // not yet: the track
    ledbar::parse("led off", s);
    a.frame(s, 4020, 64, out);
    TEST_ASSERT_TRUE(out[9].b > 0);  // fading, not snapped
    for (uint32_t t = 4040; t < 6000; t += 20) a.frame(s, t, 64, out);
    for (int i = 0; i < ledbar::COUNT; i++) TEST_ASSERT_TRUE(out[i] == ledbar::Rgb());
}

inline void test_a_one_reading_flash_is_softened_and_nothing_passes_the_cap() {
    ledbar::Animator a;
    ledbar::State s;
    ledbar::Rgb out[ledbar::COUNT];
    ledbar::parse("led bar 40 a", s);
    for (uint32_t t = 0; t < 2000; t += 20) a.frame(s, t, 64, out);
    ledbar::parse("led bar 100 r", s);
    a.frame(s, 2020, 64, out);
    TEST_ASSERT_TRUE(out[9].r < 32);  // a single frame of red is far from full red
    for (const char* line : {"led bar 100 g", "led pulse", "led bar 7 a", "led bar 100 r"}) {
        ledbar::parse(line, s);
        for (uint32_t t = 0; t < 1500; t += 13) {
            a.frame(s, 3000 + t, 64, out);
            for (int i = 0; i < ledbar::COUNT; i++)
                TEST_ASSERT_TRUE(out[i].r <= 64 && out[i].g <= 64 && out[i].b <= 64);
        }
    }
}

// ---------------------------------------------------------------- tap link line
inline std::string taplink_line(const std::string& url) {
    unsigned sum = 0;
    for (char c : url) sum += static_cast<uint8_t>(c);
    char tail[4];
    snprintf(tail, sizeof tail, "%02x", sum & 0xFF);
    return "taplink " + url + " " + tail;
}

inline void test_a_sound_taplink_line_is_taken() {
    bool ours = false;
    TEST_ASSERT_EQUAL_STRING("http://192.168.1.20:8421/tap",
                             hostline::parse_taplink(taplink_line("http://192.168.1.20:8421/tap"), 1400, ours).c_str());
    TEST_ASSERT_TRUE(ours);
}

inline void test_damaged_taplink_lines_are_refused() {
    bool ours = false;
    std::string bad_sum = taplink_line("http://192.168.1.20:8421/tap");
    bad_sum[bad_sum.size() - 1] = bad_sum[bad_sum.size() - 1] == '0' ? '1' : '0';
    for (const std::string& line : {
             bad_sum,
             taplink_line("http://192.168.1.20:8421/settings"),  // only ever the tap page
             taplink_line("ftp://192.168.1.20/tap"),
             taplink_line("http://x/\x7f/tap"),
             taplink_line("http://" + std::string(200, 'a') + "/tap"),  // longer than a tag should hold
             std::string("taplink http://x/tap"),
         }) {
        TEST_ASSERT_EQUAL_STRING("", hostline::parse_taplink(line, 1400, ours).c_str());
        TEST_ASSERT_TRUE(ours);
    }
    const std::string good = taplink_line("http://x/tap");
    TEST_ASSERT_EQUAL_STRING("", hostline::parse_taplink(good, good.size(), ours).c_str());  // cut off
    hostline::parse_taplink("tare", 1400, ours);
    TEST_ASSERT_FALSE(ours);
}

// ---------------------------------------------------------------- LED stick
inline void test_led_lines() {
    ledbar::State s;
    TEST_ASSERT_TRUE(ledbar::parse("led bar 57 a", s));
    TEST_ASSERT_TRUE(s.mode == ledbar::Mode::Bar);
    TEST_ASSERT_EQUAL(57, s.tenths);
    TEST_ASSERT_TRUE(ledbar::parse("led bar 100 g", s));
    TEST_ASSERT_TRUE(s.colour == ledbar::Colour::Green);
    TEST_ASSERT_TRUE(ledbar::parse("led pulse", s));
    TEST_ASSERT_TRUE(s.mode == ledbar::Mode::Pulse);
    TEST_ASSERT_TRUE(ledbar::parse("led off", s));
    TEST_ASSERT_TRUE(s.mode == ledbar::Mode::Off);
    ledbar::State kept;
    kept.mode = ledbar::Mode::Pulse;
    for (const char* bad : {"led bar 101 a", "led bar 50 x", "led bar  50 a", "led bar 50", "led bar 5000 a",
                            "led bar -1 a", "led on", "led bar 50 a "}) {
        ledbar::State t = kept;
        TEST_ASSERT_FALSE(ledbar::parse(bad, t));
        TEST_ASSERT_TRUE(t == kept);
    }
}

inline void test_a_bar_lights_whole_leds_and_fades_the_leading_one() {
    ledbar::State s;
    ledbar::parse("led bar 53 a", s);
    ledbar::Rgb out[ledbar::COUNT];
    ledbar::render(s, 0, 255, out);
    for (int i = 0; i < 5; i++) TEST_ASSERT_EQUAL(255, out[i].r);
    TEST_ASSERT_EQUAL(255 * 3 / 10, out[5].r);
    for (int i = 6; i < 10; i++) TEST_ASSERT_TRUE(out[i] == ledbar::Rgb());
    ledbar::parse("led bar 100 r", s);
    ledbar::render(s, 0, 255, out);
    for (int i = 0; i < 10; i++) TEST_ASSERT_TRUE((out[i] == ledbar::Rgb{255, 0, 0}));
}

inline void test_nothing_is_ever_brighter_than_the_cap() {
    ledbar::Rgb out[ledbar::COUNT];
    for (const char* line : {"led bar 100 a", "led bar 100 g", "led bar 100 r", "led bar 37 a", "led pulse"}) {
        ledbar::State s;
        ledbar::parse(line, s);
        for (uint32_t t = 0; t < ledbar::PULSE_MS; t += 37) {
            ledbar::render(s, t, ledbar::DEFAULT_CAP, out);
            for (int i = 0; i < ledbar::COUNT; i++) {
                TEST_ASSERT_TRUE(out[i].r <= ledbar::DEFAULT_CAP);
                TEST_ASSERT_TRUE(out[i].g <= ledbar::DEFAULT_CAP);
                TEST_ASSERT_TRUE(out[i].b <= ledbar::DEFAULT_CAP);
            }
        }
    }
}

inline void test_the_pulse_breathes() {
    ledbar::State s;
    ledbar::parse("led pulse", s);
    ledbar::Rgb lo[ledbar::COUNT], hi[ledbar::COUNT];
    ledbar::render(s, 0, 255, lo);
    ledbar::render(s, ledbar::PULSE_MS / 2, 255, hi);
    TEST_ASSERT_TRUE(lo[0].r < 30);
    TEST_ASSERT_TRUE(hi[0].r > 240);
    TEST_ASSERT_TRUE(hi[0] == hi[9]);
}

inline void test_the_pulse_takes_each_due_jars_colour_in_turn() {
    ledbar::State s;
    TEST_ASSERT_TRUE(ledbar::parse("led pulse ff0000 0000ff", s));
    TEST_ASSERT_EQUAL(2, s.pulses);
    ledbar::Rgb a[ledbar::COUNT], b[ledbar::COUNT], c[ledbar::COUNT];
    const uint32_t peak = ledbar::PULSE_MS / 2;
    ledbar::render(s, peak, 255, a);                         // first breath: red
    ledbar::render(s, ledbar::PULSE_MS + peak, 255, b);      // second: blue
    ledbar::render(s, 2 * ledbar::PULSE_MS + peak, 255, c);  // and red again
    TEST_ASSERT_TRUE(a[0].r > 240 && a[0].b == 0);
    TEST_ASSERT_TRUE(b[0].b > 240 && b[0].r == 0);
    TEST_ASSERT_TRUE(c[0] == a[0]);
    // The change comes at the dim end of a breath, never at its height.
    ledbar::render(s, ledbar::PULSE_MS - 1, 255, a);
    ledbar::render(s, ledbar::PULSE_MS, 255, b);
    TEST_ASSERT_TRUE(a[0].r < 30 && b[0].b < 30);
    // Capped like everything else.
    ledbar::parse("led pulse ffffff", s);
    ledbar::render(s, peak, ledbar::DEFAULT_CAP, a);
    TEST_ASSERT_TRUE(a[0].r <= ledbar::DEFAULT_CAP && a[0].g <= ledbar::DEFAULT_CAP && a[0].b <= ledbar::DEFAULT_CAP);
    // Bare "led pulse" is still amber.
    ledbar::parse("led pulse", s);
    TEST_ASSERT_EQUAL(0, s.pulses);
}

inline void test_damaged_pulse_lines_are_refused() {
    ledbar::State kept;
    ledbar::parse("led bar 40 a", kept);
    for (const char* bad : {"led pulse ", "led pulse ff000", "led pulse ff00000", "led pulse FF0000",
                            "led pulse ff00zz", "led pulse  ff0000", "led pulse ff0000 ", "led pulseff0000",
                            "led pulse 111111 222222 333333 444444 555555"}) {
        ledbar::State t = kept;
        TEST_ASSERT_FALSE(ledbar::parse(bad, t));
        TEST_ASSERT_TRUE(t == kept);
    }
}

inline void run_all() {
    RUN_TEST(test_a_link_record_abbreviates_its_prefix);
    RUN_TEST(test_the_tap_tag_area_starts_with_st_s_capability_container);
    RUN_TEST(test_a_sticker_fits_an_ntag215_or_is_refused);
    RUN_TEST(test_only_a_writeable_ntag215_capability_container_is_taken);
    RUN_TEST(test_ntag_frames_never_reach_the_uid_lock_or_config_pages);
    RUN_TEST(test_a_tag_says_what_kind_it_is);
    RUN_TEST(test_an_exchange_reply_is_read_only_when_it_succeeded);
    RUN_TEST(test_uart_bytes_are_cut_into_frames);
    RUN_TEST(test_a_frame_without_its_preamble_is_still_read);
    RUN_TEST(test_a_damaged_uart_frame_is_dropped);
    RUN_TEST(test_the_hsu_wakeup);
    RUN_TEST(test_a_sound_sticker_line_is_taken);
    RUN_TEST(test_damaged_sticker_lines_are_refused_out_loud);
    RUN_TEST(test_the_fill_slides_and_settles);
    RUN_TEST(test_an_empty_amber_bar_shows_its_track_and_off_goes_dark);
    RUN_TEST(test_a_one_reading_flash_is_softened_and_nothing_passes_the_cap);
    RUN_TEST(test_a_sound_taplink_line_is_taken);
    RUN_TEST(test_damaged_taplink_lines_are_refused);
    RUN_TEST(test_led_lines);
    RUN_TEST(test_a_bar_lights_whole_leds_and_fades_the_leading_one);
    RUN_TEST(test_nothing_is_ever_brighter_than_the_cap);
    RUN_TEST(test_the_pulse_breathes);
    RUN_TEST(test_the_pulse_takes_each_due_jars_colour_in_turn);
    RUN_TEST(test_damaged_pulse_lines_are_refused);
}

}  // namespace station_extras_tests
