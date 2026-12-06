// Seeed XIAO ESP32-C6 on a Grove Base for XIAO (the "Grove Shield for
// Seeeduino XIAO"). Port map read off Seeed's pinout drawing
// (files.seeedstudio.com/wiki/Grove-Shield-for-Seeeduino-XIAO/img/pinout.png)
// and the C6's pin table (wiki.seeedstudio.com/xiao_esp32c6_getting_started):
//
//   Grove port   yellow / white    XIAO C6 GPIO   used for
//   D0 (A0)      D0 / D1           0 / 1          free (A0 is the battery sense on some XIAOs)
//   D1 (A1)      D1 / D2           1 / 2          free (shares D2 with the port below)
//   D2 (A2)      D2 / D3           2 / 21         LED stick: DIN on yellow (D2)
//   I2C          SDA D4 / SCL D5   22 / 23        ST25DV64 tap tag (0x53, 0x57), alone on the bus
//   UART         TX D6 / RX D7     16 / 17        Grove NFC (PN532) in its factory UART (HSU) mode
//   D8 (A8)      D8 / D9           19 / 20        free
//   D9 (A9)      D9 / D10          20 / 18        free
//
// The PN532 is on UART1 at 115200 (the rate Seeed's PN532_HSU uses). It
// does not share anything with the USB port: `Serial` is the C6's own USB
// (GPIO 12/13), which carries provisioning and the node's lines. The one
// thing on GPIO 16 besides the PN532 is the boot ROM's banner, printed at
// every reset before the firmware starts; the reader's wake-up drains it.
// Nothing here is a strapping pin (the C6's are GPIO 8, 9 and 15) or the RF
// switch (GPIO 3 and 14).
// The C6 has 4 MB of flash: it builds with partitions_zk_4mb.csv.
#pragma once
#define BOARD_NAME "esp32c6"
#define PIN_LED 15            // yellow user LED
#define PIN_LED_ACTIVE_LOW 1
#define PIN_I2C_SDA 22        // D4, the ST25DV64
#define PIN_I2C_SCL 23        // D5
#define PN532_UART 1          // the reader on the UART port
#define PIN_PN532_TX 16       // D6: XIAO TX -> PN532 RX
#define PIN_PN532_RX 17       // D7: PN532 TX -> XIAO RX
#define PIN_BOOT 9
#define PIN_LED_STICK 2       // D2, Grove port D2
#define HAS_TAP_TAG 1
