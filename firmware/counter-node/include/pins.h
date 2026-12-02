// The only board-specific code in the project. Everything else is the same on
// every board. PIN_BOOT is the board's BOOT button (to ground when pressed):
// held for five seconds it forgets the Wi-Fi networks.
#pragma once

#if defined(CONFIG_IDF_TARGET_ESP32C6)
// Seeed XIAO ESP32C6
#define BOARD_NAME "esp32c6"
#define PIN_LED 15            // yellow user LED
#define PIN_LED_ACTIVE_LOW 1
#define PIN_I2C_SDA 22        // D4, for the PN532
#define PIN_I2C_SCL 23        // D5
#define PIN_BOOT 9
#elif defined(CONFIG_IDF_TARGET_ESP32C3)
// Generic ESP32-C3 dev board. No plain LED is assumed: boards differ.
#define BOARD_NAME "esp32c3"
#define PIN_LED -1
#define PIN_LED_ACTIVE_LOW 0
#define PIN_I2C_SDA 6         // for the PN532; check against the board when wiring
#define PIN_I2C_SCL 7
#define PIN_BOOT 9
#elif defined(CONFIG_IDF_TARGET_ESP32S3)
// The ESP32-S3 on Espressif's Thread border router board, which is what the
// counter node runs on. The PN532 is wired to these two pins.
#define BOARD_NAME "esp32s3"
#define PIN_LED -1
#define PIN_LED_ACTIVE_LOW 0
#define PIN_I2C_SDA 21        // PN532
#define PIN_I2C_SCL 38
#define PIN_BOOT 0
#elif defined(CONFIG_IDF_TARGET_ESP32C5)
// Seeed XIAO ESP32C5. Built, not yet run.
#define BOARD_NAME "esp32c5"
#define PIN_LED 27            // yellow user LED
#define PIN_LED_ACTIVE_LOW 1
#define PIN_I2C_SDA 23        // D4, for the PN532
#define PIN_I2C_SCL 24        // D5
#define PIN_BOOT 28
#else
#error "Add this board's pins to include/pins.h"
#endif
