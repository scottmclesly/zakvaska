// Compile-time switches. Override any of them with -D in platformio.ini.
#pragma once

// 1 = the image built to fail (env esp32s3_badimage): the same firmware,
// but it never marks itself valid and says so in its version, so that a real
// rollback can be watched. Never part of a release.
#ifndef ZK_BAD_IMAGE
#define ZK_BAD_IMAGE 0
#endif

#if ZK_BAD_IMAGE
#define FW_VERSION "0.6.2-bad"
#else
#define FW_VERSION "0.6.2"
#endif

// The USB receive buffer. It is filled from an interrupt and drops what it
// has no room for, so the pieces of an update a host may have on their way
// at once (otaflow::window_for) are counted from this: four of them, in
// three quarters of it. It is the one large thing the update costs in heap,
// 20 kB more than 0.5.0's 12288, taken at boot before the radio's share.
#ifndef USB_RX_BUFFER
#define USB_RX_BUFFER 32768
#endif

// How long an image written by OTA has to prove itself (join Wi-Fi and get a
// 2xx from Zakvaska, or with no network stored answer a hello on USB) before
// it marks itself invalid and the bootloader goes back to the one before.
#ifndef ROLLBACK_AFTER_MS
#define ROLLBACK_AFTER_MS 300000UL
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

// The longest `send` line believed: a page of ten foods for the scale is
// about 500 bytes, sent as hex. (A JSON command line may be 8 kB:
// nodecmd::MAX_LINE.)
#define SERIAL_LINE_MAX 1400

// ---- Wi-Fi (docs/node-protocol.md) ----
#define MDNS_HOSTNAME "zakvaska-counter"
#define BOOT_HOLD_MS 5000          // BOOT held this long forgets the networks
#define PROVISION_TIMEOUT_MS 20000 // a `provision` gets this long to join
#define JOIN_TIMEOUT_MS 12000      // a stored network gets this long, each try
#define SCAN_TIMEOUT_MS 7500       // `scan` answers within 8 s
#define SCAN_MS_PER_CHANNEL 110
#define POST_TIMEOUT_MS 2000       // connect, send and answer, each; a LAN answers in tens of ms
#define OTA_HTTP_TIMEOUT_MS 5000
#define MDNS_QUERY_MS 2000
#define MDNS_BROWSE_MS 2500        // listening for the app's _zakvaska._tcp

// BLE scanning shares the one radio with Wi-Fi. Listening 45 ms in every
// 150 ms (30 %) leaves Wi-Fi the rest; the scale advertises often enough to
// be found in about a second all the same. Once the scale is connected there
// is no scan at all, only its connection events.
#define BLE_SCAN_INTERVAL_MS 150
#define BLE_SCAN_WINDOW_MS 45

#define HANDSHAKE_TIMEOUT_MS 8000
#define SILENCE_TIMEOUT_MS 3000   // the scale powers off without disconnecting
#define HEARTBEAT_MS 10000
#define NFC_POLL_MS 250           // how often the reader is asked for a tag
#define NFC_ACTIVATION_RETRIES 2  // tries beyond the first before a poll answers "none" (libnfc's figure)
#define NFC_FIELD_OFF_MS 10       // the field is off this long between rounds: a halted tag forgets it was
#define NFC_FIELD_ON_MS 10        // and on this long before the round's first poll: a tag has power to answer
#define NFC_ACK_MS 100
#define NFC_REPLY_MS 400
#define NFC_REPEAT_MS 5000        // a tag that stays is said again this often
#define NFC_RETRY_MS 10000        // a reader that is not answering is tried again
#define NFC_STATE_REPEAT_MS 60000 // the reader's own state is said again this often over Wi-Fi
#define NFC_MAX_FAILURES 5
#define NFC_RESTART_AFTER 3       // retries of a reader that stopped answering before the node restarts for it
#define NFC_RESTART_DELAY_MS 3000 // the "restarting" line is posted before the restart
#define NFC_REFRESH_MS (3UL * 60 * 60 * 1000)  // the reader is slept and woken this often (it went deaf at ~40 h)
#define NFC_CHECK_MS 60000        // its antenna drivers are checked this often, with the field on
#define NFC_WAKE_MS 50            // a slept reader is spoken to again after this long
#define NFC_STALL_MS 30000        // a ready reader that has finished no round this long is refreshed

#ifndef ZK_NO_WIFI_TASK
#define ZK_NO_WIFI_TASK 0
#endif
#define LIVE_EVERY_MS 170          // live lines: every other reading, about 5.5 a second

// ---- the weigh station additions ----
// The LED stick's brightness cap, 0..255: every colour is scaled to it last.
#ifndef LED_BRIGHTNESS
#define LED_BRIGHTNESS 64          // about 25 %
#endif
#define LED_STALE_MS 25000         // an `led` line not renewed this long: the stick goes dark (a bridge hears the node every 10 s)
#define STICKER_WAIT_MS 60000      // a sticker job waits this long for its tag to be held to the reader
