// Where readings and photographs go: USB serial always, and Zakvaska over
// Wi-Fi when USE_WIFI is 1. Nothing comes back the other way: this file
// never reads the serial port and opens no listening socket.
#pragma once

#include <cstdint>
#include <string>

#include "boxline.h"
#include "camera.h"

namespace transport {

void begin();
void loop(uint32_t now);

// One line on USB serial. Dropped, not waited for, if nobody is listening.
void say(const std::string& line);

// The reading as a serial line, and POSTed if there is Wi-Fi.
void send_reading(const boxline::Reading& reading);

// Whether a photograph taken now would have somewhere to go: Wi-Fi is up,
// or (serial only) the last one has finished going out.
bool wants_image();

// Takes the frame and hands it back to the camera when done: at once over
// Wi-Fi, a chunk per pass of loop() over serial.
void send_image(camera::Frame& frame, uint32_t now);

}  // namespace transport
