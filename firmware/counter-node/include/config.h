// Compile-time switches. Override any of them with -D in platformio.ini.
#pragma once

#define FW_VERSION "0.4.1"

// 1 = also POST each event to Zakvaska over Wi-Fi. Needs include/secrets.h
// (copy secrets.h.example). Off for milestone 1: events go out over USB serial
// and tools/counter-bridge/bridge.py forwards them.
#ifndef USE_WIFI
#define USE_WIFI 0
#endif

// 1 = read jar tags with a PN532 on I2C (pins in pins.h). A board with no
// reader wired says so once and carries on with the scale alone.
#ifndef USE_NFC
#define USE_NFC 1
#endif

// 1 = tell the scale to switch to grams whenever it is found in another unit
// (command 0xA180, confirmed on this scale: see docs/cosori-protocol.md). The
// firmware works in grams only, because in ounces the scale resolves 0.1 oz.
// With 0, readings in other units are dropped and a status line says so.
#ifndef SCALE_SET_GRAMS
#define SCALE_SET_GRAMS 1
#endif

// Sent to the scale in the handshake. The scale is not known to use it.
// (UTC offset in seconds * 2000 / 3600) & 0xFF; 0xF0 is US Eastern.
#ifndef SCALE_TIMEZONE_BYTE
#define SCALE_TIMEZONE_BYTE 0xF0
#endif

#define SCALE_NAME "COSORI Nutrition Scale"
#define SCALE_COMPANY_ID 0x06D0   // Etekcity / VeSync
#define SCALE_MODEL_ID 0x009B     // last two bytes of the manufacturer data

// The longest line taken on the serial port: a page of ten foods for the
// scale is about 500 bytes, sent as hex.
#define SERIAL_LINE_MAX 1400

#define HANDSHAKE_TIMEOUT_MS 8000
#define SILENCE_TIMEOUT_MS 3000   // the scale powers off without disconnecting
#define HEARTBEAT_MS 10000
#define NFC_POLL_MS 250           // how often the reader is asked for a tag
#define NFC_ACK_MS 100
#define NFC_REPLY_MS 400
#define NFC_REPEAT_MS 5000        // a tag that stays is said again this often
#define NFC_RETRY_MS 10000        // a reader that is not answering is tried again
#define NFC_MAX_FAILURES 5
#define LIVE_EVERY_MS 170          // live lines: every other reading, about 5.5 a second
