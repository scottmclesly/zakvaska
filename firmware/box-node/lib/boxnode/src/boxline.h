// Every line the box node says, and the body it POSTs, built from plain
// values. Plain C++, tested on the host: what Zakvaska and the bridge parse
// is decided here and nowhere else.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

#include "probes.h"

namespace boxline {

struct Probe {
    uint8_t rom[probes::ROM_LEN];
    float celsius;
};

struct Reading {
    uint32_t ts = 0;         // milliseconds since boot: the node has no clock
    bool has_air = false;    // the air sensor answered, checksums and all
    float air_c = 0;
    float rh = 0;
    bool has_co2 = false;    // only an SCD4x measures it
    uint16_t co2_ppm = 0;
    std::vector<Probe> probes;  // only the probes that read
};

// A number with exactly two decimals, rounded half away from zero, never
// "-0.00". Done in whole hundredths so it reads the same on every libc.
std::string fixed2(double value);

// The POST body:
//   {"device":"box-node","ts":123,"air_c":24.31,"rh":61.20,"co2_ppm":612,"probes":{"28ff...":24.06}}
// `air_c` and `rh` are left out when the air sensor did not answer, and
// `co2_ppm` unless it is a sensor that measures it. `probes` is
// always there, empty if nothing read. A probe whose value is not plausible
// (probes::plausible) is left out here too, whatever the caller passed.
std::string reading_body(const std::string& device, const Reading& reading);

// The same reading as a serial line: the body with "type":"box" in front.
std::string reading_line(const std::string& device, const Reading& reading);

// `air` is the air sensor found (airsensor::name: "sht4x", ... or "absent").
std::string hello_line(const std::string& node, const std::string& fw, const std::string& board, bool camera_ok,
                       const std::string& air, size_t probe_count);

// What answered on the I2C bus at boot, as two lower-case hex digits each:
//   {"type":"i2c","found":["38","44"],"ts":123}
std::string i2c_line(const std::vector<uint8_t>& found, uint32_t ts);

// {"type":"status","state":"wifi_up","ts":123}
std::string status_line(const std::string& state, uint32_t ts);
// {"type":"status","state":"post_failed","what":"image","code":-1,"ts":123}
std::string status_line(const std::string& state, const std::string& what, int code, uint32_t ts);
// {"type":"status","state":"probes","count":4,"ts":123}
std::string count_line(const std::string& state, size_t count, uint32_t ts);

// A photograph over serial, when there is no Wi-Fi:
//   {"type":"image","id":7,"bytes":183422,"chunks":60}
//   {"type":"chunk","id":7,"i":0,"b64":"..."}        one per chunk, in order
//   {"type":"image_end","id":7,"crc":"0a1b2c3d"}     CRC-32 of the raw JPEG
std::string image_line(uint32_t id, size_t bytes, size_t chunk_bytes);
std::string chunk_line(uint32_t id, size_t index, const uint8_t* data, size_t len);
std::string image_end_line(uint32_t id, uint32_t crc);

}  // namespace boxline
