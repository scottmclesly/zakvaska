#include "pn532_link.h"

#include <Arduino.h>
#include <Wire.h>

#include "bus.h"
#include "pins.h"

#if PN532_UART

namespace pn532link {
namespace {
HardwareSerial& port = Serial1;  // UART1; `Serial` is the USB port
pn532::Framer framer;
}  // namespace

const char* name() { return "uart"; }

void begin() { port.begin(115200, SERIAL_8N1, PIN_PN532_RX, PIN_PN532_TX); }

void wake() {
    const pn532::Bytes w = pn532::hsu_wakeup();
    port.write(w.data(), w.size());
    port.flush();
    delay(2);
    while (port.available()) port.read();  // whatever came before (the boot ROM's banner goes out on this pin)
    framer.clear();
}

void reset() {
    port.end();
    begin();
    framer.clear();
}

bool send(const pn532::Bytes& frame) {
    framer.clear();
    return port.write(frame.data(), frame.size()) == frame.size();
}

size_t take(uint8_t* out, size_t want) {
    int waiting = port.available();
    pn532::Bytes frame;
    while (waiting-- > 0) {
        framer.push(static_cast<uint8_t>(port.read()));
        if (framer.pop(frame)) {
            const size_t n = frame.size() < want ? frame.size() : want;
            memcpy(out, frame.data(), n);
            return n;
        }
    }
    return 0;
}

}  // namespace pn532link

#else

namespace pn532link {

const char* name() { return "i2c"; }

void begin() {}  // the bus is started by src/bus.cpp

void wake() { bus::recover(); }  // a stuck bus is why a reader stops answering

void reset() { bus::reset(); }

int last_error = 0;

bool send(const pn532::Bytes& frame) {
    Wire.beginTransmission(pn532::I2C_ADDRESS);
    Wire.write(frame.data(), frame.size());
    last_error = Wire.endTransmission();
    return last_error == 0;
}

size_t take(uint8_t* out, size_t want) {
    if (Wire.requestFrom(pn532::I2C_ADDRESS, (uint8_t)1) != 1) return 0;
    if (!(Wire.read() & 0x01)) return 0;
    const size_t got = Wire.requestFrom(pn532::I2C_ADDRESS, (uint8_t)(want + 1));
    if (got < 2) return 0;
    Wire.read();  // the status byte again
    size_t n = 0;
    while (Wire.available() && n < want) out[n++] = Wire.read();
    return n;
}

}  // namespace pn532link

#endif
