// The DS18B20 probes: what a probe is called, and whether what it said is a
// temperature. Plain C++, tested on the host. The 1-Wire bus itself is in
// src/sensors.cpp.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

namespace probes {

constexpr size_t ROM_LEN = 8;

// A probe is known by the 64-bit ROM address lasered into it, in the order
// it comes off the bus (family code first, CRC last), as 16 lower-case hex
// digits: "28ff641e0f3c4a11". Zakvaska is told nothing else about which
// probe is which; which jar each one sits in is decided there.
std::string rom_hex(const uint8_t rom[ROM_LEN]);

// Two numbers a DS18B20 gives that are not temperatures:
//   -127   the library's answer when the probe did not reply (unplugged,
//          or a bad checksum on the wire);
//   85.0   what is in the probe's register at power-up, before its first
//          conversion has finished. It also comes back when a probe browns
//          out and restarts mid-run.
// 85.0 exactly is refused always, not only just after boot: nothing in a
// proofing box is at 85 degrees, and a probe that has just been plugged in is
// "right after power-up" whenever that happens. Anything outside the part's
// own range (-55..125) or not a number is refused as well.
bool plausible(float celsius);

}  // namespace probes
