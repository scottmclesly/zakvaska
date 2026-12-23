// Seeed XIAO ESP32-C6 on a Grove Base for XIAO (the "Grove Shield for
// Seeeduino XIAO"). Port map read off Seeed's pinout drawing
// (files.seeedstudio.com/wiki/Grove-Shield-for-Seeeduino-XIAO/img/pinout.png)
// and the C6's pin table (wiki.seeedstudio.com/xiao_esp32c6_getting_started):
//
//   Grove port   yellow / white    XIAO C6 GPIO   used for
//   D0 (A0)      D0 / D1           0 / 1          LED stick: DIN on yellow (D0)
//   D1 (A1)      D1 / D2           1 / 2          LED ring: DIN on yellow (D1), the stick's bar stretched over 24
//   D2 (A2)      D2 / D3           2 / 21         free
//   I2C          SDA D4 / SCL D5   22 / 23        ST25DV64 tap tag (0x53, 0x57), alone on the bus
//   UART         TX D6 / RX D7     16 / 17        Grove NFC (PN532) in its factory UART (HSU) mode
//   D8 (A8)      D8 / D9           19 / 20        the reader's supply switch on yellow (D8), if fitted; high is on
//   D9 (A9)      D9 / D10          20 / 18        free
//
// The PN532 is on UART1 at 115200 (the rate Seeed's PN532_HSU uses). It
// does not share anything with the USB port: `Serial` is the C6's own USB
// (GPIO 12/13), which carries provisioning and the node's lines. The one
// thing on GPIO 16 besides the PN532 is the boot ROM's banner, printed at
// every reset before the firmware starts; the reader's wake-up drains it.
// Until the Grove NFC arrives, a generic PN532 board (HiLetgo) set to I2C
// can share the I2C port with the ST25DV64 (0x24 against 0x53/0x57): build
// env esp32c6_i2c, which sets PN532_UART 0. The S3's I2C code is used as is.
// Nothing here is a strapping pin (the C6's are GPIO 8, 9 and 15) or the RF
// switch (GPIO 3 and 14).
// The C6 has 4 MB of flash: it builds with partitions_zk_4mb.csv.
#pragma once
#define BOARD_NAME "esp32c6"
#define PIN_LED 15            // yellow user LED
#define PIN_LED_ACTIVE_LOW 1
#define PIN_I2C_SDA 22        // D4, the ST25DV64
#define PIN_I2C_SCL 23        // D5
#ifndef PN532_UART
#define PN532_UART 1          // the reader on the UART port (esp32c6_i2c: 0)
#endif
#define PIN_PN532_TX 16       // D6: XIAO TX -> PN532 RX
#define PIN_PN532_RX 17       // D7: PN532 TX -> XIAO RX
// A switch on the reader's supply, if one is fitted: high is on. Grove port
// D8's yellow wire. With nothing on the port the pin is driven and nothing
// happens (docs/feed-flow.md, row A11).
#define PIN_PN532_POWER 19    // D8
#define PIN_BOOT 9
#define PIN_LED_STICK 0       // D0, Grove port D0
#define PIN_LED_RING 1        // D1, Grove port D1: Grove - RGB LED Ring (24-WS2813 Mini)
#define PIN_LED_RING_COUNT 24 // the bar stretched round it: 2.4 of its LEDs to each of the stick's
#define HAS_TAP_TAG 1
