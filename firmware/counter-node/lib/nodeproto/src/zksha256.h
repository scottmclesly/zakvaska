// SHA-256, a piece at a time: for an image far larger than the node's RAM,
// read back from the slot it was written to. Plain C++, tested on the host
// against the published vectors, so it does not depend on which crypto
// library the chip's SDK ships this year.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

namespace zksha256 {

class Sha256 {
   public:
    Sha256() { reset(); }
    void reset();
    void update(const uint8_t* data, size_t len);
    void finish(uint8_t out[32]);
    std::string finish_hex();  // 64 lower-case digits

   private:
    void block(const uint8_t* p);
    uint32_t h_[8];
    uint8_t buf_[64];
    size_t fill_;
    uint64_t total_;
};

}  // namespace zksha256
