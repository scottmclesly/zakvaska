// Generic ESP32-C3 dev board. Built, not run as a node. No plain LED is
// assumed: boards differ.
#pragma once
#define BOARD_NAME "esp32c3"
#define PIN_LED -1
#define PIN_LED_ACTIVE_LOW 0
#define PIN_I2C_SDA 6         // for the PN532; check against the board when wiring
#define PIN_I2C_SCL 7
#define PN532_UART 0
#define PIN_BOOT 9
#define PIN_LED_STICK -1
#define HAS_TAP_TAG 0
