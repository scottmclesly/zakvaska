// Where readings and photographs go: src/out.cpp's route, USB serial or the
// next post to Zakvaska over Wi-Fi. Nothing here talks to the network itself.
#pragma once

#include <cstdint>
#include <string>

#include "boxline.h"
#include "camera.h"

namespace transport {

void loop(uint32_t now);

// One event line, by the route in use. Dropped, not waited for, if USB has
// nobody listening.
void say(const std::string& line);

void send_reading(const boxline::Reading& reading);

// Whether a photograph taken now would have somewhere to go: the last one
// has finished going out.
bool wants_image();

// Takes the frame and hands it back to the camera when its last chunk has
// gone, a chunk per pass of loop().
void send_image(camera::Frame& frame, uint32_t now);

}  // namespace transport
