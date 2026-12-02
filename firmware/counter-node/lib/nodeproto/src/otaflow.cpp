#include "otaflow.h"

namespace otaflow {

const char* name(Verdict v) {
    switch (v) {
        case Verdict::Ok: return "ok";
        case Verdict::TooBig: return "too_big";
        case Verdict::Busy: return "busy";
        case Verdict::Order: return "order";
        case Verdict::NoOta: return "no_ota";
        case Verdict::BadRequest: return "bad_request";
    }
    return "bad_request";
}

uint32_t window_for(uint32_t rx_buffer, uint32_t chunk) {
    const uint32_t window = (rx_buffer - rx_buffer / 4) / line_max(chunk);
    return window < WINDOW_MAX ? window : WINDOW_MAX;
}

Verdict OtaFlow::begin(uint32_t size, uint32_t slot_size, bool other_busy, uint32_t now_ms) {
    if (slot_size == 0) return Verdict::NoOta;
    if (other_busy || is_opening() || (active_ && now_ms - last_ms_ < ABANDON_MS)) return Verdict::Busy;
    if (size == 0) return Verdict::BadRequest;
    if (size > slot_size) return Verdict::TooBig;
    active_ = true;
    opening_ = false;
    size_ = size;
    received_ = 0;
    next_ = 0;
    last_ms_ = now_ms;
    return Verdict::Ok;
}

Verdict OtaFlow::chunk(uint32_t index, uint32_t len, uint32_t now_ms) {
    if (!active_) return Verdict::BadRequest;
    if (opening_) return Verdict::Busy;
    // Out of turn is never written, whichever side of the wanted piece it
    // falls: the host goes back to want() and sends on from there.
    if (index != next_) return Verdict::Order;
    // Every piece is CHUNK bytes but the last, which is what is left.
    const uint32_t left = size_ - received_;
    if (left == 0) return Verdict::Order;
    if (len != (left < CHUNK ? left : CHUNK)) return Verdict::BadRequest;
    last_ms_ = now_ms;
    return Verdict::Ok;
}

void OtaFlow::wrote(uint32_t len) {
    received_ += len;
    next_++;
}

void OtaFlow::opened(uint32_t now_ms) {
    opening_ = false;
    last_ms_ = now_ms;
}

Verdict OtaFlow::end() const {
    if (!active_) return Verdict::BadRequest;
    if (opening_) return Verdict::Busy;
    return received_ == size_ ? Verdict::Ok : Verdict::Order;
}

bool OtaFlow::abandoned(uint32_t now_ms) {
    if (!active_ || opening_ || now_ms - last_ms_ < ABANDON_MS) return false;
    active_ = false;
    return true;
}

void Prover::begin(bool pending, uint32_t limit_ms, bool never) {
    pending_ = pending;
    limit_ms_ = limit_ms;
    never_ = never;
    rolled_ = false;
}

Prover::Act Prover::keep() {
    if (!pending_ || never_ || rolled_) return Act::None;
    pending_ = false;
    return Act::Keep;
}

Prover::Act Prover::hello_answered(bool networks_stored) { return networks_stored ? Act::None : keep(); }

Prover::Act Prover::post_succeeded() { return keep(); }

Prover::Act Prover::tick(uint32_t ms_since_boot) {
    if (!pending_ || rolled_ || ms_since_boot < limit_ms_) return Act::None;
    rolled_ = true;
    return Act::RollBack;
}

}  // namespace otaflow
