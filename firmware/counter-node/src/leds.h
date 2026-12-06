// The LED stick (ten WS2813 Mini on one data line, PIN_LED_STICK).
//
// What it shows is the app's to say, as `led ...` host lines (lib/ledbar);
// this only draws it. A line not renewed for LED_STALE_MS is dropped and the
// stick goes dark, so a Zakvaska that stops, or a node that loses it, never
// leaves a feed's bar lit on the counter. Every colour is capped at
// LED_BRIGHTNESS (config.h), about a quarter of full.
#pragma once

#include <cstdint>
#include <string>

namespace leds {
void begin();
// A host line starting "led ". False if it was not one this takes.
bool line(const std::string& line);
void loop(uint32_t now_ms);
}  // namespace leds
