// The only board-specific code in the project. Everything else is the same on
// the C3 and the C6.
#pragma once

#if defined(CONFIG_IDF_TARGET_ESP32C6)
// Seeed XIAO ESP32C6
#define BOARD_NAME "esp32c6"
#define PIN_LED 15            // yellow user LED
#define PIN_LED_ACTIVE_LOW 1
#define PIN_I2C_SDA 22        // D4, for the PN532 (milestone 2, not used yet)
#define PIN_I2C_SCL 23        // D5
#elif defined(CONFIG_IDF_TARGET_ESP32C3)
// Generic ESP32-C3 dev board. No plain LED is assumed: boards differ.
#define BOARD_NAME "esp32c3"
#define PIN_LED -1
#define PIN_LED_ACTIVE_LOW 0
#define PIN_I2C_SDA 6         // for the PN532 (milestone 2); check against the board when wiring
#define PIN_I2C_SCL 7
#elif defined(CONFIG_IDF_TARGET_ESP32S3)
// Any ESP32-S3 board with native USB (e.g. the S3 on Espressif's Thread border
// router board). Builds, but nothing here was chosen for a particular board.
#define BOARD_NAME "esp32s3"
#define PIN_LED -1
#define PIN_LED_ACTIVE_LOW 0
#define PIN_I2C_SDA 8
#define PIN_I2C_SCL 9
#else
#error "Add this board's pins to include/pins.h"
#endif
