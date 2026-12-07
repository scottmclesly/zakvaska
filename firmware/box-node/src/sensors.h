// The air sensor on I2C and the DS18B20 probes on one 1-Wire pin, never blocking.
#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

#include "boxline.h"

namespace sensors {

// Starts both buses, finds the air sensor and searches for probes.
void begin();

// Call on every pass of loop(). True on the pass a reading is complete, with
// it in `out`: the air sensor if it answered, and every probe that read.
bool loop(uint32_t now, boxline::Reading& out);

// Every address 0x08..0x77 that acknowledged when begin() looked.
const std::vector<uint8_t>& i2c_found();

bool i2c_bus_ok();        // both lines were high when the bus was last looked at
bool air_present();       // the air sensor answered the last time it was asked
const char* air_name();   // which one: "sht4x", "sht3x", "aht20", "scd4x" or "absent"

size_t probe_count();     // probes found by the last search of the bus

}  // namespace sensors
