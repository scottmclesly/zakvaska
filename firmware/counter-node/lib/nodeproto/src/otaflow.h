// A firmware image arriving in pieces over USB, and whether a new image has
// proved itself (docs/node-protocol.md, section 5).
//
// Plain C++, tested on the host. Nothing here touches flash: OtaFlow says
// which piece is wanted next and when the whole has arrived; Prover says
// when to keep a new image and when to go back. src/ota.cpp does both.
#pragma once

#include <cstddef>
#include <cstdint>

namespace otaflow {

// One flash sector to a piece: a write never straddles two.
constexpr uint32_t CHUNK = 4096;
constexpr uint32_t ABANDON_MS = 30000;
// The most pieces a host is ever told it may have unanswered.
constexpr uint32_t WINDOW_MAX = 8;

// The longest line a piece of `chunk` bytes makes: its base64, the JSON
// around it with room for a ten-digit index, and the newline.
constexpr uint32_t line_max(uint32_t chunk) { return (chunk + 2) / 3 * 4 + 48; }

// How many pieces a host may have sent and not yet had answered, given the
// size of the USB receive buffer. That buffer drops what it has no room for
// and says nothing, so a full window has to fit in three quarters of it.
// 0 when not even one line does: then no window is offered at all, and the
// host sends one piece at a time, slowly, as it did for 0.5.0.
uint32_t window_for(uint32_t rx_buffer, uint32_t chunk = CHUNK);

enum class Verdict {
    Ok,
    TooBig,      // larger than the spare slot
    Busy,        // an update is already under way
    Order,       // not the piece that is wanted: see want()
    NoOta,       // no second slot to write to
    BadRequest,  // a piece of the wrong length, or with no update begun
};
const char* name(Verdict v);

class OtaFlow {
   public:
    // `slot_size` is the spare slot's, 0 when there is none. `other_busy`:
    // an update by the other way (Wi-Fi) is running.
    Verdict begin(uint32_t size, uint32_t slot_size, bool other_busy, uint32_t now_ms);

    // Piece `index` of `len` bytes. Ok means: write it, then call wrote().
    Verdict chunk(uint32_t index, uint32_t len, uint32_t now_ms);
    void wrote(uint32_t len);

    // The slot is being erased, which takes seconds and is done off the
    // loop: from opening() until opened() nothing is taken (Busy), and the
    // 30 s do not run. They start when the slot is ready for the first piece.
    void opening() { opening_ = true; }
    void opened(uint32_t now_ms);
    bool is_opening() const { return active_ && opening_; }

    // Ok only when every byte has arrived.
    Verdict end() const;

    // Over, one way or the other.
    void finish() { active_ = opening_ = false; }
    // True once, when 30 s have passed without a piece.
    bool abandoned(uint32_t now_ms);

    bool active() const { return active_; }
    uint32_t want() const { return next_; }
    uint32_t received() const { return received_; }
    uint32_t size() const { return size_; }

   private:
    bool active_ = false, opening_ = false;
    uint32_t size_ = 0, received_ = 0, next_ = 0, last_ms_ = 0;
};

// "Proving a new image". A pending image is kept once it has joined Wi-Fi
// and had a 2xx from the server; a node with no network stored cannot do
// that, so for it alone answering a hello over USB counts. Neither within
// the limit: back to the image before.
class Prover {
   public:
    enum class Act { None, Keep, RollBack };

    // `pending`: the bootloader is still waiting on this image. `never`: a
    // test image that is built to fail (it never keeps itself).
    void begin(bool pending, uint32_t limit_ms, bool never = false);

    Act hello_answered(bool networks_stored);
    Act post_succeeded();
    Act tick(uint32_t ms_since_boot);

    bool pending() const { return pending_; }

   private:
    Act keep();
    bool pending_ = false, never_ = false, rolled_ = false;
    uint32_t limit_ms_ = 0;
};

}  // namespace otaflow
