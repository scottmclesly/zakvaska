// VeSync "VSV3" protocol for the COSORI Nutrition Scale (BLE service 0xFFF0).
//
// Everything in this library is plain C++ with no Arduino or BLE dependency, so
// it is unit-tested on the host (pio test -e native). The protocol is written up
// in docs/cosori-protocol.md. It is a port of the logic in Chreece/HA-Vesync-BT
// (MIT, copyright (c) 2026 Chris Chreece): protocol/frame.py, crypto.py, vsv3.py.
// See NOTICE.md next to platformio.ini.
#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace vsv3 {

using Bytes = std::vector<uint8_t>;

constexpr uint16_t CMD_KEY = 0x4201;          // key negotiation, in the clear
constexpr uint16_t CMD_BIND = 0x4202;         // hands over the session IV
constexpr uint16_t CMD_SET_ALL_FOODS = 0x4440;  // replace the scale's stored food list, a page at a time
constexpr uint16_t CMD_SET_FOOD = 0x4444;       // the food shown as being weighed
constexpr uint16_t CMD_FOOD_REPORT = 0x4445;    // a stored food confirmed with the scale's SET key
constexpr uint16_t CMD_ITEM = 0xA178;         // 01 something on the platform, 00 empty
constexpr uint16_t CMD_SET_UNIT = 0xA180;
constexpr uint16_t CMD_UNIT_REPORT = 0xA182;  // unit button pressed
constexpr uint16_t CMD_TARE = 0xA185;
constexpr uint16_t CMD_TARE_REPORT = 0xA186;  // tare applied, by button or command
constexpr uint16_t CMD_MEASUREMENT = 0xA187;  // live weight, about 11 a second
constexpr uint16_t CMD_STATUS = 0xA188;

constexpr uint16_t UNIT_OZ = 0x0000;
constexpr uint16_t UNIT_GRAMS = 0x0002;

constexpr uint8_t FLAGS_REQUEST = 0x23;
constexpr uint8_t FLAG_REPLY_BIT = 0x10;

// ---------------------------------------------------------------- crypto (per platform)
// mbedtls on the ESP32 (hardware AES), CommonCrypto or OpenSSL on the host.
void sha256(const uint8_t* data, size_t len, uint8_t out[32]);
// Raw CBC over whole blocks; padding is done by the callers below.
bool aes128_cbc(bool encrypt, const uint8_t key[16], const uint8_t iv[16],
                const uint8_t* in, size_t len, uint8_t* out);

// AES-128-CBC with PKCS7. An empty payload stays empty: that is the protocol's rule.
Bytes encrypt(const uint8_t key[16], const uint8_t iv[16], const Bytes& plain);
// False if the length or the padding is wrong, which means a wrong key or IV.
bool decrypt(const uint8_t key[16], const uint8_t iv[16], const Bytes& cipher, Bytes& plain);

// Known-answer check of SHA-256, AES and the key derivation, against the vector
// published by HA-Vesync-BT. Run once at boot: it is the only proof that this
// chip's crypto library does what the host tests proved on the Mac.
bool self_test();

// ---------------------------------------------------------------- frames
struct Frame {
    uint8_t flags = 0;
    uint8_t seq = 0;
    uint16_t command = 0;
    uint8_t key_type = 0;  // 0 plain, 1 AES under K1
    Bytes payload;         // as on the wire: still encrypted when key_type is 1
    bool is_reply() const { return flags & FLAG_REPLY_BIT; }
};

Bytes build_frame(uint16_t command, uint8_t seq, const Bytes& payload, uint8_t key_type,
                  uint8_t flags = FLAGS_REQUEST);
// False for a short frame, a wrong first byte, a length that disagrees, or a bad checksum.
bool parse_frame(const Bytes& raw, Frame& out);

// The scale sends at most 20 bytes per notification, so a frame arrives in pieces.
class Assembler {
  public:
    void push(const uint8_t* data, size_t len);
    bool pop(Bytes& raw);  // one complete frame, if there is one
    void clear() { buf_.clear(); }

  private:
    Bytes buf_;
};

// ---------------------------------------------------------------- key agreement
uint32_t modpow(uint32_t base, uint32_t exp, uint32_t mod);
bool is_prime(uint32_t n);
// K1 = SHA-256(decimal(shared) "," reversed MAC)[:16]
void derive_k1(uint32_t shared, const uint8_t mac_reversed[6], uint8_t k1[16]);

struct DhParams {
    uint16_t prime;  // random prime, 40000..46340
    uint8_t base;    // 10..100
    uint8_t priv;    // 5..20
};
DhParams random_dh(uint32_t (*rng)());

// ---------------------------------------------------------------- session
// One per connection. Nothing here outlives a disconnect: call start() again.
class Session {
  public:
    enum class State { Idle, AwaitKey, AwaitBind, Ready, Failed };
    enum class Result {
        Ignored,   // not for us, or undecryptable
        SendBind,  // `out` is the 0x4202 frame to write
        Ready,     // handshake complete; weights follow unasked
        Failed,    // the scale refused; disconnect
        Payload,   // `out` is the decrypted payload of `frame`
    };

    // Returns the 0x4201 frame to write. `mac_reversed` is the scale's MAC, last
    // byte first, exactly as it sits in the advertisement's manufacturer data.
    Bytes start(const uint8_t mac_reversed[6], const DhParams& dh, const uint8_t session_iv[16],
                uint32_t unix_time, uint8_t timezone_byte);
    Result handle(const Frame& frame, Bytes& out);
    // An encrypted request (tare, set unit ...). Only once Ready.
    Bytes command(uint16_t command, const Bytes& payload = {});
    State state() const { return state_; }
    const uint8_t* k1() const { return k1_; }

  private:
    State state_ = State::Idle;
    uint8_t mac_[6] = {};
    uint8_t k1_[16] = {};
    uint8_t iv_[16] = {};
    DhParams dh_ = {};
    uint8_t seq_ = 0;
};

// ---------------------------------------------------------------- weight
struct Measurement {
    bool negative = false;
    uint32_t raw = 0;    // magnitude: tenths of a gram in grams, hundredths in ounces
    uint16_t unit = 0;
    bool stable = false;
    bool grams() const { return unit == UNIT_GRAMS; }
    int32_t decigrams() const { return negative ? -static_cast<int32_t>(raw) : static_cast<int32_t>(raw); }
};
// The 0xA187 payload, and the first 7 bytes of a 0xA188 reply.
bool decode_measurement(const Bytes& payload, Measurement& out);

// Turns eleven readings a second into one event per settled weight.
class WeightFilter {
  public:
    static constexpr uint32_t HOLD_MS = 400;        // a settled value must last this long
    static constexpr uint32_t ZERO_SETTLE_MS = 1000; // the stable flag is unreliable at an empty zero

    // True when `decigrams` is a newly settled weight that has not been reported.
    bool feed(const Measurement& m, uint32_t now_ms, int32_t& decigrams);
    void reset() { *this = WeightFilter(); }

  private:
    bool have_value_ = false, have_settled_ = false, have_reported_ = false;
    int32_t value_ = 0, reported_ = 0;
    uint32_t value_since_ = 0, settled_since_ = 0;
};

}  // namespace vsv3
