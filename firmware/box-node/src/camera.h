// The camera: one JPEG at a time, held in PSRAM. Either the Grove Vision AI
// V2 the XIAO sits on (CAMERA_VISION_AI, the box's) or a Sense board's OV5640.
#pragma once

#include <cstddef>
#include <cstdint>

namespace camera {

struct Frame {
    const uint8_t* data = nullptr;
    size_t len = 0;
    void* handle = nullptr;  // the driver's own frame buffer, for release()
};

// True if the camera started. A board with no camera says no and the node
// carries on; call again later to try once more.
bool begin();
bool ready();

// One photograph, after CAMERA_WARMUP_FRAMES thrown away. False if the camera
// gave nothing, in which case it is shut down and ready() turns false. A
// frame that was given must be handed back with release().
bool capture(Frame& out);
void release(Frame& frame);

}  // namespace camera
