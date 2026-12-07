// Compile-time switches. Override any of them with -D in platformio.ini.
#pragma once

#define FW_VERSION "0.2.0"
#define NODE_NAME "box-node"

// 1 = POST readings and photographs straight to Zakvaska over Wi-Fi. Needs
// include/secrets.h (copy secrets.h.example). 0 = USB serial only: readings
// as lines, and each photograph as base64 chunks for a bridge to put back
// together. The serial lines are printed either way.
#ifndef USE_WIFI
#define USE_WIFI 1
#endif

// 0 = leave the camera out altogether (a plain XIAO ESP32-S3 with no Sense
// board says "absent" by itself; this is for not even trying).
#ifndef USE_CAMERA
#define USE_CAMERA 1
#endif

// 1 = the camera is the Grove Vision AI V2's, asked for frames over I2C
// (src/camera_vision.cpp); 0 = a XIAO ESP32-S3 Sense board's own OV5640.
#ifndef CAMERA_VISION_AI
#define CAMERA_VISION_AI 1
#endif
// How long a frame from the Vision AI may take to come over I2C.
#define VISION_CAPTURE_MS 6000
// The most a frame may be as base64 (a 640x480 frame is about 15 kB).
#define VISION_MAX_REPLY 120000

// ---- sensors
// 0 = no air sensor is looked for (the bus is still scanned once, for the
// i2c line). Off until the sensor is wired to the XIAO's own pads: plugged
// into the Vision AI's Grove port it cannot be reached (2026-12-07), and the
// DHT22 search pulses the Vision AI's clock line for nothing.
#ifndef USE_AIR_SENSOR
#define USE_AIR_SENSOR 0
#endif
#ifndef READ_EVERY_MS
#define READ_EVERY_MS 30000
#endif
// A DS18B20 takes up to 750 ms over a 12-bit conversion. The air sensor needs
// 85 at most (an AHT20).
// Both are asked together and read together this long afterwards.
#define CONVERSION_MS 800
// Probes can be plugged in while it runs: the bus is searched again this often.
#define PROBE_RESCAN_MS 60000
// Five are planned. Room for a few more costs nothing.
#define MAX_PROBES 8

// ---- camera
#ifndef CAPTURE_EVERY_MS
#define CAPTURE_EVERY_MS 300000
#endif
#define FIRST_CAPTURE_MS 15000     // the first photograph, this long after boot
// FRAMESIZE_UXGA is 1600x1200. The OV5640 goes up to FRAMESIZE_5MP
// (2592x1944); smaller ones are FRAMESIZE_SXGA, _XGA, _SVGA, _VGA.
#ifndef CAMERA_FRAME_SIZE
#define CAMERA_FRAME_SIZE FRAMESIZE_UXGA
#endif
// 0 to 63, lower is better and bigger. 10 gives a UXGA frame of 150 to 400 kB.
#ifndef CAMERA_JPEG_QUALITY
#define CAMERA_JPEG_QUALITY 10
#endif
// Frames taken and thrown away before the one that is kept: the sensor sets
// its exposure and white balance from the frames it has just made.
#define CAMERA_WARMUP_FRAMES 2
#define CAMERA_RETRY_MS 180000     // a camera that did not start is tried again

// ---- transport
#define WIFI_RETRY_MS 20000        // nudge a connection that has not come up
#define HTTP_CONNECT_TIMEOUT_MS 1500
#define HTTP_READING_TIMEOUT_MS 2000
#define HTTP_IMAGE_TIMEOUT_MS 8000
// Raw bytes per chunk line when a photograph goes over serial. A multiple of
// three, so every chunk but the last is base64 with no padding.
#define IMAGE_CHUNK_BYTES 3072
// How long one chunk line may wait for the host to take it before the
// photograph is given up. Only matters when the host has stopped reading.
#define SERIAL_CHUNK_WAIT_MS 500
