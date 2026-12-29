// Aiming: for a few minutes the camera photographs every few seconds, so
// whoever is placing the jars, the tubes or the lens sees what the camera
// sees. Zakvaska asks for it with the one line the box node takes from an
// answer to its posts:
//
//   aim <seconds>     photograph every AIM_EVERY_MS for this long (0 stops)
//
// Plain C++, tested on the host. It changes how often a photograph is taken
// and nothing else, and it always runs out by itself.
#pragma once

#include <cstdint>
#include <string>

namespace aim {

// The longest one line may ask for. Asked again, it starts again.
constexpr uint32_t MAX_SECONDS = 900;

// The seconds an `aim` line asks for, MAX_SECONDS at most; -1 when the line
// is not an aim line at all (anything else the server sends is not for us).
int32_t parse(const std::string& line);

}  // namespace aim
