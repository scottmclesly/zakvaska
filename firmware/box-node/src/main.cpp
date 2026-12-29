// Box node: the proofing box's air, five probes and a photograph, as JSON
// lines and as POSTs to Zakvaska.
//
// Every READ_EVERY_MS it reads the air sensor (temperature and humidity) and
// whatever DS18B20 probes are on the 1-Wire pin, and says:
//
//   {"type":"box","device":"box-node","ts":123456,"air_c":24.31,"rh":61.20,"probes":{"28ff641e0f3c4a11":24.06}}
//
// Every CAPTURE_EVERY_MS it takes a photograph and sends that too. Both go
// to Zakvaska over Wi-Fi once it has been given a network (Connect, over USB),
// or down USB serial for a bridge until then. `ts` is milliseconds since boot:
// the node has no clock, and whoever receives a reading stamps the real time.
//
// On USB it answers the node protocol's commands (docs/node-protocol.md):
// hello, scan, provision, forget and an update. Over Wi-Fi it takes an
// update from Zakvaska when offered one, and one line: `aim <seconds>`
// (lib/boxnode/src/aim.h), which has it photograph every few seconds for a
// while. Every other line the server sends back is ignored here. The heater
// is not its business: that is a smart plug, driven by Zakvaska.
#include <Arduino.h>

#include "aim.h"
#include "boxline.h"
#include "camera.h"
#include "config.h"
#include "net.h"
#include "nodecmd.h"
#include "ota.h"
#include "out.h"
#include "pins.h"
#include "sensors.h"
#include "transport.h"

namespace {

char serial_line[nodecmd::MAX_LINE + 2];
size_t serial_len = 0;
bool serial_cut = false;
uint32_t boot_down_since = 0;
bool boot_fired = false;

uint32_t next_capture_ms = FIRST_CAPTURE_MS;
uint32_t next_camera_try_ms = CAMERA_RETRY_MS;
int capture_fails = 0;
bool camera_gone = false;
bool aiming = false;
uint32_t aim_until_ms = 0;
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
        if (camera::begin() && camera_gone) {
            camera_gone = false;
            transport::say(boxline::status_line("camera_ok", now));
        }
        return;
    }
    if (aiming && due(now, aim_until_ms)) aiming = false;  // it always runs out by itself
    if (!due(now, next_capture_ms) || !transport::wants_image()) return;
    next_capture_ms = now + (aiming ? AIM_EVERY_MS : CAPTURE_EVERY_MS);
    camera::Frame frame;
    if (!camera::capture(frame)) {
        // One frame lost on the way from the camera is not a camera gone: it
        // is started again and asked again in a moment. Three running is.
        const bool gone = ++capture_fails >= CAPTURE_TRIES;
        next_camera_try_ms = now + (gone ? CAMERA_RETRY_MS : CAPTURE_RETRY_MS);
        next_capture_ms = next_camera_try_ms;
        if (gone && !camera_gone) {
            camera_gone = true;
            transport::say(boxline::status_line("camera_absent", now));
        }
        return;
    }
    capture_fails = 0;
    transport::send_image(frame, now);
}

// {"cmd":...} on USB: exactly one reply line each. Those that need the radio
// are handed to the Wi-Fi task, which replies when it is done.
void command(const nodecmd::Command& cmd) {
    using nodecmd::Kind;
    // A host is talking to the node (Connect, an update): a photograph holds
    // this task for seconds, and would leave it unanswered.
    if (cmd.kind != Kind::NotACommand && !due(next_capture_ms, millis() + HOST_QUIET_MS))
        next_capture_ms = millis() + HOST_QUIET_MS;
    switch (cmd.kind) {
        case Kind::NotACommand:
            return;
        case Kind::Unknown:
            return out::reply(nodecmd::reply_error(cmd.name, "unknown"));
        case Kind::Hello: {
            nodecmd::Hello hello;
            hello.node = NODE_NAME;
            hello.fw = FW_VERSION;
            hello.chip = BOARD_NAME;
            hello.slot = ota::slot();
            hello.pending = ota::pending();
            hello.flash_mb = ota::flash_mb();
            net::fill(hello);
            out::reply(nodecmd::hello_reply(hello));
            ota::hello_answered(net::networks_stored());
            return;
        }
        case Kind::Scan:
            if (!net::scan()) out::reply(nodecmd::reply_error("scan", "busy"));
            return;
        case Kind::Provision:
            // The command is never echoed, whole or in part: it holds a password.
            if (cmd.bad) out::reply(nodecmd::reply_error("provision", "bad_request"));
            else if (!net::provision(cmd)) out::reply(nodecmd::reply_error("provision", "busy"));
            return;
        case Kind::Forget:
            if (!net::forget(false)) out::reply(nodecmd::reply_error("forget", "busy"));
            return;
        case Kind::OtaBegin: {
            const std::string reply = ota::usb_begin(cmd, millis());
            if (!reply.empty()) out::reply(reply);  // empty: said when the slot has been erased
            return;
        }
        case Kind::OtaChunk:
            return out::reply(ota::usb_chunk(cmd, millis()));
        case Kind::OtaEnd: {
            bool restart = false;
            out::reply(ota::usb_end(restart));
            if (restart) {
                delay(400);  // the reply leaves first
                ESP.restart();
            }
            return;
        }
    }
}

// Only command lines mean anything here. Anything else a bridge passes on
// (the counter node's "led" and "taplink" lines) is ignored.
void read_serial() {
    int waiting = Serial.available();
    while (waiting-- > 0) {
        const char ch = Serial.read();
        if (ch != '\n' && ch != '\r') {
            if (serial_len <= nodecmd::MAX_LINE) serial_line[serial_len++] = ch;
            else serial_cut = true;
            continue;
        }
        const bool cut = serial_cut || serial_len > nodecmd::MAX_LINE;
        const size_t len = serial_len;
        serial_len = 0;
        serial_cut = false;
        if (len == 0 || cut || serial_line[0] != '{') continue;
        command(nodecmd::parse(serial_line, len));
        if (ota::receiving()) return;  // one piece of an update per pass
    }
}

// BOOT held for five seconds: forget the networks, the server and the token.
void watch_boot_button(uint32_t now) {
    if (digitalRead(PIN_BOOT) != LOW) {
        boot_down_since = 0;
        boot_fired = false;
        return;
    }
    if (!boot_down_since) boot_down_since = now | 1;
    else if (!boot_fired && now - boot_down_since >= BOOT_HOLD_MS) {
        boot_fired = true;
        net::forget(true);
    }
}

}  // namespace

void setup() {
    ota::set_rx_buffer(Serial.setRxBufferSize(USB_RX_BUFFER));
    Serial.setTxBufferSize(8192);  // a chunk of a photograph is a 4 kB line
    Serial.begin(115200);
#if ARDUINO_USB_CDC_ON_BOOT
    Serial.setTxTimeoutMs(0);  // never stall the sensors because nobody is listening on USB
#endif
    pinMode(PIN_BOOT, INPUT_PULLUP);
    out::begin();
    ota::begin();
    delay(300);

    sensors::begin();
    const bool camera_ok = camera::begin();
    camera_gone = !camera_ok;
    air_said = sensors::air_present();
    bus_said = sensors::i2c_bus_ok();
    probes_said = sensors::probe_count();
    out::usb_only(boxline::hello_line(NODE_NAME, FW_VERSION, BOARD_NAME, camera_ok, sensors::air_name(), probes_said).c_str());
    transport::say(boxline::i2c_line(sensors::i2c_found(), millis()));
    if (!bus_said) transport::say(boxline::status_line("i2c_stuck", millis()));

    net::begin();  // its own task from here on: joining, posting and updating never hold this one up
}

void loop() {
    read_serial();
    std::string from_server;
    const uint32_t now = millis();
    while (net::next_host_line(from_server)) {
        // One line is ours; the rest are the counter node's.
        const int32_t seconds = aim::parse(from_server);
        if (seconds < 0) continue;
        aiming = seconds > 0;
        aim_until_ms = now + static_cast<uint32_t>(seconds) * 1000UL;
        if (aiming) next_capture_ms = now;
    }
    watch_boot_button(now);
    ota::tick(now);
    transport::loop(now);

    boxline::Reading reading;
    if (sensors::loop(now, reading)) transport::send_reading(reading);
    say_changes(now);

    if (!ota::receiving()) photograph(millis());  // a capture holds this task for seconds
    delay(ota::receiving() ? 1 : 5);
}
