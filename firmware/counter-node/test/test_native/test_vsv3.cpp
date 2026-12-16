// Host tests for the protocol library: pio test -e native
//
// Key material is the test vector published by Chreece/HA-Vesync-BT
// (tests/test_protocol_vectors.py): its MAC, prime, base, private and device
// public value, and the K1 they give. The session IV is 00..0f. The frames
// below were built from those by tools/scale-re/scale_vsv3.py, the Python
// client that was checked against the real scale; the weight payloads inside
// them are ones the real scale sent.
#include <unity.h>

#include <cstdio>
#include <cstring>
#include <string>

#include "test_hostline.h"
#include "test_nodeproto.h"
#include "test_pn532.h"
#include "test_reader_watch.h"
#include "test_station_extras.h"
#include "vsv3.h"

using namespace vsv3;

static Bytes hex(const char* s) {
    Bytes out;
    unsigned v;
    int n;
    while (sscanf(s, " %2x%n", &v, &n) == 1) {
        out.push_back(static_cast<uint8_t>(v));
        s += n;
    }
    return out;
}

static void assert_bytes(const char* expected, const Bytes& got) {
    const Bytes want = hex(expected);
    TEST_ASSERT_EQUAL_size_t(want.size(), got.size());
    TEST_ASSERT_EQUAL_HEX8_ARRAY(want.data(), got.data(), want.size());
}

static const Bytes MAC = hex("05 e0 15 08 ea ce");  // CE:EA:08:15:E0:05 reversed
static const DhParams DH = {44071, 29, 13};
static const Bytes IV = hex("00 01 02 03 04 05 06 07 08 09 0a 0b 0c 0d 0e 0f");
static const char* K1 = "ca e4 0b b1 e8 cf bb e9 17 41 96 c1 15 73 e0 10";

static const char* TX_4201 = "a5 23 00 16 00 0e 01 01 42 00 00 43 6a a1 6a d0 06 05 e0 15 08 ea ce 27 ac 1d 10 87";
static const char* RX_4201 = "a5 13 00 0f 00 14 01 01 42 00 00 00 06 05 e0 15 08 ea ce b8 68";
static const char* TX_4202 =
    "a5 23 01 25 00 c4 01 02 42 00 01 ac 5a e2 b4 74 4f b0 d8 47 51 bf f3 d3 d7 82 9b "
    "37 76 3f 2a 95 6e 34 4c 7a 0a 1f 1c b9 b3 8b c0";
static const char* RX_4202 = "a5 13 01 15 00 cc 01 02 42 00 01 38 33 6c 02 37 15 a9 90 b6 20 9e 54 d8 7d ec b8";
static const char* RX_518G = "a5 03 04 15 00 01 01 87 a1 00 01 ae 73 b6 aa a4 93 28 89 c2 7d 09 02 79 a5 04 3e";
static const char* RX_NEG_518G = "a5 03 05 15 00 61 01 87 a1 00 01 98 7f bc 83 bf 20 2b 75 28 74 d0 5f 1a ea eb 23";
static const char* RX_5G = "a5 03 03 15 00 51 01 87 a1 00 01 a2 30 16 4b a8 59 4f cd 57 38 91 e8 74 80 19 5f";
static const char* RX_NEG_18OZ = "a5 03 02 15 00 14 01 87 a1 00 01 79 36 07 d6 c8 b6 63 fc 88 0d 17 d5 e9 95 77 23";
static const char* RX_519G_MOVING = "a5 03 06 15 00 f8 01 87 a1 00 01 f3 36 e4 6d 7c 2a a5 98 f9 3c 76 4c 21 d0 8f 46";
static const char* RX_TARE = "a5 03 07 15 00 5c 01 86 a1 00 01 ce 52 db f1 72 c8 ab 04 f3 b7 c2 18 7e 51 f8 96";
static const char* RX_UNIT_G = "a5 03 09 15 00 3b 01 82 a1 00 01 f7 08 66 2e ae c7 b7 98 04 93 37 00 35 f0 ad e2";
static const char* TX_SET_G = "a5 23 02 15 00 24 01 80 a1 00 01 f7 08 66 2e ae c7 b7 98 04 93 37 00 35 f0 ad e2";
static const char* TX_TARE = "a5 23 03 05 00 07 01 85 a1 00 01";

void setUp() {}
void tearDown() {}

static Frame parsed(const char* raw) {
    Frame f;
    TEST_ASSERT_TRUE(parse_frame(hex(raw), f));
    return f;
}

// A session taken through the whole handshake.
static Session ready_session() {
    Session s;
    Bytes out;
    s.start(MAC.data(), DH, IV.data(), 0x6aa16a43, 0xd0);
    TEST_ASSERT_TRUE(s.handle(parsed(RX_4201), out) == Session::Result::SendBind);
    TEST_ASSERT_TRUE(s.handle(parsed(RX_4202), out) == Session::Result::Ready);
    return s;
}

static Measurement weight_from(Session& s, const char* raw) {
    Bytes plain;
    TEST_ASSERT_TRUE(s.handle(parsed(raw), plain) == Session::Result::Payload);
    Measurement m;
    TEST_ASSERT_TRUE(decode_measurement(plain, m));
    return m;
}

// ------------------------------------------------------------ key derivation
void test_dh_and_k1_match_the_published_vector() {
    TEST_ASSERT_EQUAL_UINT32(34576, modpow(29, 13, 44071));  // our public value
    TEST_ASSERT_EQUAL_UINT32(8304, modpow(26808, 13, 44071));  // the shared secret
    uint8_t k1[16];
    derive_k1(8304, MAC.data(), k1);
    assert_bytes(K1, Bytes(k1, k1 + 16));
}

void test_k1_from_this_scale() {
    // A second, independent check: a session recorded from the real scale, with
    // its MAC left out. SHA-256 input was "4494," + the MAC, so only the
    // arithmetic is checked here.
    TEST_ASSERT_EQUAL_UINT32(14861, modpow(27, 11, 45821));
    TEST_ASSERT_EQUAL_UINT32(4494, modpow(41253, 11, 45821));
}

void test_sha256_and_aes_primitives() {
    uint8_t digest[32];
    sha256(reinterpret_cast<const uint8_t*>("abc"), 3, digest);
    assert_bytes("ba 78 16 bf 8f 01 cf ea 41 41 40 de 5d ae 22 23 b0 03 61 a3 96 17 7a 9c b4 10 ff 61 f2 00 15 ad",
                 Bytes(digest, digest + 32));
    // NIST SP 800-38A F.2.1, first block
    const Bytes key = hex("2b 7e 15 16 28 ae d2 a6 ab f7 15 88 09 cf 4f 3c");
    const Bytes plain = hex("6b c1 be e2 2e 40 9f 96 e9 3d 7e 11 73 93 17 2a");
    uint8_t out[16];
    TEST_ASSERT_TRUE(aes128_cbc(true, key.data(), IV.data(), plain.data(), 16, out));
    assert_bytes("76 49 ab ac 81 19 b2 46 ce e9 8e 9b 12 e9 19 7d", Bytes(out, out + 16));
}

void test_the_boot_self_test_passes() { TEST_ASSERT_TRUE(self_test()); }

void test_random_dh_stays_in_range() {
    static uint32_t state;
    state = 12345;
    auto rng = []() -> uint32_t { return state = state * 1664525u + 1013904223u; };
    for (int i = 0; i < 500; i++) {
        const DhParams dh = random_dh(rng);
        TEST_ASSERT_TRUE(dh.prime >= 40000 && dh.prime <= 46340 && is_prime(dh.prime));
        TEST_ASSERT_TRUE(dh.base >= 10 && dh.base <= 100);
        TEST_ASSERT_TRUE(dh.priv >= 5 && dh.priv <= 20);
        // base^priv mod prime must fit the two bytes it is sent in
        TEST_ASSERT_TRUE(modpow(dh.base, dh.priv, dh.prime) < 65536);
    }
}

// ------------------------------------------------------------ frames
void test_build_4201_matches_the_published_frame() {
    Session s;
    assert_bytes(TX_4201, s.start(MAC.data(), DH, IV.data(), 0x6aa16a43, 0xd0));
}

void test_parse_rejects_damage() {
    Frame f;
    Bytes raw = hex(RX_518G);
    TEST_ASSERT_TRUE(parse_frame(raw, f));
    TEST_ASSERT_EQUAL_HEX16(CMD_MEASUREMENT, f.command);
    TEST_ASSERT_EQUAL_UINT8(4, f.seq);
    TEST_ASSERT_FALSE(f.is_reply());
    raw[14] ^= 1;  // checksum no longer holds
    TEST_ASSERT_FALSE(parse_frame(raw, f));
    raw = hex(RX_518G);
    raw.pop_back();  // length disagrees
    TEST_ASSERT_FALSE(parse_frame(raw, f));
    raw = hex(RX_518G);
    raw[0] = 0xA4;
    TEST_ASSERT_FALSE(parse_frame(raw, f));
}

void test_assembler_joins_20_byte_notifications() {
    // The scale sends a 27-byte weight frame as 20 bytes, then 7.
    const Bytes a = hex(RX_518G), b = hex(RX_TARE);
    Assembler as;
    Bytes raw;
    as.push(a.data(), 20);
    TEST_ASSERT_FALSE(as.pop(raw));
    as.push(a.data() + 20, 7);
    TEST_ASSERT_TRUE(as.pop(raw));
    TEST_ASSERT_TRUE(raw == a);
    TEST_ASSERT_FALSE(as.pop(raw));
    // Two frames in one push, with junk in front.
    Bytes both = hex("00 13 37");
    both.insert(both.end(), a.begin(), a.end());
    both.insert(both.end(), b.begin(), b.end());
    as.push(both.data(), both.size());
    TEST_ASSERT_TRUE(as.pop(raw));
    TEST_ASSERT_TRUE(raw == a);
    TEST_ASSERT_TRUE(as.pop(raw));
    TEST_ASSERT_TRUE(raw == b);
    TEST_ASSERT_FALSE(as.pop(raw));
}

void test_assembler_recovers_from_a_stray_header_byte() {
    // 0xA5 followed by an impossible length must not swallow the real frame.
    Bytes data = hex("a5 00 00 ff ff 00");
    const Bytes a = hex(RX_5G);
    data.insert(data.end(), a.begin(), a.end());
    Assembler as;
    Bytes raw;
    as.push(data.data(), data.size());
    TEST_ASSERT_TRUE(as.pop(raw));
    TEST_ASSERT_TRUE(raw == a);
}

// ------------------------------------------------------------ handshake
void test_handshake_produces_the_bind_frame() {
    Session s;
    Bytes out;
    s.start(MAC.data(), DH, IV.data(), 0x6aa16a43, 0xd0);
    TEST_ASSERT_TRUE(s.state() == Session::State::AwaitKey);
    TEST_ASSERT_TRUE(s.handle(parsed(RX_4201), out) == Session::Result::SendBind);
    assert_bytes(TX_4202, out);
    assert_bytes(K1, Bytes(s.k1(), s.k1() + 16));
    TEST_ASSERT_TRUE(s.handle(parsed(RX_4202), out) == Session::Result::Ready);
    TEST_ASSERT_TRUE(s.state() == Session::State::Ready);
}

void test_handshake_fails_on_another_scales_mac() {
    Session s;
    Bytes out;
    s.start(MAC.data(), DH, IV.data(), 0, 0);
    Bytes reply = hex("00 06 05 e0 15 08 ea cf b8 68");  // last MAC byte differs
    TEST_ASSERT_TRUE(s.handle(parsed(RX_4201), out) == Session::Result::SendBind);  // sanity: the good one passes
    Session t;
    t.start(MAC.data(), DH, IV.data(), 0, 0);
    Frame bad;
    TEST_ASSERT_TRUE(parse_frame(build_frame(CMD_KEY, 0, reply, 0, 0x13), bad));
    TEST_ASSERT_TRUE(t.handle(bad, out) == Session::Result::Failed);
    TEST_ASSERT_TRUE(t.state() == Session::State::Failed);
}

void test_handshake_fails_on_a_refused_status() {
    Session s;
    Bytes out;
    s.start(MAC.data(), DH, IV.data(), 0, 0);
    Frame refused;
    TEST_ASSERT_TRUE(parse_frame(build_frame(CMD_KEY, 0, hex("01 06 05 e0 15 08 ea ce b8 68"), 0, 0x13), refused));
    TEST_ASSERT_TRUE(s.handle(refused, out) == Session::Result::Failed);
}

void test_nothing_is_decoded_before_the_handshake() {
    Session s;
    Bytes out;
    TEST_ASSERT_TRUE(s.handle(parsed(RX_518G), out) == Session::Result::Ignored);
    TEST_ASSERT_TRUE(s.command(CMD_TARE).empty());
}

void test_a_frame_under_another_key_is_ignored() {
    Session s = ready_session();
    Bytes garbage = hex(RX_518G);
    garbage[12] ^= 0x55;
    uint8_t sum = 0;
    garbage[5] = 0;
    for (uint8_t b : garbage) sum += b;
    garbage[5] = 0xFF - sum;
    Frame f;
    TEST_ASSERT_TRUE(parse_frame(garbage, f));
    Bytes out;
    TEST_ASSERT_TRUE(s.handle(f, out) == Session::Result::Ignored);
}

// ------------------------------------------------------------ decoding
void test_decode_grams() {
    Session s = ready_session();
    Measurement m = weight_from(s, RX_518G);
    TEST_ASSERT_TRUE(m.grams() && m.stable && !m.negative);
    TEST_ASSERT_EQUAL_INT32(5180, m.decigrams());
    m = weight_from(s, RX_5G);
    TEST_ASSERT_EQUAL_INT32(50, m.decigrams());
    m = weight_from(s, RX_519G_MOVING);
    TEST_ASSERT_EQUAL_INT32(5190, m.decigrams());
    TEST_ASSERT_FALSE(m.stable);
}

void test_decode_negative_is_a_sign_byte() {
    Session s = ready_session();
    const Measurement m = weight_from(s, RX_NEG_518G);
    TEST_ASSERT_TRUE(m.negative && m.grams() && m.stable);
    TEST_ASSERT_EQUAL_UINT32(5180, m.raw);
    TEST_ASSERT_EQUAL_INT32(-5180, m.decigrams());
}

void test_decode_ounces_is_not_grams() {
    Session s = ready_session();
    const Measurement m = weight_from(s, RX_NEG_18OZ);
    TEST_ASSERT_FALSE(m.grams());
    TEST_ASSERT_EQUAL_HEX16(UNIT_OZ, m.unit);
    TEST_ASSERT_EQUAL_UINT32(1820, m.raw);  // hundredths of an ounce
}

void test_decode_needs_seven_bytes() {
    Measurement m;
    TEST_ASSERT_FALSE(decode_measurement(hex("00 3c 14 00 02 00"), m));
    TEST_ASSERT_TRUE(decode_measurement(hex("00 ff ff 01 02 00 01"), m));
    TEST_ASSERT_EQUAL_UINT32(0x01ffff, m.raw);  // three bytes of magnitude
}

void test_reports_and_commands() {
    Session s = ready_session();
    Bytes out;
    Frame f = parsed(RX_TARE);
    TEST_ASSERT_EQUAL_HEX16(CMD_TARE_REPORT, f.command);
    TEST_ASSERT_TRUE(s.handle(f, out) == Session::Result::Payload);
    assert_bytes("01", out);
    TEST_ASSERT_TRUE(s.handle(parsed(RX_UNIT_G), out) == Session::Result::Payload);
    assert_bytes("02 00", out);
    // Sequence continues from the handshake: 0 and 1 are used, so 2, then 3.
    assert_bytes(TX_SET_G, s.command(CMD_SET_UNIT, hex("02 00")));
    assert_bytes(TX_TARE, s.command(CMD_TARE));  // an empty payload is sent empty
}

// ------------------------------------------------------------ event filter
static Measurement grams(int32_t dg, bool stable) {
    Measurement m;
    m.negative = dg < 0;
    m.raw = dg < 0 ? -dg : dg;
    m.unit = UNIT_GRAMS;
    m.stable = stable;
    return m;
}

// Feed the same reading every 90 ms, as the scale does. Returns how many events.
static int run(WeightFilter& f, uint32_t& t, int32_t dg, bool stable, uint32_t for_ms, int32_t* last = nullptr) {
    int events = 0;
    for (uint32_t steps = for_ms / 90; steps > 0; steps--, t += 90) {  // t may wrap
        int32_t got;
        if (f.feed(grams(dg, stable), t, got)) {
            events++;
            if (last) *last = got;
        }
    }
    return events;
}

void test_filter_reports_a_settled_weight_once() {
    WeightFilter f;
    uint32_t t = 1000;
    int32_t got = 0;
    TEST_ASSERT_EQUAL_INT(0, run(f, t, 1200, false, 900));  // climbing
    TEST_ASSERT_EQUAL_INT(0, run(f, t, 5180, false, 800));  // arrived, not yet stable
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 5180, true, 30000, &got));
    TEST_ASSERT_EQUAL_INT32(5180, got);
}

void test_filter_ignores_a_brief_flicker() {
    // Seen on the real scale: 519 g for seconds, 518 g for 0.3 s, 519 g again,
    // all with the stable flag set.
    WeightFilter f;
    uint32_t t = 0;
    int32_t got = 0;
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 5190, true, 7000, &got));
    TEST_ASSERT_EQUAL_INT(0, run(f, t, 5180, true, 270));
    TEST_ASSERT_EQUAL_INT(0, run(f, t, 5190, true, 3000));
    TEST_ASSERT_EQUAL_INT32(5190, got);
}

void test_filter_reports_each_change_and_the_return_to_it() {
    WeightFilter f;
    uint32_t t = 0;
    int32_t got = 0;
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 50, true, 2000, &got));  // nickel on
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 0, true, 2000, &got));   // off
    TEST_ASSERT_EQUAL_INT32(0, got);
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 50, true, 2000, &got));  // on again
    TEST_ASSERT_EQUAL_INT(1, run(f, t, -5180, true, 2000, &got));
    TEST_ASSERT_EQUAL_INT32(-5180, got);
}

void test_filter_settles_an_empty_zero_without_the_flag() {
    // An empty platform can sit at 0.0 with the stable flag clear.
    WeightFilter f;
    uint32_t t = 0;
    int32_t got = -1;
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 50, true, 2000));
    TEST_ASSERT_EQUAL_INT(0, run(f, t, 0, false, 1200));
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 0, false, 3000, &got));
    TEST_ASSERT_EQUAL_INT32(0, got);
}

void test_filter_never_reports_an_unsettled_weight() {
    WeightFilter f;
    uint32_t t = 0;
    TEST_ASSERT_EQUAL_INT(0, run(f, t, 5180, false, 60000));
}

void test_filter_survives_the_millis_rollover() {
    WeightFilter f;
    uint32_t t = 0xFFFFFF00;  // 256 ms before wrapping
    int32_t got = 0;
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 5180, true, 2000, &got));
    TEST_ASSERT_EQUAL_INT32(5180, got);
}

void test_filter_reset_reports_the_same_weight_again() {
    WeightFilter f;
    uint32_t t = 0;
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 5180, true, 2000));
    f.reset();  // a new connection
    TEST_ASSERT_EQUAL_INT(1, run(f, t, 5180, true, 2000));
}

int main(int, char**) {
    UNITY_BEGIN();
    RUN_TEST(test_dh_and_k1_match_the_published_vector);
    RUN_TEST(test_k1_from_this_scale);
    RUN_TEST(test_sha256_and_aes_primitives);
    RUN_TEST(test_the_boot_self_test_passes);
    RUN_TEST(test_random_dh_stays_in_range);
    RUN_TEST(test_build_4201_matches_the_published_frame);
    RUN_TEST(test_parse_rejects_damage);
    RUN_TEST(test_assembler_joins_20_byte_notifications);
    RUN_TEST(test_assembler_recovers_from_a_stray_header_byte);
    RUN_TEST(test_handshake_produces_the_bind_frame);
    RUN_TEST(test_handshake_fails_on_another_scales_mac);
    RUN_TEST(test_handshake_fails_on_a_refused_status);
    RUN_TEST(test_nothing_is_decoded_before_the_handshake);
    RUN_TEST(test_a_frame_under_another_key_is_ignored);
    RUN_TEST(test_decode_grams);
    RUN_TEST(test_decode_negative_is_a_sign_byte);
    RUN_TEST(test_decode_ounces_is_not_grams);
    RUN_TEST(test_decode_needs_seven_bytes);
    RUN_TEST(test_reports_and_commands);
    RUN_TEST(test_filter_reports_a_settled_weight_once);
    RUN_TEST(test_filter_ignores_a_brief_flicker);
    RUN_TEST(test_filter_reports_each_change_and_the_return_to_it);
    RUN_TEST(test_filter_settles_an_empty_zero_without_the_flag);
    RUN_TEST(test_filter_never_reports_an_unsettled_weight);
    RUN_TEST(test_filter_survives_the_millis_rollover);
    RUN_TEST(test_filter_reset_reports_the_same_weight_again);
    pn532_tests::run_all();
    reader_watch_tests::run_all();
    hostline_tests::run_all();
    nodeproto_tests::run_all();
    station_extras_tests::run_all();
    return UNITY_END();
}
