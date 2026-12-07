// The air sensor, whichever one is on the cable. The box was built for an
// SHT45, but the one glued in is a Grove module of unknown model, so the node
// finds out at boot from what answers on the bus and reads that.
//
// Plain C++, tested on the host. The I2C itself is in src/sensors.cpp; this
// file only says which sensor an address means, what to send it, how long
// to wait, and what its reply says.
//
//   kind    address      ask                  wait    reply
//   sht4x   0x44 / 0x45  FD                   10 ms   T(2) crc RH(2) crc
//   sht3x   0x44 / 0x45  24 00                20 ms   T(2) crc RH(2) crc
//   aht20   0x38         AC 33 00             85 ms   status RH(20 bits) T(20 bits) crc
//   dht22   not I2C: one data wire on PIN_DHT (the Grove DHT22/AM2302's yellow).
//           Pulled low 2 ms, it answers 40 bits: RH x10 (2), T x10 (2, top
//           bit the sign), and a byte that is the sum of the four.
//
// 0x44 is either an SHT4x or an SHT3x; they take different commands and
// nothing harmful is said to the wrong one (an SHT3x ignores a lone FD, an
// SHT4x NACKs 24 00), so the node tries SHT4x first and falls back.
//
// Every command here is a measurement or a read. None writes a setting, a
// calibration or anything kept by the sensor.
#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace airsensor {

enum class Kind { NONE, SHT4X, SHT3X, AHT20, DHT22 };

const char* name(Kind kind);  // "sht4x", ... ; "absent" for NONE

constexpr size_t DHT_BYTES = 5;

struct Candidate {
    Kind kind;
    uint8_t address;
};

// The sensors worth trying, in order, from what answered a bus scan.
std::vector<Candidate> candidates(const std::vector<uint8_t>& found);

struct Command {
    uint8_t bytes[3];
    size_t len;
    unsigned wait_ms;    // from sending it to reading the reply
    size_t reply_len;
};
Command measure(Kind kind);

// 0x62 is never a candidate: it is the Grove Vision AI V2 the XIAO sits on
// (so an SCD4x, which also lives there, cannot be used with it), and 0x28 is
// that board's too.

struct Reading {
    float air_c = 0;
    float rh = 0;
};

// Sensirion's word checksum: CRC-8, poly 0x31, from 0xFF.
uint8_t crc8(const uint8_t* data, size_t len);

// False if a checksum is wrong, the sensor said it was still busy, or the
// figures are outside what it can measure: half a reading is not reported.
bool parse(Kind kind, const uint8_t* reply, size_t len, Reading& out);

}  // namespace airsensor
