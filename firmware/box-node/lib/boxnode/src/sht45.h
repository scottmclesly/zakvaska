// The SHT45's arithmetic: the checksum on each word it sends, and what the
// words mean. Plain C++, tested on the host (pio test -e native). The I2C
// itself is in src/sensors.cpp.
//
// Sensirion SHT4x datasheet: one command byte, then six bytes back:
//   T msb, T lsb, CRC, RH msb, RH lsb, CRC
#pragma once

#include <cstddef>
#include <cstdint>

namespace sht45 {

constexpr uint8_t CMD_MEASURE_HIGH = 0xFD;  // high repeatability, 8.3 ms at most
constexpr unsigned MEASURE_MS = 10;
constexpr size_t REPLY_LEN = 6;

// CRC-8, polynomial 0x31, starting from 0xFF, no reflection, no final XOR.
// The datasheet's example: 0xBE 0xEF gives 0x92.
uint8_t crc8(const uint8_t* data, size_t len);

float temperature_c(uint16_t raw);  // -45 + 175 * raw / 65535
// -6 + 125 * raw / 65535, held to 0..100: the sensor's own scale runs a
// little past both ends and the datasheet says to clip it.
float humidity(uint16_t raw);

struct Reading {
    float air_c = 0;
    float rh = 0;
};

// False if either word's checksum is wrong: half a reading is not reported.
bool parse(const uint8_t reply[REPLY_LEN], Reading& out);

}  // namespace sht45
