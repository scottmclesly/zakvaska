// The Grove Vision AI V2, which the XIAO sits on: Seeed's SSCMA firmware,
// spoken to over I2C at 0x62. Plain C++, tested on the host; the I2C itself
// is in src/camera_vision.cpp.
//
// Every I2C transfer is a frame: 0x10 (transport), a command, a 16-bit
// big-endian length, that many bytes, and a two-byte checksum the firmware
// sends as zeros. The commands are AVAILABLE (0x03: how many bytes it has
// for us, two bytes back), READ (0x01: up to 250 of them) and WRITE (0x02:
// up to 250 bytes of an AT line). Over that runs the same AT protocol as its
// USB port: "AT+SAMPLE=1\r\n" in, replies as "\r{...}\n" JSON, one of them
// carrying the JPEG as base64 in "image".
//
// Only two AT lines are ever sent: SENSOR_640 (picks the 640x480 mode of the
// camera already enabled) and SAMPLE (one frame, no model run). Neither
// writes a model, flash or anything kept.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace sscma {

constexpr uint8_t ADDRESS = 0x62;
constexpr uint8_t TRANSPORT = 0x10;
constexpr uint8_t CMD_READ = 0x01;
constexpr uint8_t CMD_WRITE = 0x02;
constexpr uint8_t CMD_AVAILABLE = 0x03;
constexpr size_t MAX_PAYLOAD = 250;

constexpr const char* SENSOR_640 = "AT+SENSOR=1,1,2\r\n";
constexpr const char* SAMPLE = "AT+SAMPLE=1\r\n";

// The bytes of one transfer: header, payload (if any), two zero checksum bytes.
std::vector<uint8_t> frame(uint8_t cmd, uint16_t len, const uint8_t* payload = nullptr);

// Takes every complete "\r{...}\n" reply off the front of `buffer` (and any
// junk before one), and leaves an incomplete one there for next time.
std::vector<std::string> take_replies(std::string& buffer);

// From one reply: the base64 of the image if it is a SAMPLE event (type 1)
// with one, else empty.
std::string sample_image(const std::string& reply);

}  // namespace sscma
