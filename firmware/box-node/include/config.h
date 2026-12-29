// Compile-time switches. Override any of them with -D in platformio.ini.
#pragma once

// 1 = the image built to fail (env xiao_esp32s3_badimage): the same firmware,
// but it never marks itself valid and says so in its version, so that a real
// rollback can be watched. Never part of a release.
#ifndef ZK_BAD_IMAGE
#define ZK_BAD_IMAGE 0
#endif

#if ZK_BAD_IMAGE
#define FW_VERSION "0.3.4-bad"
#else
#define FW_VERSION "0.3.4"
#endif
#define NODE_NAME "box-node"

// ---- Wi-Fi and updates (docs/node-protocol.md), the counter node's own
// code (src/net.cpp, ota.cpp, out.cpp; lib nodeproto). Given its network over
// USB from Zakvaska's Connect, then it posts its lines without a bridge.
#ifndef ZK_NO_WIFI_TASK
#define ZK_NO_WIFI_TASK 0
#endif
// The USB receive buffer: an update's pieces arrive several at a time.
#ifndef USB_RX_BUFFER
#define USB_RX_BUFFER 32768
#endif
// How long an image written by OTA has to prove itself (join Wi-Fi and get a
// 2xx from Zakvaska, or with no network stored answer a hello on USB) before
// the bootloader goes back to the one before.
#ifndef ROLLBACK_AFTER_MS
#define ROLLBACK_AFTER_MS 300000UL
#endif
#define MDNS_HOSTNAME "zakvaska-box"
#define BOOT_HOLD_MS 5000          // BOOT held this long forgets the networks
#define PROVISION_TIMEOUT_MS 20000 // a `provision` gets this long to join
#define JOIN_TIMEOUT_MS 12000      // a stored network gets this long, each try
#define SCAN_TIMEOUT_MS 7500       // `scan` answers within 8 s
#define SCAN_MS_PER_CHANNEL 110
#define POST_TIMEOUT_MS 4000       // a post can carry 8 kB of photograph
#define OTA_HTTP_TIMEOUT_MS 5000
#define MDNS_QUERY_MS 2000
#define MDNS_BROWSE_MS 2500        // listening for the app's _zakvaska._tcp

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
// i2c line). On, it is looked for at boot and once a minute until found, on
// the XIAO's own pads only (pins.h).
#ifndef USE_AIR_SENSOR
#define USE_AIR_SENSOR 1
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
// While Zakvaska has asked to aim (lib/boxnode/src/aim.h): a photograph this
// often. One takes about two seconds to fetch and a few posts to send.
#ifndef AIM_EVERY_MS
#define AIM_EVERY_MS 5000
#endif
#define FIRST_CAPTURE_MS 15000     // the first photograph, this long after boot
#define HOST_QUIET_MS 60000        // no photograph within this of a USB command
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
// A photograph that did not come is asked for again this soon, this many
// times, before the camera is called absent.
#define CAPTURE_RETRY_MS 3000
#define CAPTURE_TRIES 3
#define CAMERA_RETRY_MS 180000     // a camera that did not start is tried again

// ---- transport
// Raw bytes per chunk line when a photograph goes over serial. A multiple of
// three, so every chunk but the last is base64 with no padding.
#define IMAGE_CHUNK_BYTES 3072
// How long one chunk line may wait on USB for the host to take it, each pass.
#define SERIAL_CHUNK_WAIT_MS 500
// A photograph none of whose pieces could go out for this long is given up:
// a USB host that stopped reading, or a queue for Wi-Fi that will not drain.
#define IMAGE_STALL_MS 60000
