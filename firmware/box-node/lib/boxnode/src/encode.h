// What a photograph needs to go down a serial line: base64, a CRC-32 so the
// other end knows it has the whole thing, and how many chunks that is.
// Plain C++, tested on the host.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace encode {

// Standard base64 (RFC 4648), with '=' padding.
std::string base64(const uint8_t* data, size_t len);

// The other way. False on anything that is not base64 (a stray character,
// a length that is not a multiple of four); `out` is then left empty.
bool base64_decode(const std::string& text, std::vector<uint8_t>& out);

// CRC-32 as zlib, PNG and Python's zlib.crc32 have it (reflected, polynomial
// 0xEDB88320). "123456789" gives 0xcbf43926. Pass the last result back in as
// `crc` to carry on over more data.
uint32_t crc32(const uint8_t* data, size_t len, uint32_t crc = 0);

// Eight lower-case hex digits.
std::string hex32(uint32_t value);

// How many chunks `bytes` makes at `chunk_bytes` each, and how long chunk
// `index` is: all full but possibly the last. Nothing makes no chunks.
size_t chunk_count(size_t bytes, size_t chunk_bytes);
size_t chunk_len(size_t bytes, size_t chunk_bytes, size_t index);

}  // namespace encode
