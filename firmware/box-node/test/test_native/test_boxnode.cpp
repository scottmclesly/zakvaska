// Host tests for everything the box node works out: pio test -e native
//
// The known answers are other people's: the SHT4x datasheet's checksum
// example, RFC 4648's base64 examples and the CRC-32 check value that zlib
// and everyone else publishes. Nothing here has met a sensor.
#include <unity.h>

#include <cmath>
#include <cstring>
#include <string>
#include <vector>

#include "boxline.h"
#include "encode.h"
#include "probes.h"
#include "airsensor.h"
#include "aim.h"
#include "sscma.h"

void setUp() {}
void tearDown() {}

// ------------------------------------------------------------------ a small JSON checker
// Enough of a parser to say "this line is one well-formed JSON object", and
// to hand back every number as it was written, so the tests can hold the
// lines to two decimals without trusting the code that wrote them.
namespace {

struct Json {
    const std::string& s;
    size_t at = 0;
    std::vector<std::string> numbers;
    std::vector<std::string> keys;

    explicit Json(const std::string& text) : s(text) {}

    bool lit(char c) {
        if (at < s.size() && s[at] == c) {
            at++;
            return true;
        }
        return false;
    }
    bool string(std::string* out = nullptr) {
        if (!lit('"')) return false;
        std::string got;
        while (at < s.size() && s[at] != '"') {
            if (static_cast<unsigned char>(s[at]) < 0x20) return false;
            if (s[at] == '\\') {
                at++;
                if (at >= s.size() || !strchr("\"\\/bfnrt", s[at])) return false;
            }
            got += s[at++];
        }
        if (out) *out = got;
        return lit('"');
    }
    bool number() {
        const size_t from = at;
        lit('-');
        if (at >= s.size() || !isdigit(static_cast<unsigned char>(s[at]))) return false;
        if (s[at] == '0' && at + 1 < s.size() && isdigit(static_cast<unsigned char>(s[at + 1]))) return false;
        while (at < s.size() && isdigit(static_cast<unsigned char>(s[at]))) at++;
        if (lit('.')) {
            if (at >= s.size() || !isdigit(static_cast<unsigned char>(s[at]))) return false;
            while (at < s.size() && isdigit(static_cast<unsigned char>(s[at]))) at++;
        }
        numbers.push_back(s.substr(from, at - from));
        return true;
    }
    bool object() {
        if (!lit('{')) return false;
        if (lit('}')) return true;
        do {
            std::string key;
            if (!string(&key) || !lit(':') || !value()) return false;
            keys.push_back(key);
        } while (lit(','));  // a trailing comma leaves '}' where a key must be
        return lit('}');
    }
    bool array() {
        if (!lit('[')) return false;
        if (lit(']')) return true;
        do {
            if (!value()) return false;
        } while (lit(','));
        return lit(']');
    }
    bool value() {
        if (at >= s.size()) return false;
        if (s[at] == '{') return object();
        if (s[at] == '[') return array();
        if (s[at] == '"') return string();
        if (s.compare(at, 4, "true") == 0) return at += 4, true;
        if (s.compare(at, 5, "false") == 0) return at += 5, true;
        return number();
    }
    // One object, nothing before or after it, no spaces (the node writes none).
    bool whole() { return object() && at == s.size(); }
    bool has(const char* key) const {
        for (const std::string& k : keys)
            if (k == key) return true;
        return false;
    }
};

void assert_json(const std::string& line) {
    Json j(line);
    TEST_ASSERT_TRUE_MESSAGE(j.whole(), line.c_str());
    TEST_ASSERT_EQUAL_MESSAGE(std::string::npos, line.find('\n'), "a line has no newline inside it");
}

// Every number with a decimal point has exactly two digits after it.
void assert_two_decimals(const std::string& line) {
    Json j(line);
    TEST_ASSERT_TRUE_MESSAGE(j.whole(), line.c_str());
    for (const std::string& n : j.numbers) {
        const size_t dot = n.find('.');
        if (dot != std::string::npos) TEST_ASSERT_EQUAL_size_t_MESSAGE(2, n.size() - dot - 1, n.c_str());
    }
}

boxline::Probe probe(std::initializer_list<uint8_t> rom, float c) {
    boxline::Probe p{};
    size_t i = 0;
    for (uint8_t b : rom) p.rom[i++] = b;
    p.celsius = c;
    return p;
}

boxline::Reading full_reading() {
    boxline::Reading r;
    r.ts = 123456;
    r.has_air = true;
    r.air_c = 24.31f;
    r.rh = 61.2f;
    r.probes.push_back(probe({0x28, 0xFF, 0x64, 0x1E, 0x0F, 0x3C, 0x4A, 0x11}, 24.06f));
    r.probes.push_back(probe({0x28, 0xFF, 0x0A, 0x00, 0xB2, 0x01, 0x00, 0x9C}, 23.9f));
    return r;
}

}  // namespace

// ------------------------------------------------------------------ the checker itself
void test_the_json_checker_refuses_what_it_should() {
    TEST_ASSERT_TRUE(Json("{}").whole());
    TEST_ASSERT_TRUE(Json("{\"a\":1,\"b\":{\"c\":-2.50},\"d\":\"x\",\"e\":true}").whole());
    for (const char* bad : {"{\"a\":1,}", "{\"a\":1", "{\"a\":}", "{\"a\":1}x", "{a:1}", "{\"a\":01}", "{\"a\":1.}",
                            "{\"a\":nan}", "{\"a\":{\"b\":1,}}", "{\"a\":1,,\"b\":2}", ""})
        TEST_ASSERT_FALSE_MESSAGE(Json(bad).whole(), bad);
}

// ------------------------------------------------------------------ air sensor
using airsensor::Kind;

// Six bytes of two Sensirion words, checksums made here.
void two_words(uint16_t a, uint16_t b, uint8_t out[6]) {
    out[0] = a >> 8, out[1] = a & 0xFF, out[2] = airsensor::crc8(out, 2);
    out[3] = b >> 8, out[4] = b & 0xFF, out[5] = airsensor::crc8(out + 3, 2);
}

void test_crc_matches_the_datasheet_example() {
    const uint8_t beef[] = {0xBE, 0xEF};
    TEST_ASSERT_EQUAL_HEX8(0x92, airsensor::crc8(beef, 2));
    const uint8_t zero[] = {0x00, 0x00};
    TEST_ASSERT_EQUAL_HEX8(0x81, airsensor::crc8(zero, 2));  // the other value Sensirion's notes give
    TEST_ASSERT_EQUAL_HEX8(0xFF, airsensor::crc8(zero, 0));  // nothing in: the starting value
}

void test_which_sensor_an_address_means() {
    TEST_ASSERT_EQUAL_size_t(0, airsensor::candidates({0x28, 0x3c, 0x51}).size());
    const auto sht = airsensor::candidates({0x44});
    TEST_ASSERT_EQUAL_size_t(2, sht.size());  // SHT4x first, then SHT3x at the same address
    TEST_ASSERT_TRUE(sht[0].kind == Kind::SHT4X && sht[1].kind == Kind::SHT3X && sht[1].address == 0x44);
    TEST_ASSERT_TRUE(airsensor::candidates({0x45})[0].address == 0x45);
    TEST_ASSERT_TRUE(airsensor::candidates({0x38})[0].kind == Kind::AHT20);
    TEST_ASSERT_EQUAL_size_t(0, airsensor::candidates({0x28, 0x62}).size());  // the Vision AI board's own
    TEST_ASSERT_EQUAL_STRING("absent", airsensor::name(Kind::NONE));
    TEST_ASSERT_EQUAL_STRING("aht20", airsensor::name(Kind::AHT20));
}

void test_no_command_writes_a_setting() {
    // Measurements and reads only: what each kind is asked, byte for byte.
    const auto m4 = airsensor::measure(Kind::SHT4X);
    TEST_ASSERT_TRUE(m4.len == 1 && m4.bytes[0] == 0xFD && m4.reply_len == 6);
    const auto m3 = airsensor::measure(Kind::SHT3X);
    TEST_ASSERT_TRUE(m3.len == 2 && m3.bytes[0] == 0x24 && m3.bytes[1] == 0x00);
    const auto ma = airsensor::measure(Kind::AHT20);
    TEST_ASSERT_TRUE(ma.len == 3 && ma.bytes[0] == 0xAC && ma.bytes[1] == 0x33 && ma.bytes[2] == 0x00 && ma.wait_ms >= 80);
    TEST_ASSERT_EQUAL_size_t(0, airsensor::measure(Kind::NONE).len);
}

void test_sht4x_points_and_clamp() {
    uint8_t reply[6];
    airsensor::Reading r;
    two_words(0x6666, 29360, reply);  // 0.4 of full scale is 25 C; 56/125 is 50 %
    TEST_ASSERT_TRUE(airsensor::parse(Kind::SHT4X, reply, 6, r));
    TEST_ASSERT_FLOAT_WITHIN(0.001f, 25.0f, r.air_c);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 50.0f, r.rh);
    two_words(16852, 0, reply);       // 0 C, and -6 % before the clamp
    TEST_ASSERT_TRUE(airsensor::parse(Kind::SHT4X, reply, 6, r));
    TEST_ASSERT_FLOAT_WITHIN(0.005f, 0.0f, r.air_c);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, r.rh);
    two_words(0x6666, 65535, reply);  // 119 % before the clamp
    TEST_ASSERT_TRUE(airsensor::parse(Kind::SHT4X, reply, 6, r));
    TEST_ASSERT_EQUAL_FLOAT(100.0f, r.rh);
}

void test_sht3x_scales_humidity_its_own_way() {
    uint8_t reply[6];
    airsensor::Reading r;
    two_words(0x6666, 32768, reply);
    TEST_ASSERT_TRUE(airsensor::parse(Kind::SHT3X, reply, 6, r));
    TEST_ASSERT_FLOAT_WITHIN(0.001f, 25.0f, r.air_c);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 50.0f, r.rh);
}

void test_a_bad_checksum_on_either_word_is_refused() {
    uint8_t reply[6] = {0xBE, 0xEF, 0x92, 0xBE, 0xEF, 0x92};
    airsensor::Reading r;
    r.air_c = 1.5f;
    reply[2] ^= 0x01;
    TEST_ASSERT_FALSE(airsensor::parse(Kind::SHT4X, reply, 6, r));
    reply[2] ^= 0x01;
    reply[4] ^= 0x80;
    TEST_ASSERT_FALSE(airsensor::parse(Kind::SHT3X, reply, 6, r));
    TEST_ASSERT_EQUAL_FLOAT(1.5f, r.air_c);  // nothing written on a refusal
    // A bus with nothing on it reads all ones, and all zeros if held low.
    const uint8_t ones[9] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
    const uint8_t zeros[9] = {0};
    for (Kind k : {Kind::SHT4X, Kind::SHT3X, Kind::AHT20}) {
        TEST_ASSERT_FALSE(airsensor::parse(k, ones, 9, r));
        TEST_ASSERT_FALSE(airsensor::parse(k, zeros, 9, r));
    }
    TEST_ASSERT_FALSE(airsensor::parse(Kind::SHT4X, reply, 5, r));  // short
}

void test_dht22_forty_bits() {
    airsensor::Reading r;
    const uint8_t warm[5] = {0x02, 0x8C, 0x01, 0x5F, static_cast<uint8_t>(0x02 + 0x8C + 0x01 + 0x5F)};  // 65.2 %, 35.1 C
    TEST_ASSERT_TRUE(airsensor::parse(Kind::DHT22, warm, 5, r));
    TEST_ASSERT_FLOAT_WITHIN(0.001f, 65.2f, r.rh);
    TEST_ASSERT_FLOAT_WITHIN(0.001f, 35.1f, r.air_c);
    const uint8_t cold[5] = {0x01, 0xF4, 0x80, 0x65, static_cast<uint8_t>(0x01 + 0xF4 + 0x80 + 0x65)};  // 50.0 %, -10.1 C
    TEST_ASSERT_TRUE(airsensor::parse(Kind::DHT22, cold, 5, r));
    TEST_ASSERT_FLOAT_WITHIN(0.001f, -10.1f, r.air_c);
    uint8_t bad[5] = {0x02, 0x8C, 0x01, 0x5F, 0};
    TEST_ASSERT_FALSE(airsensor::parse(Kind::DHT22, bad, 5, r));                      // checksum
    const uint8_t dht11[5] = {0x41, 0x00, 0x17, 0x00, 0x58};                          // 65 %, 23 C from a DHT11
    TEST_ASSERT_FALSE(airsensor::parse(Kind::DHT22, dht11, 5, r));
    const uint8_t zeros[5] = {0};
    TEST_ASSERT_FALSE(airsensor::parse(Kind::DHT22, zeros, 5, r));
    TEST_ASSERT_FALSE(airsensor::parse(Kind::DHT22, warm, 4, r));
    TEST_ASSERT_EQUAL_STRING("dht22", airsensor::name(Kind::DHT22));
}

void aht20_reply(uint8_t status, uint32_t rh, uint32_t t, uint8_t out[7]) {
    out[0] = status;
    out[1] = rh >> 12, out[2] = (rh >> 4) & 0xFF, out[3] = static_cast<uint8_t>((rh & 0x0F) << 4 | (t >> 16 & 0x0F));
    out[4] = (t >> 8) & 0xFF, out[5] = t & 0xFF;
    out[6] = airsensor::crc8(out, 6);
}

void test_aht20_twenty_bit_fields() {
    uint8_t reply[7];
    airsensor::Reading r;
    aht20_reply(0x1C, 524288, 393216, reply);  // half of 2^20 is 50 %; 0.375 of it is 25 C
    TEST_ASSERT_TRUE(airsensor::parse(Kind::AHT20, reply, 7, r));
    TEST_ASSERT_FLOAT_WITHIN(0.001f, 50.0f, r.rh);
    TEST_ASSERT_FLOAT_WITHIN(0.001f, 25.0f, r.air_c);
    aht20_reply(0x9C, 524288, 393216, reply);  // busy bit: not a reading yet
    TEST_ASSERT_FALSE(airsensor::parse(Kind::AHT20, reply, 7, r));
    aht20_reply(0x1C, 524288, 393216, reply);
    reply[6] ^= 1;
    TEST_ASSERT_FALSE(airsensor::parse(Kind::AHT20, reply, 7, r));
}

void test_a_rom_is_sixteen_lower_case_hex_digits() {
    const uint8_t rom[8] = {0x28, 0xFF, 0x64, 0x1E, 0x0F, 0x3C, 0x4A, 0x11};
    TEST_ASSERT_EQUAL_STRING("28ff641e0f3c4a11", probes::rom_hex(rom).c_str());
    const uint8_t low[8] = {0x00, 0x01, 0x0A, 0xA0, 0xAB, 0xCD, 0xEF, 0x09};
    const std::string hex = probes::rom_hex(low);
    TEST_ASSERT_EQUAL_STRING("00010aa0abcdef09", hex.c_str());  // leading zeros kept
    TEST_ASSERT_EQUAL_size_t(16, hex.size());
    for (const char c : hex) TEST_ASSERT_TRUE((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'));
}

void test_a_probe_reading_is_plausible_or_not() {
    TEST_ASSERT_TRUE(probes::plausible(24.06f));
    TEST_ASSERT_TRUE(probes::plausible(0.0f));
    TEST_ASSERT_TRUE(probes::plausible(-18.5f));
    TEST_ASSERT_TRUE(probes::plausible(84.9375f));   // one step either side of 85 is a temperature
    TEST_ASSERT_TRUE(probes::plausible(85.0625f));
    TEST_ASSERT_TRUE(probes::plausible(125.0f));
    TEST_ASSERT_TRUE(probes::plausible(-55.0f));
    TEST_ASSERT_FALSE(probes::plausible(-127.0f));   // not answering
    TEST_ASSERT_FALSE(probes::plausible(85.0f));     // the power-on value
    TEST_ASSERT_FALSE(probes::plausible(125.5f));
    TEST_ASSERT_FALSE(probes::plausible(-55.5f));
    TEST_ASSERT_FALSE(probes::plausible(NAN));
    TEST_ASSERT_FALSE(probes::plausible(INFINITY));
}

// ------------------------------------------------------------------ base64, CRC-32, chunks
static std::string b64(const char* text) {
    return encode::base64(reinterpret_cast<const uint8_t*>(text), strlen(text));
}

void test_base64_known_vectors() {
    TEST_ASSERT_EQUAL_STRING("TWFu", b64("Man").c_str());
    TEST_ASSERT_EQUAL_STRING("TWE=", b64("Ma").c_str());
    TEST_ASSERT_EQUAL_STRING("TQ==", b64("M").c_str());
    TEST_ASSERT_EQUAL_STRING("", b64("").c_str());
    TEST_ASSERT_EQUAL_STRING("Zm9vYmFy", b64("foobar").c_str());   // RFC 4648 section 10
    TEST_ASSERT_EQUAL_STRING("Zm9vYmE=", b64("fooba").c_str());
    TEST_ASSERT_EQUAL_STRING("Zm9vYg==", b64("foob").c_str());
    const uint8_t high[] = {0xFF, 0xFF, 0xFF, 0xFB, 0xEF, 0xBE, 0x00};
    TEST_ASSERT_EQUAL_STRING("////++++AA==", encode::base64(high, sizeof high).c_str());
}

void test_base64_of_a_full_chunk_has_no_padding() {
    std::vector<uint8_t> chunk(3072, 0xA5);
    const std::string out = encode::base64(chunk.data(), chunk.size());
    TEST_ASSERT_EQUAL_size_t(4096, out.size());
    TEST_ASSERT_EQUAL(std::string::npos, out.find('='));
}

void test_crc32_known_vector() {
    const uint8_t* check = reinterpret_cast<const uint8_t*>("123456789");
    TEST_ASSERT_EQUAL_HEX32(0xCBF43926u, encode::crc32(check, 9));
    TEST_ASSERT_EQUAL_STRING("cbf43926", encode::hex32(encode::crc32(check, 9)).c_str());
    TEST_ASSERT_EQUAL_HEX32(0u, encode::crc32(check, 0));
    const uint8_t a = 'a';
    TEST_ASSERT_EQUAL_HEX32(0xE8B7BE43u, encode::crc32(&a, 1));
}

void test_crc32_carries_on_across_pieces() {
    const uint8_t* check = reinterpret_cast<const uint8_t*>("123456789");
    uint32_t crc = encode::crc32(check, 4);
    crc = encode::crc32(check + 4, 5, crc);
    TEST_ASSERT_EQUAL_HEX32(0xCBF43926u, crc);
}

void test_hex32_keeps_leading_zeros_and_lower_case() {
    TEST_ASSERT_EQUAL_STRING("00000000", encode::hex32(0).c_str());
    TEST_ASSERT_EQUAL_STRING("0000abcd", encode::hex32(0xABCD).c_str());
    TEST_ASSERT_EQUAL_STRING("ffffffff", encode::hex32(0xFFFFFFFFu).c_str());
}

void test_chunk_arithmetic() {
    TEST_ASSERT_EQUAL_size_t(0, encode::chunk_count(0, 3072));
    TEST_ASSERT_EQUAL_size_t(1, encode::chunk_count(1, 3072));
    TEST_ASSERT_EQUAL_size_t(1, encode::chunk_count(3072, 3072));
    TEST_ASSERT_EQUAL_size_t(2, encode::chunk_count(3073, 3072));
    TEST_ASSERT_EQUAL_size_t(60, encode::chunk_count(183422, 3072));
    TEST_ASSERT_EQUAL_size_t(0, encode::chunk_count(100, 0));  // never divides by nothing

    TEST_ASSERT_EQUAL_size_t(3072, encode::chunk_len(3073, 3072, 0));
    TEST_ASSERT_EQUAL_size_t(1, encode::chunk_len(3073, 3072, 1));
    TEST_ASSERT_EQUAL_size_t(0, encode::chunk_len(3073, 3072, 2));  // past the end
    TEST_ASSERT_EQUAL_size_t(3072, encode::chunk_len(6144, 3072, 1));
    TEST_ASSERT_EQUAL_size_t(0, encode::chunk_len(0, 3072, 0));

    // The chunks of any length add back up to it.
    for (size_t bytes : {size_t{1}, size_t{3071}, size_t{3072}, size_t{9999}, size_t{183422}}) {
        size_t total = 0;
        for (size_t i = 0; i < encode::chunk_count(bytes, 3072); i++) total += encode::chunk_len(bytes, 3072, i);
        TEST_ASSERT_EQUAL_size_t(bytes, total);
    }
}

// ------------------------------------------------------------------ lines
void test_fixed2() {
    TEST_ASSERT_EQUAL_STRING("24.31", boxline::fixed2(24.31).c_str());
    TEST_ASSERT_EQUAL_STRING("61.20", boxline::fixed2(61.2f).c_str());
    TEST_ASSERT_EQUAL_STRING("0.00", boxline::fixed2(0).c_str());
    TEST_ASSERT_EQUAL_STRING("0.05", boxline::fixed2(0.05).c_str());
    TEST_ASSERT_EQUAL_STRING("-0.50", boxline::fixed2(-0.5).c_str());
    TEST_ASSERT_EQUAL_STRING("-18.06", boxline::fixed2(-18.0625).c_str());
    TEST_ASSERT_EQUAL_STRING("0.00", boxline::fixed2(-0.001).c_str());   // never "-0.00"
    TEST_ASSERT_EQUAL_STRING("100.00", boxline::fixed2(99.999).c_str());
    TEST_ASSERT_EQUAL_STRING("24.06", boxline::fixed2(24.0625).c_str()); // a DS18B20 step
    TEST_ASSERT_EQUAL_STRING("0.00", boxline::fixed2(NAN).c_str());      // never "nan" in a line
}

void test_the_post_body_is_exactly_this() {
    TEST_ASSERT_EQUAL_STRING(
        "{\"device\":\"box-node\",\"ts\":123456,\"air_c\":24.31,\"rh\":61.20,"
        "\"probes\":{\"28ff641e0f3c4a11\":24.06,\"28ff0a00b201009c\":23.90}}",
        boxline::reading_body("box-node", full_reading()).c_str());
}

void test_the_serial_line_is_the_body_with_a_type() {
    const boxline::Reading r = full_reading();
    const std::string body = boxline::reading_body("box-node", r), line = boxline::reading_line("box-node", r);
    TEST_ASSERT_EQUAL_STRING(("{\"type\":\"box\"," + body.substr(1)).c_str(), line.c_str());
    assert_json(body);
    assert_json(line);
    assert_two_decimals(body);
    assert_two_decimals(line);
    Json j(line);
    j.whole();
    for (const char* key : {"type", "device", "ts", "air_c", "rh", "probes", "28ff641e0f3c4a11"}) TEST_ASSERT_TRUE(j.has(key));
}

void test_no_air_sensor_leaves_out_air_and_humidity() {
    boxline::Reading r = full_reading();
    r.has_air = false;
    r.air_c = 99;  // whatever is left in the fields is not said
    const std::string body = boxline::reading_body("box-node", r);
    TEST_ASSERT_EQUAL_STRING(
        "{\"device\":\"box-node\",\"ts\":123456,\"probes\":{\"28ff641e0f3c4a11\":24.06,\"28ff0a00b201009c\":23.90}}",
        body.c_str());
    Json j(body);
    TEST_ASSERT_TRUE(j.whole());
    TEST_ASSERT_FALSE(j.has("air_c"));
    TEST_ASSERT_FALSE(j.has("rh"));
    TEST_ASSERT_TRUE(j.has("probes"));
    assert_json(boxline::reading_line("box-node", r));
}

void test_no_probes_is_an_empty_object() {
    boxline::Reading r;
    r.ts = 5;
    TEST_ASSERT_EQUAL_STRING("{\"device\":\"box-node\",\"ts\":5,\"probes\":{}}", boxline::reading_body("box-node", r).c_str());
    r.has_air = true;
    r.air_c = -1.5f;
    r.rh = 100;
    const std::string body = boxline::reading_body("box-node", r);
    TEST_ASSERT_EQUAL_STRING("{\"device\":\"box-node\",\"ts\":5,\"air_c\":-1.50,\"rh\":100.00,\"probes\":{}}", body.c_str());
    assert_json(body);
}

void test_a_probe_that_did_not_read_is_never_in_the_line() {
    boxline::Reading r = full_reading();
    r.probes.insert(r.probes.begin(), probe({0x28, 1, 2, 3, 4, 5, 6, 7}, -127.0f));  // first: no stray comma in front
    r.probes.push_back(probe({0x28, 9, 9, 9, 9, 9, 9, 9}, 85.0f));                   // last: none behind
    const std::string body = boxline::reading_body("box-node", r);
    TEST_ASSERT_EQUAL_STRING(boxline::reading_body("box-node", full_reading()).c_str(), body.c_str());
    assert_json(body);

    r.probes.clear();
    r.probes.push_back(probe({0x28, 1, 2, 3, 4, 5, 6, 7}, NAN));
    assert_json(boxline::reading_body("box-node", r));
    TEST_ASSERT_NOT_EQUAL(std::string::npos, boxline::reading_body("box-node", r).find("\"probes\":{}"));
}

void test_a_number_that_is_not_one_never_reaches_the_line() {
    boxline::Reading r = full_reading();
    r.air_c = NAN;
    const std::string body = boxline::reading_body("box-node", r);
    assert_json(body);
    TEST_ASSERT_EQUAL(std::string::npos, body.find("air_c"));
    TEST_ASSERT_EQUAL(std::string::npos, body.find("nan"));
}

void test_five_probes_and_the_longest_uptime() {
    boxline::Reading r;
    r.ts = 0xFFFFFFFFu;  // 49.7 days of milliseconds
    r.has_air = true;
    r.air_c = 27.5f;
    r.rh = 78.25f;
    for (uint8_t i = 0; i < 5; i++) r.probes.push_back(probe({0x28, 0xAA, i, 0, 0, 0, 0, static_cast<uint8_t>(0xF0 + i)}, 20.0f + i * 0.0625f));
    const std::string line = boxline::reading_line("box-node", r);
    assert_json(line);
    assert_two_decimals(line);
    TEST_ASSERT_NOT_EQUAL(std::string::npos, line.find("\"ts\":4294967295,"));
    Json j(line);
    j.whole();
    TEST_ASSERT_EQUAL_size_t(8, j.numbers.size());  // ts, air, rh and five probes
}

void test_hello_line() {
    TEST_ASSERT_EQUAL_STRING(
        "{\"type\":\"hello\",\"node\":\"box-node\",\"fw\":\"0.1.0\",\"board\":\"xiao_esp32s3\",\"camera\":\"ok\","
        "\"air\":\"sht4x\",\"probes\":5}",
        boxline::hello_line("box-node", "0.1.0", "xiao_esp32s3", true, "sht4x", 5).c_str());
    const std::string bare = boxline::hello_line("box-node", "0.1.0", "xiao_esp32s3", false, "absent", 0);
    assert_json(bare);
    TEST_ASSERT_NOT_EQUAL(std::string::npos, bare.find("\"camera\":\"absent\",\"air\":\"absent\",\"probes\":0}"));
}

void test_i2c_line() {
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"i2c\",\"found\":[\"0a\",\"38\",\"44\"],\"ts\":12}",
                             boxline::i2c_line({0x0a, 0x38, 0x44}, 12).c_str());
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"i2c\",\"found\":[],\"ts\":0}", boxline::i2c_line({}, 0).c_str());
    assert_json(boxline::i2c_line({0x77}, 5));
}

void test_status_lines() {
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"status\",\"state\":\"wifi_up\",\"ts\":412}", boxline::status_line("wifi_up", 412).c_str());
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"status\",\"state\":\"post_failed\",\"what\":\"image\",\"code\":-1,\"ts\":9}",
                             boxline::status_line("post_failed", "image", -1, 9).c_str());
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"status\",\"state\":\"probes\",\"count\":4,\"ts\":9}",
                             boxline::count_line("probes", 4, 9).c_str());
    assert_json(boxline::status_line("posted", "reading", 200, 1));
    assert_json(boxline::status_line("a \"quoted\" \\ thing\n", 1));  // quotes escaped, control characters dropped
}

void test_image_lines() {
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"image\",\"id\":7,\"bytes\":183422,\"chunks\":60}",
                             boxline::image_line(7, 183422, 3072).c_str());
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"chunk\",\"id\":7,\"i\":0,\"b64\":\"TWFu\"}",
                             boxline::chunk_line(7, 0, reinterpret_cast<const uint8_t*>("Man"), 3).c_str());
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"chunk\",\"id\":7,\"i\":59,\"b64\":\"TQ==\"}",
                             boxline::chunk_line(7, 59, reinterpret_cast<const uint8_t*>("M"), 1).c_str());
    TEST_ASSERT_EQUAL_STRING("{\"type\":\"image_end\",\"id\":7,\"crc\":\"cbf43926\"}",
                             boxline::image_end_line(7, 0xCBF43926u).c_str());
    assert_json(boxline::image_line(1, 0, 3072));
    assert_json(boxline::image_end_line(1, 0));
}

// A photograph taken apart the way the node does it and put back together
// the way a bridge would: the header's count is how many chunk lines there
// are, and the CRC at the end is the CRC of what went in.
void test_an_image_goes_out_whole() {
    std::vector<uint8_t> jpeg(3072 * 2 + 517);
    uint32_t x = 12345;
    for (uint8_t& b : jpeg) b = static_cast<uint8_t>((x = x * 1664525u + 1013904223u) >> 24);

    const size_t chunks = encode::chunk_count(jpeg.size(), 3072);
    TEST_ASSERT_EQUAL_size_t(3, chunks);
    TEST_ASSERT_NOT_EQUAL(std::string::npos, boxline::image_line(1, jpeg.size(), 3072).find("\"chunks\":3}"));

    uint32_t crc = 0;
    size_t sent = 0, b64_chars = 0;
    for (size_t i = 0; i < chunks; i++) {
        const size_t len = encode::chunk_len(jpeg.size(), 3072, i);
        const std::string line = boxline::chunk_line(1, i, jpeg.data() + sent, len);
        assert_json(line);
        TEST_ASSERT_TRUE(line.size() < 4200);  // 4096 of base64 and the wrapping
        b64_chars += encode::base64(jpeg.data() + sent, len).size();
        crc = encode::crc32(jpeg.data() + sent, len, crc);
        sent += len;
    }
    TEST_ASSERT_EQUAL_size_t(jpeg.size(), sent);
    TEST_ASSERT_EQUAL_size_t(4096 + 4096 + 692, b64_chars);  // 517 bytes is 173 groups of four
    TEST_ASSERT_EQUAL_HEX32(encode::crc32(jpeg.data(), jpeg.size()), crc);
}


// ------------------------------------------------------------------ Vision AI (SSCMA)
void test_base64_decodes_what_it_encodes() {
    std::vector<uint8_t> out;
    TEST_ASSERT_TRUE(encode::base64_decode("Zm9vYmFy", out));
    TEST_ASSERT_EQUAL_STRING("foobar", std::string(out.begin(), out.end()).c_str());
    TEST_ASSERT_TRUE(encode::base64_decode("Zm9vYg==", out));
    TEST_ASSERT_EQUAL_STRING("foob", std::string(out.begin(), out.end()).c_str());
    TEST_ASSERT_TRUE(encode::base64_decode("Zm9vYmE=", out));
    TEST_ASSERT_EQUAL_STRING("fooba", std::string(out.begin(), out.end()).c_str());
    TEST_ASSERT_TRUE(encode::base64_decode("", out));
    TEST_ASSERT_EQUAL_size_t(0, out.size());
    std::vector<uint8_t> all(517);
    for (size_t i = 0; i < all.size(); i++) all[i] = static_cast<uint8_t>(i * 7 + 3);
    TEST_ASSERT_TRUE(encode::base64_decode(encode::base64(all.data(), all.size()), out));
    TEST_ASSERT_TRUE(out == all);
    for (const char* bad : {"Zm9", "Zm9v!mFy", "Zg==Zm9v", "Z===", "=Zm9"}) TEST_ASSERT_FALSE(encode::base64_decode(bad, out));
    TEST_ASSERT_EQUAL_size_t(0, out.size());
}

void test_an_sscma_frame_is_header_payload_and_two_zeros() {
    const std::vector<uint8_t> avail = sscma::frame(sscma::CMD_AVAILABLE, 0);
    TEST_ASSERT_TRUE((avail == std::vector<uint8_t>{0x10, 0x03, 0, 0, 0, 0}));
    const std::vector<uint8_t> read = sscma::frame(sscma::CMD_READ, 250);
    TEST_ASSERT_TRUE((read == std::vector<uint8_t>{0x10, 0x01, 0, 250, 0, 0}));
    const uint8_t at[] = {'A', 'T'};
    const std::vector<uint8_t> write = sscma::frame(sscma::CMD_WRITE, 2, at);
    TEST_ASSERT_TRUE((write == std::vector<uint8_t>{0x10, 0x02, 0, 2, 'A', 'T', 0, 0}));
    TEST_ASSERT_EQUAL_STRING("AT+SAMPLE=1\r\n", sscma::SAMPLE);
    TEST_ASSERT_EQUAL_STRING("AT+SENSOR=1,1,2\r\n", sscma::SENSOR_640);
}

void test_replies_are_taken_whole_and_the_rest_kept() {
    // As the board sent them on 2026-12-07, the image cut short.
    std::string buf = "sensor_type: 15\r\r{\"type\": 0, \"name\": \"SAMPLE\", \"code\": 0, \"data\": {}}\n"
                      "\r{\"type\": 1, \"name\": \"SAMPLE\", \"code\": 0, \"data\": {\"count\": 1, \"resolution\": [640, 480], "
                      "\"image\": \"/9j/4A==\", \"rotate\": 0}}\n\r{\"type\": 1, \"na";
    const auto replies = sscma::take_replies(buf);
    TEST_ASSERT_EQUAL_size_t(2, replies.size());
    TEST_ASSERT_EQUAL_STRING("", sscma::sample_image(replies[0]).c_str());  // the reply, not the event
    TEST_ASSERT_EQUAL_STRING("/9j/4A==", sscma::sample_image(replies[1]).c_str());
    TEST_ASSERT_EQUAL_STRING("\r{\"type\": 1, \"na", buf.c_str());           // waits for the rest
    buf += "me\": \"INVOKE\", \"data\": {\"image\": \"QUJD\"}}\n";
    const auto more = sscma::take_replies(buf);
    TEST_ASSERT_EQUAL_size_t(1, more.size());
    TEST_ASSERT_EQUAL_STRING("", sscma::sample_image(more[0]).c_str());      // not a SAMPLE
    TEST_ASSERT_EQUAL_STRING("", buf.c_str());
    std::string junk = "no replies here\r";
    TEST_ASSERT_EQUAL_size_t(0, sscma::take_replies(junk).size());
    TEST_ASSERT_EQUAL_STRING("\r", junk.c_str());
}

// ------------------------------------------------------------------ aiming
void test_an_aim_line_is_seconds_and_nothing_else_is() {
    TEST_ASSERT_EQUAL(600, aim::parse("aim 600"));
    TEST_ASSERT_EQUAL(0, aim::parse("aim 0"));
    TEST_ASSERT_EQUAL(900, aim::parse("aim 86400"));  // never longer than MAX_SECONDS
    TEST_ASSERT_EQUAL(-1, aim::parse("aim"));
    TEST_ASSERT_EQUAL(-1, aim::parse("aim "));
    TEST_ASSERT_EQUAL(-1, aim::parse("aim -5"));
    TEST_ASSERT_EQUAL(-1, aim::parse("aim 60 now"));
    TEST_ASSERT_EQUAL(-1, aim::parse("aim 9999999"));
    TEST_ASSERT_EQUAL(-1, aim::parse("led 1 2 3"));      // the counter node's lines
    TEST_ASSERT_EQUAL(-1, aim::parse("send 4440 00 00"));
    TEST_ASSERT_EQUAL(-1, aim::parse(""));
}

int main(int, char**) {
    UNITY_BEGIN();
    RUN_TEST(test_the_json_checker_refuses_what_it_should);
    RUN_TEST(test_crc_matches_the_datasheet_example);
    RUN_TEST(test_which_sensor_an_address_means);
    RUN_TEST(test_no_command_writes_a_setting);
    RUN_TEST(test_sht4x_points_and_clamp);
    RUN_TEST(test_sht3x_scales_humidity_its_own_way);
    RUN_TEST(test_a_bad_checksum_on_either_word_is_refused);
    RUN_TEST(test_aht20_twenty_bit_fields);
    RUN_TEST(test_dht22_forty_bits);
    RUN_TEST(test_a_rom_is_sixteen_lower_case_hex_digits);
    RUN_TEST(test_a_probe_reading_is_plausible_or_not);
    RUN_TEST(test_base64_known_vectors);
    RUN_TEST(test_base64_of_a_full_chunk_has_no_padding);
    RUN_TEST(test_crc32_known_vector);
    RUN_TEST(test_crc32_carries_on_across_pieces);
    RUN_TEST(test_hex32_keeps_leading_zeros_and_lower_case);
    RUN_TEST(test_chunk_arithmetic);
    RUN_TEST(test_fixed2);
    RUN_TEST(test_the_post_body_is_exactly_this);
    RUN_TEST(test_the_serial_line_is_the_body_with_a_type);
    RUN_TEST(test_no_air_sensor_leaves_out_air_and_humidity);
    RUN_TEST(test_no_probes_is_an_empty_object);
    RUN_TEST(test_a_probe_that_did_not_read_is_never_in_the_line);
    RUN_TEST(test_a_number_that_is_not_one_never_reaches_the_line);
    RUN_TEST(test_five_probes_and_the_longest_uptime);
    RUN_TEST(test_hello_line);
    RUN_TEST(test_i2c_line);
    RUN_TEST(test_status_lines);
    RUN_TEST(test_image_lines);
    RUN_TEST(test_an_image_goes_out_whole);
    RUN_TEST(test_base64_decodes_what_it_encodes);
    RUN_TEST(test_an_sscma_frame_is_header_payload_and_two_zeros);
    RUN_TEST(test_replies_are_taken_whole_and_the_rest_kept);
    RUN_TEST(test_an_aim_line_is_seconds_and_nothing_else_is);
    return UNITY_END();
}
