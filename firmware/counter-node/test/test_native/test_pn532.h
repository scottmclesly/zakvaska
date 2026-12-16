// Host tests for the PN532 frames. Included by test_vsv3.cpp, which holds the
// one main() a test folder may have.
//
// The command frames are the ones in NXP's manual and in every PN532 trace:
// GetFirmwareVersion is 00 00 FF 02 FE D4 02 2A 00, and so on.
#pragma once

#include <unity.h>

#include "pn532.h"

namespace pn532_tests {

using pn532::Bytes;

inline void bytes_equal(const Bytes& want, const Bytes& got) {
    TEST_ASSERT_EQUAL_size_t(want.size(), got.size());
    TEST_ASSERT_EQUAL_HEX8_ARRAY(want.data(), got.data(), want.size());
}

inline void test_command_frames() {
    bytes_equal({0x00, 0x00, 0xFF, 0x02, 0xFE, 0xD4, 0x02, 0x2A, 0x00}, pn532::get_firmware_version());
    bytes_equal({0x00, 0x00, 0xFF, 0x04, 0xFC, 0xD4, 0x4A, 0x01, 0x00, 0xE1, 0x00},
                pn532::in_list_passive_target());
    bytes_equal({0x00, 0x00, 0xFF, 0x05, 0xFB, 0xD4, 0x14, 0x01, 0x14, 0x00, 0x03, 0x00},
                pn532::sam_configuration());
    bytes_equal({0x00, 0x00, 0xFF, 0x06, 0xFA, 0xD4, 0x32, 0x05, 0xFF, 0x01, 0x01, 0xF4, 0x00},
                pn532::passive_activation_retries(1));
    bytes_equal({0x00, 0x00, 0xFF, 0x04, 0xFC, 0xD4, 0x32, 0x01, 0x01, 0xF8, 0x00}, pn532::rf_field(true));
    bytes_equal({0x00, 0x00, 0xFF, 0x04, 0xFC, 0xD4, 0x32, 0x01, 0x00, 0xF9, 0x00}, pn532::rf_field(false));
    bytes_equal({0x00, 0x00, 0xFF, 0x03, 0xFD, 0xD4, 0x52, 0x00, 0xDA, 0x00}, pn532::in_release());
}

inline void test_reader_health_frames() {
    // TxControl is 0x6304. 0x6302 is TxMode: 0.6.2 read that and called a
    // healthy reader deaf once a minute.
    TEST_ASSERT_EQUAL_HEX16(0x6304, pn532::CIU_TX_CONTROL);
    bytes_equal({0x00, 0x00, 0xFF, 0x04, 0xFC, 0xD4, 0x06, 0x63, 0x04, 0xBF, 0x00},
                pn532::read_register(pn532::CIU_TX_CONTROL));
    uint8_t v = 0;
    TEST_ASSERT_TRUE(pn532::register_value({0x07, 0x83}, v));
    TEST_ASSERT_EQUAL_HEX8(0x83, v);
    TEST_ASSERT_FALSE(pn532::register_value({0x4B, 0x00}, v));  // a poll's reply is not a register
    TEST_ASSERT_FALSE(pn532::register_value({0x07}, v));
}

// Row A1/A2: a reader one reply out of step answered every poll with the
// reply to the command before it, which read as "no tag" for ever.
inline void test_a_reply_to_another_command_is_not_an_answer() {
    TEST_ASSERT_TRUE(pn532::reply_is({0x4B, 0x00}, pn532::CMD_IN_LIST_PASSIVE_TARGET));
    TEST_ASSERT_FALSE(pn532::reply_is({0x33}, pn532::CMD_IN_LIST_PASSIVE_TARGET));
    TEST_ASSERT_TRUE(pn532::reply_is({0x33}, pn532::CMD_RF_CONFIGURATION));
    TEST_ASSERT_TRUE(pn532::reply_is({0x15}, pn532::CMD_SAM_CONFIGURATION));
    TEST_ASSERT_FALSE(pn532::reply_is({0x03, 0x32, 0x01, 0x06, 0x07}, pn532::CMD_SAM_CONFIGURATION));
    TEST_ASSERT_FALSE(pn532::reply_is({}, pn532::CMD_IN_RELEASE));
}

inline void test_every_frame_checks_itself() {
    for (const Bytes& f : {pn532::get_firmware_version(), pn532::sam_configuration(),
                           pn532::read_register(pn532::CIU_TX_CONTROL),
                           pn532::passive_activation_retries(1), pn532::in_list_passive_target(),
                           pn532::rf_field(true), pn532::rf_field(false), pn532::in_release(1)}) {
        TEST_ASSERT_EQUAL_HEX8(0, static_cast<uint8_t>(f[3] + f[4]));
        uint8_t sum = 0;
        for (size_t i = 5; i + 1 < f.size(); i++) sum += f[i];
        TEST_ASSERT_EQUAL_HEX8(0, sum);
    }
}

inline void test_ack() {
    const uint8_t ack[] = {0x00, 0x00, 0xFF, 0x00, 0xFF, 0x00};
    const uint8_t nack[] = {0x00, 0x00, 0xFF, 0xFF, 0x00, 0x00};
    TEST_ASSERT_TRUE(pn532::is_ack(ack, 6));
    TEST_ASSERT_FALSE(pn532::is_ack(nack, 6));
    TEST_ASSERT_FALSE(pn532::is_ack(ack, 5));
    Bytes data;
    TEST_ASSERT_FALSE(pn532::parse_reply(ack, 6, data));  // an ACK is not a reply
}

inline void test_firmware_version_reply() {
    // PN532 v1.6: IC 32, version 1, revision 6, support 7
    const uint8_t reply[] = {0x00, 0x00, 0xFF, 0x06, 0xFA, 0xD5, 0x03, 0x32, 0x01, 0x06, 0x07, 0xE8, 0x00};
    Bytes data;
    TEST_ASSERT_TRUE(pn532::parse_reply(reply, sizeof reply, data));
    bytes_equal({0x03, 0x32, 0x01, 0x06, 0x07}, data);
}

inline void test_a_reply_with_bytes_after_it_is_still_read() {
    // An I2C read asks for more than the frame is long; the rest is padding.
    const uint8_t reply[] = {0x00, 0x00, 0xFF, 0x06, 0xFA, 0xD5, 0x03, 0x32, 0x01,
                             0x06, 0x07, 0xE8, 0x00, 0xAA, 0xAA, 0xAA};
    Bytes data;
    TEST_ASSERT_TRUE(pn532::parse_reply(reply, sizeof reply, data));
    TEST_ASSERT_EQUAL_size_t(5, data.size());
}

inline void test_damaged_replies_are_refused() {
    const Bytes good{0x00, 0x00, 0xFF, 0x06, 0xFA, 0xD5, 0x03, 0x32, 0x01, 0x06, 0x07, 0xE8, 0x00};
    Bytes data;
    Bytes bad = good;
    bad[8] ^= 0x01;  // one data bit
    TEST_ASSERT_FALSE(pn532::parse_reply(bad.data(), bad.size(), data));
    bad = good;
    bad[4] = 0xFB;  // length checksum
    TEST_ASSERT_FALSE(pn532::parse_reply(bad.data(), bad.size(), data));
    bad = good;
    bad[2] = 0xFE;  // start code
    TEST_ASSERT_FALSE(pn532::parse_reply(bad.data(), bad.size(), data));
    bad = good;
    bad[5] = 0xD4;  // our own direction byte: an echo, not a reply
    bad[11] = 0xE9;
    TEST_ASSERT_FALSE(pn532::parse_reply(bad.data(), bad.size(), data));
    TEST_ASSERT_FALSE(pn532::parse_reply(good.data(), 9, data));  // cut short
    TEST_ASSERT_TRUE(data.empty());
}

// Wrap reply data in a frame, as the reader would.
inline Bytes reply_frame(const Bytes& data) {
    const uint8_t len = static_cast<uint8_t>(data.size() + 1);
    Bytes f{0x00, 0x00, 0xFF, len, static_cast<uint8_t>(~len + 1), 0xD5};
    uint8_t sum = 0xD5;
    for (uint8_t b : data) {
        f.push_back(b);
        sum += b;
    }
    f.push_back(static_cast<uint8_t>(~sum + 1));
    f.push_back(0x00);
    return f;
}

inline void test_a_seven_byte_tag() {
    // NTAG21x: SENS_RES 00 44, SEL_RES 00, seven-byte UID
    const Bytes frame = reply_frame({0x4B, 0x01, 0x01, 0x00, 0x44, 0x00, 0x07,
                                     0x04, 0xA1, 0xB2, 0xC3, 0xD4, 0xE5, 0xF6});
    Bytes data;
    TEST_ASSERT_TRUE(pn532::parse_reply(frame.data(), frame.size(), data));
    pn532::Tag tag;
    TEST_ASSERT_TRUE(pn532::parse_target(data, tag));
    TEST_ASSERT_EQUAL_UINT8(7, tag.uid_len);
    char hex[21];
    pn532::uid_hex(tag, hex);
    TEST_ASSERT_EQUAL_STRING("04a1b2c3d4e5f6", hex);
}

inline void test_a_four_byte_tag() {
    // MIFARE Classic 1K: SENS_RES 00 04, SEL_RES 08, four-byte UID
    pn532::Tag tag;
    TEST_ASSERT_TRUE(pn532::parse_target({0x4B, 0x01, 0x01, 0x00, 0x04, 0x08, 0x04, 0xDE, 0xAD, 0xBE, 0xEF}, tag));
    char hex[21];
    pn532::uid_hex(tag, hex);
    TEST_ASSERT_EQUAL_STRING("deadbeef", hex);
}

inline void test_no_tag_and_nonsense() {
    pn532::Tag tag;
    TEST_ASSERT_FALSE(pn532::parse_target({0x4B, 0x00}, tag));                       // none found
    TEST_ASSERT_FALSE(pn532::parse_target({0x03, 0x32, 0x01, 0x06, 0x07}, tag));     // another reply
    TEST_ASSERT_FALSE(pn532::parse_target({0x4B, 0x01, 0x01, 0x00, 0x44, 0x00, 0x07, 0x04}, tag));  // cut short
    TEST_ASSERT_FALSE(pn532::parse_target({0x4B, 0x01, 0x01, 0x00, 0x44, 0x00, 0x0B, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11}, tag));
    TEST_ASSERT_FALSE(pn532::parse_target({}, tag));
}

inline pn532::Tag tag_of(std::initializer_list<uint8_t> uid) {
    pn532::Tag t;
    for (uint8_t b : uid) t.uid[t.uid_len++] = b;
    return t;
}

inline void test_presence_arrives_once_and_leaves_once() {
    using Event = pn532::Presence::Event;
    pn532::Presence p;
    const pn532::Tag a = tag_of({4, 1, 2, 3, 4, 5, 6}), none;
    TEST_ASSERT_TRUE(p.poll(true, a, 0) == Event::None);      // once is not believed
    TEST_ASSERT_TRUE(p.poll(true, a, 250) == Event::Arrived);
    for (uint32_t t = 500; t < 10000; t += 250) TEST_ASSERT_TRUE(p.poll(true, a, t) == Event::None);
    TEST_ASSERT_TRUE(p.present());
    TEST_ASSERT_TRUE(p.poll(false, none, 10000) == Event::None);   // one miss is not leaving
    TEST_ASSERT_TRUE(p.poll(true, a, 10250) == Event::None);
    TEST_ASSERT_TRUE(p.poll(false, none, 10500) == Event::None);
    TEST_ASSERT_TRUE(p.poll(false, none, 11000) == Event::None);
    TEST_ASSERT_TRUE(p.poll(false, none, 11750) == Event::Left);   // 1.5 s since last seen
    TEST_ASSERT_FALSE(p.present());
    TEST_ASSERT_TRUE(p.poll(false, none, 12000) == Event::None);
}

inline void test_presence_one_jar_swapped_for_another() {
    using Event = pn532::Presence::Event;
    pn532::Presence p;
    const pn532::Tag a = tag_of({4, 1, 2, 3, 4, 5, 6}), b = tag_of({4, 9, 9, 9, 9, 9, 9});
    p.poll(true, a, 0);
    TEST_ASSERT_TRUE(p.poll(true, a, 250) == Event::Arrived);
    TEST_ASSERT_TRUE(p.poll(true, b, 500) == Event::None);
    TEST_ASSERT_TRUE(p.poll(true, b, 750) == Event::Left);     // a goes
    TEST_ASSERT_TRUE(p.poll(true, b, 1000) == Event::None);
    TEST_ASSERT_TRUE(p.poll(true, b, 1250) == Event::Arrived); // b comes
    TEST_ASSERT_TRUE(p.tag() == b);
}

inline void test_presence_a_single_misread_is_ignored() {
    using Event = pn532::Presence::Event;
    pn532::Presence p;
    const pn532::Tag a = tag_of({4, 1, 2, 3, 4, 5, 6}), garbage = tag_of({0xFF, 0x00, 0x13, 0x37});
    p.poll(true, a, 0);
    p.poll(true, a, 250);
    TEST_ASSERT_TRUE(p.poll(true, garbage, 500) == Event::None);
    TEST_ASSERT_TRUE(p.poll(true, a, 750) == Event::None);
    TEST_ASSERT_TRUE(p.present() && p.tag() == a);
}

inline void test_presence_survives_the_millis_rollover() {
    using Event = pn532::Presence::Event;
    pn532::Presence p;
    const pn532::Tag a = tag_of({4, 1, 2, 3, 4, 5, 6}), none;
    p.poll(true, a, 0xFFFFFE00);
    TEST_ASSERT_TRUE(p.poll(true, a, 0xFFFFFF00) == Event::Arrived);
    TEST_ASSERT_TRUE(p.poll(false, none, 0x00000100) == Event::None);   // 512 ms later
    TEST_ASSERT_TRUE(p.poll(false, none, 0x00000600) == Event::Left);
}

inline void test_two_tags_in_one_reply() {
    // A jar's NTAG and an ingredient's, on the reader together.
    const Bytes data{0x4B, 0x02,
                     0x01, 0x00, 0x44, 0x00, 0x07, 0x04, 0xA1, 0xB2, 0xC3, 0xD4, 0xE5, 0xF6,
                     0x02, 0x00, 0x04, 0x08, 0x04, 0xDE, 0xAD, 0xBE, 0xEF};
    pn532::Tag tags[2];
    TEST_ASSERT_EQUAL_INT(2, pn532::parse_targets(data, tags, 2));
    char hex[21];
    pn532::uid_hex(tags[0], hex);
    TEST_ASSERT_EQUAL_STRING("04a1b2c3d4e5f6", hex);
    pn532::uid_hex(tags[1], hex);
    TEST_ASSERT_EQUAL_STRING("deadbeef", hex);
    TEST_ASSERT_EQUAL_INT(1, pn532::parse_targets(data, tags, 1));
    TEST_ASSERT_EQUAL_INT(0, pn532::parse_targets({0x4B, 0x00}, tags, 2));
    bytes_equal({0x00, 0x00, 0xFF, 0x04, 0xFC, 0xD4, 0x4A, 0x02, 0x00, 0xE0, 0x00},
                pn532::in_list_passive_target(2));
}

inline void test_a_card_with_an_ats_does_not_hide_the_tag_after_it() {
    // SEL_RES 0x20: ISO 14443-4, so five bytes of ATS follow its UID.
    const Bytes data{0x4B, 0x02,
                     0x01, 0x03, 0x44, 0x20, 0x07, 0x04, 1, 2, 3, 4, 5, 6, 0x05, 0x75, 0x77, 0x81, 0x02,
                     0x02, 0x00, 0x44, 0x00, 0x07, 0x04, 9, 9, 9, 9, 9, 9};
    pn532::Tag tags[2];
    TEST_ASSERT_EQUAL_INT(2, pn532::parse_targets(data, tags, 2));
    TEST_ASSERT_TRUE(tags[1] == tag_of({4, 9, 9, 9, 9, 9, 9}));
}

inline int count(const pn532::PresenceSet::Change* c, int n, pn532::Presence::Event kind) {
    int k = 0;
    for (int i = 0; i < n; i++) k += c[i].kind == kind;
    return k;
}

inline void test_an_ingredient_tapped_while_a_jar_sits_on_the_reader() {
    using Event = pn532::Presence::Event;
    pn532::PresenceSet set;
    pn532::PresenceSet::Change ch[4];
    const pn532::Tag jar = tag_of({4, 1, 2, 3, 4, 5, 6}), flour = tag_of({4, 9, 9, 9, 9, 9, 9});
    pn532::Tag both[2] = {jar, flour}, here[2];
    TEST_ASSERT_EQUAL_INT(0, set.poll(&jar, 1, 0, ch));
    TEST_ASSERT_EQUAL_INT(1, set.poll(&jar, 1, 250, ch));
    TEST_ASSERT_TRUE(ch[0].kind == Event::Arrived && ch[0].tag == jar);
    // the flour bag is tapped for a second
    TEST_ASSERT_EQUAL_INT(0, set.poll(both, 2, 500, ch));
    TEST_ASSERT_EQUAL_INT(1, set.poll(both, 2, 750, ch));
    TEST_ASSERT_TRUE(ch[0].kind == Event::Arrived && ch[0].tag == flour);
    TEST_ASSERT_EQUAL_INT(2, set.present(here));
    // and taken away; the jar never left
    int left = 0;
    for (uint32_t t = 1000; t <= 2500; t += 250) {
        const int n = set.poll(&jar, 1, t, ch);
        left += count(ch, n, Event::Left);
        TEST_ASSERT_EQUAL_INT(0, count(ch, n, Event::Arrived));
    }
    TEST_ASSERT_EQUAL_INT(1, left);
    TEST_ASSERT_EQUAL_INT(1, set.present(here));
    TEST_ASSERT_TRUE(here[0] == jar);
    // tapped again: it arrives again
    set.poll(both, 2, 2750, ch);
    TEST_ASSERT_EQUAL_INT(1, set.poll(both, 2, 3000, ch));
    TEST_ASSERT_TRUE(ch[0].tag == flour);
}

inline void test_a_misread_does_not_use_up_a_place() {
    pn532::PresenceSet set;
    pn532::PresenceSet::Change ch[4];
    const pn532::Tag a = tag_of({4, 1, 2, 3, 4, 5, 6}), b = tag_of({4, 9, 9, 9, 9, 9, 9});
    const pn532::Tag junk1 = tag_of({1, 1, 1, 1}), junk2 = tag_of({2, 2, 2, 2});
    set.poll(&junk1, 1, 0, ch);
    set.poll(nullptr, 0, 250, ch);
    set.poll(&junk2, 1, 500, ch);
    set.poll(nullptr, 0, 750, ch);
    pn532::Tag both[2] = {a, b}, here[2];
    set.poll(both, 2, 1000, ch);
    TEST_ASSERT_EQUAL_INT(2, set.poll(both, 2, 1250, ch));
    TEST_ASSERT_EQUAL_INT(2, set.present(here));
}

inline void run_all() {
    RUN_TEST(test_two_tags_in_one_reply);
    RUN_TEST(test_a_card_with_an_ats_does_not_hide_the_tag_after_it);
    RUN_TEST(test_an_ingredient_tapped_while_a_jar_sits_on_the_reader);
    RUN_TEST(test_a_misread_does_not_use_up_a_place);
    RUN_TEST(test_command_frames);
    RUN_TEST(test_reader_health_frames);
    RUN_TEST(test_a_reply_to_another_command_is_not_an_answer);
    RUN_TEST(test_every_frame_checks_itself);
    RUN_TEST(test_ack);
    RUN_TEST(test_firmware_version_reply);
    RUN_TEST(test_a_reply_with_bytes_after_it_is_still_read);
    RUN_TEST(test_damaged_replies_are_refused);
    RUN_TEST(test_a_seven_byte_tag);
    RUN_TEST(test_a_four_byte_tag);
    RUN_TEST(test_no_tag_and_nonsense);
    RUN_TEST(test_presence_arrives_once_and_leaves_once);
    RUN_TEST(test_presence_one_jar_swapped_for_another);
    RUN_TEST(test_presence_a_single_misread_is_ignored);
    RUN_TEST(test_presence_survives_the_millis_rollover);
}

}  // namespace pn532_tests
