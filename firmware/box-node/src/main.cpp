// Box node: the proofing box's air, five probes and a photograph, as JSON
// lines and as POSTs to Zakvaska.
//
// Every READ_EVERY_MS it reads the air sensor (temperature and humidity) and
// whatever DS18B20 probes are on the 1-Wire pin, and says:
//
//   {"type":"box","device":"box-node","ts":123456,"air_c":24.31,"rh":61.20,"probes":{"28ff641e0f3c4a11":24.06}}
//
// Every CAPTURE_EVERY_MS it takes a photograph and sends that too. With
// USE_WIFI both go straight to Zakvaska; without it both go down USB serial
// and a bridge forwards them. `ts` is milliseconds since boot: the node has
// no clock, and whoever receives a reading stamps the real time.
//
// It only reports. Nothing here reads the serial port, listens on the
// network or takes an update over the air, so there is no line anyone can
// send it that changes what it does. The heater is not its business either:
// that is a smart plug, driven by Zakvaska.
#include <Arduino.h>

#include "boxline.h"
#include "camera.h"
#include "config.h"
#include "pins.h"
#include "sensors.h"
#include "transport.h"

namespace {

uint32_t next_capture_ms = FIRST_CAPTURE_MS;
uint32_t next_camera_try_ms = CAMERA_RETRY_MS;
bool air_said = false;
bool bus_said = true;
size_t probes_said = 0;

bool due(uint32_t now, uint32_t when) { return static_cast<int32_t>(now - when) >= 0; }

// The hello line gave these as they were at boot. Say when they change: a
// probe plugged in, the air sensor's cable knocked out.
void say_changes(uint32_t now) {
    if (sensors::i2c_bus_ok() != bus_said) {
        bus_said = sensors::i2c_bus_ok();
        transport::say(boxline::status_line(bus_said ? "i2c_ok" : "i2c_stuck", now));
    }
    if (sensors::air_present() != air_said) {
        air_said = sensors::air_present();
        transport::say(boxline::status_line(air_said ? "air_ok" : "air_absent", now));
        if (air_said) transport::say(boxline::i2c_line(sensors::i2c_found(), now));
    }
    if (sensors::probe_count() != probes_said) {
        probes_said = sensors::probe_count();
        transport::say(boxline::count_line("probes", probes_said, now));
    }
}

void photograph(uint32_t now) {
    if (!camera::ready()) {
        // No camera, or one that stopped answering. Tried again every few
        // minutes, quietly: it was said once when it went.
        if (!due(now, next_camera_try_ms)) return;
        next_camera_try_ms = now + CAMERA_RETRY_MS;
        if (camera::begin()) transport::say(boxline::status_line("camera_ok", now));
        return;
    }
    if (!due(now, next_capture_ms) || !transport::wants_image()) return;
    next_capture_ms = now + CAPTURE_EVERY_MS;
    camera::Frame frame;
    if (!camera::capture(frame)) {
        next_camera_try_ms = now + CAMERA_RETRY_MS;
        transport::say(boxline::status_line("camera_absent", now));
        return;
    }
    transport::send_image(frame, now);
}

}  // namespace

void setup() {
    Serial.setTxBufferSize(8192);  // a chunk of a photograph is a 4 kB line
    Serial.begin(115200);
#if ARDUINO_USB_CDC_ON_BOOT
    Serial.setTxTimeoutMs(0);  // never stall the sensors because nobody is listening on USB
#endif
    delay(300);

    sensors::begin();
    const bool camera_ok = camera::begin();
    air_said = sensors::air_present();
    bus_said = sensors::i2c_bus_ok();
    probes_said = sensors::probe_count();
    transport::say(boxline::hello_line(NODE_NAME, FW_VERSION, BOARD_NAME, camera_ok, sensors::air_name(), probes_said));
    transport::say(boxline::i2c_line(sensors::i2c_found(), millis()));
    if (!bus_said) transport::say(boxline::status_line("i2c_stuck", millis()));

    transport::begin();
}

void loop() {
    const uint32_t now = millis();
    transport::loop(now);

    boxline::Reading reading;
    if (sensors::loop(now, reading)) transport::send_reading(reading);
    say_changes(now);

    photograph(millis());
    delay(5);
}
