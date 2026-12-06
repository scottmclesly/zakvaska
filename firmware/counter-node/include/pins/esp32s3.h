// The ESP32-S3 on Espressif's Thread border router board: the counter node
// as it stands. The PN532 (a HiLetgo board in I2C mode) is wired to these
// two pins, and an ST25DV64 tap tag can share the bus.
//
// The LED stick has no pin here yet: this board has no Grove ports, and
// which free GPIO it is wired to is for whoever wires it to say. Set
// PIN_LED_STICK and rebuild; with -1 the node says "no stick" and carries on.
#pragma once
#define BOARD_NAME "esp32s3"
#define PIN_LED -1
#define PIN_LED_ACTIVE_LOW 0
#define PIN_I2C_SDA 21        // PN532
#define PIN_I2C_SCL 38
#define PN532_UART 0          // the HiLetgo PN532, on I2C as it has always been
#define PIN_BOOT 0
#ifndef PIN_LED_STICK
#define PIN_LED_STICK -1
#endif
#define HAS_TAP_TAG 1
