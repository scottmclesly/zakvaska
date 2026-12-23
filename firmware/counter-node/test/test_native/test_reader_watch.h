// The reader's watch: docs/feed-flow.md, table A, rows A5, A6 and A11. One
// test a row. The rows that need the chip itself (A1 to A4, A7 to A10) are
// the state machine in src/nfc.cpp, walked on the real reader.
#pragma once

#include <unity.h>

#include "pn532.h"

namespace reader_watch_tests {

using pn532::PowerCut;
using pn532::ReaderWatch;

// A5: never on a timer. 0.6.4 set the reader up again once a minute, and
// it froze within the hour; an idle reader is left alone, however long.
inline void test_A5_not_set_up_again_on_a_timer() {
    ReaderWatch w;
    w.set_up(1000);
    TEST_ASSERT_FALSE(w.round(false, 1000 + 60000));
    TEST_ASSERT_FALSE(w.round(false, 1000 + 24u * 3600 * 1000));
    TEST_ASSERT_EQUAL_UINT32(0, w.nudges);
}

// A5: nor with a tag on it, however long it sits there.
inline void test_A5_not_while_a_tag_is_on_it() {
    ReaderWatch w;
    w.set_up(0);
    TEST_ASSERT_FALSE(w.round(true, 600000));
}

// A6: something put on the scale and no tag read: set up at once, once.
inline void test_A6_a_jar_on_the_scale_and_no_tag() {
    ReaderWatch w;
    w.set_up(0);
    w.weight(0, true, 100);
    w.weight(9150, false, 1000);  // still moving: not yet put down
    TEST_ASSERT_FALSE(w.round(false, 1200));
    w.weight(9150, true, 2000);
    TEST_ASSERT_FALSE(w.round(false, 2000 + ReaderWatch::NUDGE_AFTER_MS - 1));
    TEST_ASSERT_TRUE(w.round(false, 2000 + ReaderWatch::NUDGE_AFTER_MS));
    TEST_ASSERT_EQUAL_UINT32(1, w.nudges);
    w.set_up(3600);
    // The same jar still sitting there is not put on again.
    w.weight(9150, true, 5000);
    TEST_ASSERT_FALSE(w.round(false, 9000));
    TEST_ASSERT_EQUAL_UINT32(1, w.nudges);
    // Lifted off and put back: once more.
    w.weight(0, true, 10000);
    w.weight(9150, true, 11000);
    TEST_ASSERT_TRUE(w.round(false, 11000 + ReaderWatch::NUDGE_AFTER_MS));
    TEST_ASSERT_EQUAL_UINT32(2, w.nudges);
}

// A6: a tag read in time means there is nothing to put right.
inline void test_A6_not_when_the_tag_was_read() {
    ReaderWatch w;
    w.set_up(0);
    w.weight(0, true, 0);
    w.weight(9150, true, 1000);
    TEST_ASSERT_FALSE(w.round(true, 1500));
    TEST_ASSERT_FALSE(w.round(false, 4000));  // the fob swung away afterwards: not a nudge
    TEST_ASSERT_EQUAL_UINT32(0, w.nudges);
}

// A6: a spoon or a tap is not a jar.
inline void test_A6_a_light_weight_is_not_a_jar() {
    ReaderWatch w;
    w.set_up(0);
    w.weight(0, true, 0);
    w.weight(600, true, 1000);  // 60 g
    TEST_ASSERT_FALSE(w.round(false, 5000));
}

// A6: a tag read only after the nudge is a cure, and is counted.
inline void test_A6_a_tag_read_after_the_nudge_is_a_cure() {
    ReaderWatch w;
    w.set_up(0);
    w.weight(0, true, 0);
    w.weight(9150, true, 1000);
    TEST_ASSERT_TRUE(w.round(false, 2600));
    w.tag_arrived(3400);
    TEST_ASSERT_EQUAL_UINT32(1, w.cures);
    w.tag_arrived(3500);  // counted once
    TEST_ASSERT_EQUAL_UINT32(1, w.cures);
}

// A6: a tag put on much later was simply put on later.
inline void test_A6_a_late_tag_is_not_a_cure() {
    ReaderWatch w;
    w.set_up(0);
    w.weight(0, true, 0);
    w.weight(9150, true, 1000);
    TEST_ASSERT_TRUE(w.round(false, 2600));
    w.tag_arrived(2600 + ReaderWatch::CURE_MS + 1);
    TEST_ASSERT_EQUAL_UINT32(0, w.cures);
}

// A11: a lost reader's supply is cut for two seconds and it is not spoken
// to until half a second after it is back.
inline void test_A11_a_lost_reader_has_its_supply_cut() {
    PowerCut power;
    TEST_ASSERT_TRUE(power.on(1000));
    TEST_ASSERT_FALSE(power.restored(1000));  // nothing was cut: nothing came back
    const uint32_t again = power.begin(10000);
    TEST_ASSERT_EQUAL_UINT32(10000 + PowerCut::OFF_MS + PowerCut::SETTLE_MS, again);
    TEST_ASSERT_EQUAL_UINT32(1, power.cuts);
    TEST_ASSERT_FALSE(power.on(10000));
    TEST_ASSERT_FALSE(power.on(10000 + PowerCut::OFF_MS - 1));
    TEST_ASSERT_FALSE(power.restored(10000 + PowerCut::OFF_MS - 1));
    TEST_ASSERT_TRUE(power.restored(10000 + PowerCut::OFF_MS));  // back on: said once
    TEST_ASSERT_FALSE(power.restored(10000 + PowerCut::OFF_MS + 1));
    TEST_ASSERT_TRUE(power.on(10000 + PowerCut::OFF_MS + 1));
}

// A11: lost again while the supply is still off is the same cut, not a
// longer one; lost again later is another.
inline void test_A11_one_cut_at_a_time() {
    PowerCut power;
    const uint32_t first = power.begin(5000);
    TEST_ASSERT_EQUAL_UINT32(first, power.begin(5500));
    TEST_ASSERT_EQUAL_UINT32(1, power.cuts);
    TEST_ASSERT_TRUE(power.restored(5000 + PowerCut::OFF_MS));
    power.begin(20000);
    TEST_ASSERT_EQUAL_UINT32(2, power.cuts);
    TEST_ASSERT_FALSE(power.on(20001));
}

// A11: the clock wrapping (every 49 days) does not leave the supply off.
inline void test_A11_the_clock_wrapping_does_not_leave_it_off() {
    PowerCut power;
    const uint32_t near_wrap = 0xFFFFFF00u;
    power.begin(near_wrap);
    TEST_ASSERT_FALSE(power.on(near_wrap + 100));
    TEST_ASSERT_TRUE(power.on(near_wrap + PowerCut::OFF_MS));  // past zero
}

inline void run_all() {
    RUN_TEST(test_A5_not_set_up_again_on_a_timer);
    RUN_TEST(test_A5_not_while_a_tag_is_on_it);
    RUN_TEST(test_A6_a_jar_on_the_scale_and_no_tag);
    RUN_TEST(test_A6_not_when_the_tag_was_read);
    RUN_TEST(test_A6_a_light_weight_is_not_a_jar);
    RUN_TEST(test_A6_a_tag_read_after_the_nudge_is_a_cure);
    RUN_TEST(test_A6_a_late_tag_is_not_a_cure);
    RUN_TEST(test_A11_a_lost_reader_has_its_supply_cut);
    RUN_TEST(test_A11_one_cut_at_a_time);
    RUN_TEST(test_A11_the_clock_wrapping_does_not_leave_it_off);
}

}  // namespace reader_watch_tests
