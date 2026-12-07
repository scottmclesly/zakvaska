#include "camera.h"

#include <Arduino.h>

#include "config.h"
#include "pins.h"

// The OV5640 on a XIAO ESP32-S3 Sense board. The box's own camera is the
// Grove Vision AI V2's instead: that one is src/camera_vision.cpp.
#if USE_CAMERA && !CAMERA_VISION_AI
#include <esp_camera.h>

namespace camera {

namespace {
bool up = false;
}

bool begin() {
    if (up) return true;
    // A UXGA frame buffer is several hundred kB and only fits in PSRAM. With
    // none (a build that lost the memory type, or a board that is not a
    // Sense) the driver would try internal RAM and take the heap down.
    if (!psramFound()) return false;

    camera_config_t config = {};
    config.pin_pwdn = PIN_CAM_PWDN;
    config.pin_reset = PIN_CAM_RESET;
    config.pin_xclk = PIN_CAM_XCLK;
    config.pin_sccb_sda = PIN_CAM_SIOD;
    config.pin_sccb_scl = PIN_CAM_SIOC;
    config.pin_d7 = PIN_CAM_D7;
    config.pin_d6 = PIN_CAM_D6;
    config.pin_d5 = PIN_CAM_D5;
    config.pin_d4 = PIN_CAM_D4;
    config.pin_d3 = PIN_CAM_D3;
    config.pin_d2 = PIN_CAM_D2;
    config.pin_d1 = PIN_CAM_D1;
    config.pin_d0 = PIN_CAM_D0;
    config.pin_vsync = PIN_CAM_VSYNC;
    config.pin_href = PIN_CAM_HREF;
    config.pin_pclk = PIN_CAM_PCLK;
    config.xclk_freq_hz = 20000000;
    config.ledc_timer = LEDC_TIMER_0;
    config.ledc_channel = LEDC_CHANNEL_0;
    config.pixel_format = PIXFORMAT_JPEG;
    config.frame_size = CAMERA_FRAME_SIZE;
    config.jpeg_quality = CAMERA_JPEG_QUALITY;
    // One buffer, filled only when asked: a photograph every five minutes
    // has no use for a queue of frames, and the sensor idles in between.
    config.fb_count = 1;
    config.fb_location = CAMERA_FB_IN_PSRAM;
    config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;

    up = esp_camera_init(&config) == ESP_OK;
    return up;
}

bool ready() { return up; }

bool capture(Frame& out) {
    out = Frame();
    if (!up) return false;
    // The first frames after a pause are exposed for whatever the sensor saw
    // last, and with one buffer the first one may be minutes old.
    for (int i = 0; i < CAMERA_WARMUP_FRAMES; i++) {
        camera_fb_t* stale = esp_camera_fb_get();
        if (stale) esp_camera_fb_return(stale);
    }
    camera_fb_t* fb = esp_camera_fb_get();
    if (!fb || fb->len == 0 || fb->format != PIXFORMAT_JPEG) {
        if (fb) esp_camera_fb_return(fb);
        esp_camera_deinit();  // start again from nothing at the next retry
        up = false;
        return false;
    }
    out.data = fb->buf;
    out.len = fb->len;
    out.handle = fb;
    return true;
}

void release(Frame& frame) {
    if (frame.handle) esp_camera_fb_return(static_cast<camera_fb_t*>(frame.handle));
    frame = Frame();
}

}  // namespace camera

#elif !USE_CAMERA  // no camera in this build

namespace camera {
bool begin() { return false; }
bool ready() { return false; }
bool capture(Frame& out) {
    out = Frame();
    return false;
}
void release(Frame& frame) { frame = Frame(); }
}  // namespace camera

#endif
