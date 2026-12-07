// The only board-specific code in the project: the Seeed XIAO ESP32-S3 Sense.
#pragma once

#if !defined(CONFIG_IDF_TARGET_ESP32S3)
#error "The box node is a XIAO ESP32-S3. Add another board's pins here before building for it."
#endif

// The chip, as Zakvaska keys a firmware bundle (app/firmware_bundle/box-node/esp32s3/).
#define BOARD_NAME "esp32s3"

// BOOT held five seconds forgets the Wi-Fi networks, the server and the token.
#define PIN_BOOT 0

// The air sensor (temperature and humidity; which one is found at boot), on
// the XIAO's own I2C pads: Grove white to D4, yellow to D5.
#define PIN_I2C_SDA 5         // D4
#define PIN_I2C_SCL 6         // D5

// A one-wire DHT22 (Grove DHT22/AM2302), if that is the air sensor: its
// yellow wire here, white left loose. The Grove port on the Vision AI board
// goes to that board's own chip, not to the XIAO, so it cannot be used.
#define PIN_DHT 2             // D1

// All five DS18B20 probes share this one pin. It needs a 4.7 k pull-up to 3V3:
// the bus idles high and nothing on it can drive it there.
// D2 and D3 are held by the Grove Vision AI V2 under the XIAO, so not D2.
#define PIN_ONEWIRE 1         // D0

// The OV5640 on the Sense expansion board. These are fixed by the board-to-
// board connector, not a choice. It has no power-down or reset line.
#define PIN_CAM_PWDN -1
#define PIN_CAM_RESET -1
#define PIN_CAM_XCLK 10
#define PIN_CAM_SIOD 40       // the camera's own I2C, not the air sensor's
#define PIN_CAM_SIOC 39
#define PIN_CAM_D7 48
#define PIN_CAM_D6 11
#define PIN_CAM_D5 12
#define PIN_CAM_D4 14
#define PIN_CAM_D3 16
#define PIN_CAM_D2 18
#define PIN_CAM_D1 17
#define PIN_CAM_D0 15
#define PIN_CAM_VSYNC 38
#define PIN_CAM_HREF 47
#define PIN_CAM_PCLK 13
