// Host tests for the guard on lines from the host. Included by
// test_vsv3.cpp. The destructive opcodes are here, as cases that must be
// refused, so that they never need to be tried on a real node.
#pragma once

#include <unity.h>

#include <string>

#include "hostline.h"

namespace hostline_tests {

using hostline::Verdict;

inline std::string line_for(uint16_t opcode, const std::string& hex) {
    unsigned sum = 0;
    for (size_t i = 0; i + 1 < hex.size(); i += 2) sum += std::stoul(hex.substr(i, 2), nullptr, 16);
    char buf[16];
    snprintf(buf, sizeof buf, "send %04x ", opcode);
    char tail[8];
    snprintf(tail, sizeof tail, " %02x", sum & 0xFF);
    return std::string(buf) + hex + tail;
}

inline void test_only_the_two_screen_commands_are_ever_passed() {
    TEST_ASSERT_TRUE(hostline::may_send(0x4444));
    TEST_ASSERT_TRUE(hostline::may_send(0x4440));
    int passed = 0;
    for (unsigned op = 0; op <= 0xFFFF; op++) passed += hostline::may_send(static_cast<uint16_t>(op));
    TEST_ASSERT_EQUAL_INT(2, passed);  // of all 65,536
}

inline void test_destructive_and_disruptive_opcodes_are_refused_in_silence() {
    // Each sent as a perfectly well-formed line, so only the opcode decides.
    const uint16_t never[] = {
        0xA087,                          // factory reset
        0x8031, 0x8032, 0x8033, 0x8034,  // firmware update (BT_ETEKCITY_V3)
        0x8035, 0x8036, 0x8037, 0x8038,  // firmware update (KMP V4)
        0x4201, 0x4202,                  // key negotiation and bind: the session itself
        0x4447,                          // language: restarts the scale
        0x444B, 0x444C,                  // delete history; device save state
        0x4441, 0x4442,                  // add / reorder stored foods (not used by this node)
        0xA104, 0xA105, 0xA180, 0xA185,  // standby, brightness, unit, tare
        0x4102, 0xA081,                  // enabled units, clock
    };
    for (uint16_t op : never) {
        TEST_ASSERT_FALSE(hostline::may_send(op));
        const hostline::Parsed p = hostline::parse_send(line_for(op, "01"), 1400);
        TEST_ASSERT_TRUE(p.verdict == Verdict::NotOurs);
        TEST_ASSERT_TRUE(p.payload.empty());
    }
}

inline void test_a_sound_line_is_sent_with_its_payload() {
    const hostline::Parsed p = hostline::parse_send("send 4444 0857617465720000 0b", 1400);
    TEST_ASSERT_TRUE(p.verdict == Verdict::Send);
    TEST_ASSERT_EQUAL_HEX16(0x4444, p.opcode);
    TEST_ASSERT_EQUAL_size_t(8, p.payload.size());
    TEST_ASSERT_EQUAL_HEX8(0x08, p.payload[0]);
    TEST_ASSERT_EQUAL_HEX8('W', p.payload[1]);
    // an empty payload: "take the food off the screen"
    const hostline::Parsed empty = hostline::parse_send("send 4444  00", 1400);
    TEST_ASSERT_TRUE(empty.verdict == Verdict::Send && empty.payload.empty());
    // a page of the menu, about a thousand characters
    const std::string page = line_for(0x4440, std::string(990, 'a'));
    TEST_ASSERT_TRUE(hostline::parse_send(page, 1400).verdict == Verdict::Send);
}

inline void test_a_damaged_line_is_refused_and_carries_nothing() {
    const char* bad[] = {
        "send 4444 0857617465720000 0c",   // sum off by one
        "send 4444 0857617465720000",      // no sum at all
        "send 4444 085761746572000 0b",    // an odd number of digits
        "send 4444 08576174657200zz 0b",   // not hex
        "send 4444 0857617465720000 0B",   // upper case is not what is sent
        "send 4444 0857617465720000 0",    // half a sum
        "send 4444",                       // nothing after the opcode
    };
    for (const char* line : bad) {
        const hostline::Parsed p = hostline::parse_send(line, 1400);
        TEST_ASSERT_TRUE_MESSAGE(p.verdict == Verdict::Bad, line);
        TEST_ASSERT_TRUE(p.payload.empty());
    }
    // a line that filled the reader's buffer was cut off, whatever it says
    const std::string cut = line_for(0x4440, std::string(1390, 'a'));
    TEST_ASSERT_TRUE(cut.size() >= 1400);
    TEST_ASSERT_TRUE(hostline::parse_send(cut, 1400).verdict == Verdict::Bad);
}

inline void test_a_line_cut_in_half_is_never_half_a_menu() {
    // What happened on the board before the checksum: the first 255 bytes
    // of a page arrived, the rest was lost, and a newline ended it.
    const std::string page = line_for(0x4440, std::string(990, '1'));
    for (size_t keep : {size_t(20), size_t(255), size_t(256), size_t(600), page.size() - 1}) {
        const hostline::Parsed p = hostline::parse_send(page.substr(0, keep), 1400);
        TEST_ASSERT_FALSE(p.verdict == Verdict::Send);
    }
}

inline void test_lines_that_only_look_like_ours() {
    const char* not_ours[] = {
        "", "tare", "send", "send ", "send 444", "SEND 4444 00 00", "send 44440 08 08",
        "send 4444x08 08", "send zzzz 00 00", " send 4444 00 00", "resend 4444 00 00",
        "send A087 01 01",  // upper-case opcode: not parsed as hex at all
    };
    for (const char* line : not_ours)
        TEST_ASSERT_TRUE_MESSAGE(hostline::parse_send(line, 1400).verdict == Verdict::NotOurs, line);
}

inline void run_all() {
    RUN_TEST(test_only_the_two_screen_commands_are_ever_passed);
    RUN_TEST(test_destructive_and_disruptive_opcodes_are_refused_in_silence);
    RUN_TEST(test_a_sound_line_is_sent_with_its_payload);
    RUN_TEST(test_a_damaged_line_is_refused_and_carries_nothing);
    RUN_TEST(test_a_line_cut_in_half_is_never_half_a_menu);
    RUN_TEST(test_lines_that_only_look_like_ours);
}

}  // namespace hostline_tests
