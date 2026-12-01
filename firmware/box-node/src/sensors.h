// The SHT45 on I2C and the DS18B20 probes on one 1-Wire pin, never blocking.
#pragma once

#include <cstddef>
#include <cstdint>

#include "boxline.h"

namespace sensors {

// Starts both buses, looks for the SHT45 and searches for probes.
void begin();

// Call on every pass of loop(). True on the pass a reading is complete, with
// it in `out`: the SHT45 if it answered, and every probe that read.
bool loop(uint32_t now, boxline::Reading& out);

bool sht45_present();     // it answered the last time it was asked
size_t probe_count();     // probes found by the last search of the bus

}  // namespace sensors
