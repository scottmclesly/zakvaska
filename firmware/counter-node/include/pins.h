// The only board-specific code in the project: one pins file per target,
// in include/pins/. Everything else is the same on every board. PIN_BOOT is
// the board's BOOT button (to ground when pressed): held for five seconds it
// forgets the Wi-Fi networks. PIN_LED_STICK is the LED stick's data line, or
// -1 for none; HAS_TAP_TAG says whether an ST25DV is looked for on the bus.
#pragma once

#if defined(CONFIG_IDF_TARGET_ESP32C6)
#include "pins/esp32c6.h"
#elif defined(CONFIG_IDF_TARGET_ESP32C3)
#include "pins/esp32c3.h"
#elif defined(CONFIG_IDF_TARGET_ESP32S3)
#include "pins/esp32s3.h"
#elif defined(CONFIG_IDF_TARGET_ESP32C5)
#include "pins/esp32c5.h"
#else
#error "Add this board's pins to include/pins/"
#endif
