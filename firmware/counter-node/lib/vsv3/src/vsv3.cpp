#include "vsv3.h"

#include <cstdio>
#include <cstring>

namespace vsv3 {

// ---------------------------------------------------------------- padding
Bytes encrypt(const uint8_t key[16], const uint8_t iv[16], const Bytes& plain) {
    if (plain.empty()) return {};
    const uint8_t pad = 16 - plain.size() % 16;
    Bytes padded(plain);
    padded.insert(padded.end(), pad, pad);
    Bytes out(padded.size());
    if (!aes128_cbc(true, key, iv, padded.data(), padded.size(), out.data())) return {};
    return out;
}

bool decrypt(const uint8_t key[16], const uint8_t iv[16], const Bytes& cipher, Bytes& plain) {
    plain.clear();
    if (cipher.empty()) return true;
    if (cipher.size() % 16) return false;
    Bytes out(cipher.size());
    if (!aes128_cbc(false, key, iv, cipher.data(), cipher.size(), out.data())) return false;
    const uint8_t pad = out.back();
    if (pad < 1 || pad > 16) return false;
    for (size_t i = out.size() - pad; i < out.size(); i++)
        if (out[i] != pad) return false;
    out.resize(out.size() - pad);
    plain = out;
    return true;
}

bool self_test() {
    static const uint8_t mac[6] = {0x05, 0xe0, 0x15, 0x08, 0xea, 0xce};
    static const uint8_t want_k1[16] = {0xca, 0xe4, 0x0b, 0xb1, 0xe8, 0xcf, 0xbb, 0xe9,
                                        0x17, 0x41, 0x96, 0xc1, 0x15, 0x73, 0xe0, 0x10};
    // 518.0 g, stable, under that K1 and the IV 00..0f
    static const uint8_t cipher[16] = {0xae, 0x73, 0xb6, 0xaa, 0xa4, 0x93, 0x28, 0x89,
                                       0xc2, 0x7d, 0x09, 0x02, 0x79, 0xa5, 0x04, 0x3e};
    static const uint8_t want_plain[7] = {0x00, 0x3c, 0x14, 0x00, 0x02, 0x00, 0x01};
    uint8_t k1[16], iv[16];
    for (int i = 0; i < 16; i++) iv[i] = i;
    derive_k1(modpow(26808, 13, 44071), mac, k1);
    if (memcmp(k1, want_k1, 16) != 0) return false;
    Bytes plain;
    if (!decrypt(k1, iv, Bytes(cipher, cipher + 16), plain)) return false;
    if (plain.size() != 7 || memcmp(plain.data(), want_plain, 7) != 0) return false;
    const Bytes again = encrypt(k1, iv, plain);
    return again.size() == 16 && memcmp(again.data(), cipher, 16) == 0;
}

// ---------------------------------------------------------------- frames
Bytes build_frame(uint16_t command, uint8_t seq, const Bytes& payload, uint8_t key_type, uint8_t flags) {
    const uint16_t length = 5 + payload.size();
    Bytes f(11 + payload.size(), 0);
    f[0] = 0xA5;
    f[1] = flags;
    f[2] = seq;
    f[3] = length & 0xFF;
    f[4] = length >> 8;
    f[6] = 1;  // command version
    f[7] = command & 0xFF;
    f[8] = command >> 8;
    f[9] = 0;  // sub-index
    f[10] = key_type;
    if (!payload.empty()) memcpy(&f[11], payload.data(), payload.size());
    uint8_t sum = 0;
    for (uint8_t b : f) sum += b;
    f[5] = 0xFF - sum;  // every byte of a frame sums to 0xFF
    return f;
}

bool parse_frame(const Bytes& raw, Frame& out) {
    if (raw.size() < 11 || raw[0] != 0xA5) return false;
    if (raw.size() != static_cast<size_t>(raw[3] | raw[4] << 8) + 6) return false;
    uint8_t sum = 0;
    for (uint8_t b : raw) sum += b;
    if (sum != 0xFF) return false;
    out.flags = raw[1];
    out.seq = raw[2];
    out.command = raw[7] | raw[8] << 8;
    out.key_type = raw[10];
    out.payload.assign(raw.begin() + 11, raw.end());
    return true;
}

void Assembler::push(const uint8_t* data, size_t len) {
    if (buf_.size() + len > 4096) buf_.clear();  // lost sync beyond repair; start again
    buf_.insert(buf_.end(), data, data + len);
}

bool Assembler::pop(Bytes& raw) {
    for (;;) {
        size_t start = 0;
        while (start < buf_.size() && buf_[start] != 0xA5) start++;
        buf_.erase(buf_.begin(), buf_.begin() + start);
        if (buf_.size() < 6) return false;
        const size_t total = static_cast<size_t>(buf_[3] | buf_[4] << 8) + 6;
        if (total < 11 || total > 2048) {  // not a real header: skip this 0xA5
            buf_.erase(buf_.begin());
            continue;
        }
        if (buf_.size() < total) return false;
        raw.assign(buf_.begin(), buf_.begin() + total);
        buf_.erase(buf_.begin(), buf_.begin() + total);
        return true;
    }
}

// ---------------------------------------------------------------- key agreement
uint32_t modpow(uint32_t base, uint32_t exp, uint32_t mod) {
    uint64_t result = 1, b = base % mod;
    while (exp) {
        if (exp & 1) result = result * b % mod;
        b = b * b % mod;
        exp >>= 1;
    }
    return static_cast<uint32_t>(result);
}

bool is_prime(uint32_t n) {
    if (n < 2) return false;
    for (uint32_t d = 2; d * d <= n; d++)
        if (n % d == 0) return false;
    return true;
}

void derive_k1(uint32_t shared, const uint8_t mac_reversed[6], uint8_t k1[16]) {
    uint8_t material[24];
    const int digits = snprintf(reinterpret_cast<char*>(material), 12, "%lu,", static_cast<unsigned long>(shared));
    memcpy(material + digits, mac_reversed, 6);
    uint8_t digest[32];
    sha256(material, digits + 6, digest);
    memcpy(k1, digest, 16);
}

DhParams random_dh(uint32_t (*rng)()) {
    DhParams dh;
    do {
        dh.prime = 40000 + rng() % 6341;  // 40000..46340
    } while (!is_prime(dh.prime));
    dh.base = 10 + rng() % 91;  // 10..100
    dh.priv = 5 + rng() % 16;   // 5..20
    return dh;
}

// ---------------------------------------------------------------- session
Bytes Session::start(const uint8_t mac_reversed[6], const DhParams& dh, const uint8_t session_iv[16],
                     uint32_t unix_time, uint8_t timezone_byte) {
    memcpy(mac_, mac_reversed, 6);
    memcpy(iv_, session_iv, 16);
    dh_ = dh;
    seq_ = 0;
    const uint16_t pub = modpow(dh.base, dh.priv, dh.prime);
    Bytes p;
    for (int i = 0; i < 4; i++) p.push_back(unix_time >> (8 * i));
    p.push_back(timezone_byte);
    p.push_back(6);
    p.insert(p.end(), mac_, mac_ + 6);
    p.push_back(dh.prime & 0xFF);
    p.push_back(dh.prime >> 8);
    p.push_back(dh.base);
    p.push_back(pub & 0xFF);
    p.push_back(pub >> 8);
    state_ = State::AwaitKey;
    return build_frame(CMD_KEY, seq_++, p, 0);
}

Session::Result Session::handle(const Frame& frame, Bytes& out) {
    out.clear();
    if (state_ == State::AwaitKey) {
        if (frame.command != CMD_KEY || !frame.is_reply()) return Result::Ignored;
        const Bytes& p = frame.payload;  // status, 6, mac[6], public[2]
        if (p.size() < 10 || p[0] != 0 || p[1] != 6 || memcmp(&p[2], mac_, 6) != 0) {
            state_ = State::Failed;
            return Result::Failed;
        }
        const uint32_t shared = modpow(p[8] | p[9] << 8, dh_.priv, dh_.prime);
        derive_k1(shared, mac_, k1_);
        Bytes bind{12};
        bind.insert(bind.end(), mac_, mac_ + 6);
        bind.push_back(16);
        bind.insert(bind.end(), iv_, iv_ + 16);
        const uint8_t zero_iv[16] = {};  // the bind alone is encrypted under a zero IV
        out = build_frame(CMD_BIND, seq_++, encrypt(k1_, zero_iv, bind), 1);
        state_ = State::AwaitBind;
        return Result::SendBind;
    }
    if (state_ != State::AwaitBind && state_ != State::Ready) return Result::Ignored;

    Bytes plain = frame.payload;
    if (frame.key_type == 1 && !decrypt(k1_, iv_, frame.payload, plain)) return Result::Ignored;
    if (state_ == State::AwaitBind) {
        if (frame.command != CMD_BIND || !frame.is_reply()) return Result::Ignored;
        state_ = (!plain.empty() && plain[0] == 0) ? State::Ready : State::Failed;
        return state_ == State::Ready ? Result::Ready : Result::Failed;
    }
    out = plain;
    return Result::Payload;
}

Bytes Session::command(uint16_t command, const Bytes& payload) {
    if (state_ != State::Ready) return {};
    return build_frame(command, seq_++, encrypt(k1_, iv_, payload), 1);
}

// ---------------------------------------------------------------- weight
bool decode_measurement(const Bytes& p, Measurement& out) {
    if (p.size() < 7) return false;
    out.negative = p[0] == 1;
    out.raw = p[1] | p[2] << 8 | static_cast<uint32_t>(p[3]) << 16;
    out.unit = p[4] | p[5] << 8;
    out.stable = p[6] == 1;
    return true;
}

bool WeightFilter::feed(const Measurement& m, uint32_t now_ms, int32_t& decigrams) {
    const int32_t v = m.decigrams();
    if (!have_value_ || v != value_) {
        have_value_ = true;
        value_ = v;
        value_since_ = now_ms;
        have_settled_ = false;
    }
    // The scale's own flag, except at zero, where an empty platform can sit at
    // 0.0 with the flag clear for as long as it likes.
    const bool settled = m.stable || (v == 0 && now_ms - value_since_ >= ZERO_SETTLE_MS);
    if (!settled) {
        have_settled_ = false;
        return false;
    }
    if (!have_settled_) {
        have_settled_ = true;
        settled_since_ = now_ms;
    }
    if (now_ms - settled_since_ < HOLD_MS) return false;
    if (have_reported_ && reported_ == v) return false;
    have_reported_ = true;
    reported_ = v;
    decigrams = v;
    return true;
}

}  // namespace vsv3
