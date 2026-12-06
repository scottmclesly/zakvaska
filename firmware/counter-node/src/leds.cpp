#include "leds.h"

#include <Arduino.h>

#include "config.h"
#include "ledbar.h"
#include "out.h"
#include "pins.h"

#ifndef PIN_LED_RING
#define PIN_LED_RING -1
#endif
#ifndef PIN_LED_RING_COUNT
#define PIN_LED_RING_COUNT 24
#endif

#if PIN_LED_STICK >= 0

namespace leds {
namespace {

// WS2813 at 800 kHz, timed with the RMT at 10 MHz (100 ns a tick):
// a 0 is 0.3 us high then 0.9 us low, a 1 is 0.8 us high then 0.4 us low.
constexpr uint32_t RMT_HZ = 10000000;
// The ring is longer than the stick: each of the bar's ten LEDs is drawn on
// PIN_LED_RING_COUNT / 10 of the ring's, in order, so the same bar goes
// round it.
constexpr int RING = PIN_LED_RING >= 0 ? PIN_LED_RING_COUNT : 0;
rmt_data_t bits[(ledbar::COUNT > RING ? ledbar::COUNT : RING) * 24];
ledbar::State state;
ledbar::Animator animator;  // slides and blends between the lines
uint32_t renewed = 0, last_draw = 0;
ledbar::Rgb shown[ledbar::COUNT];
bool ok = false, drawn_once = false, ring_ok = false;

void write(int pin, const ledbar::Rgb* c, int leds) {
    size_t i = 0;
    for (int led = 0; led < leds; led++) {
        const ledbar::Rgb& px = c[led * ledbar::COUNT / leds];
        const uint8_t grb[3] = {px.g, px.r, px.b};
        for (uint8_t byte : grb)
            for (int bit = 7; bit >= 0; bit--) {
                const bool one = byte & (1 << bit);
                bits[i].level0 = 1;
                bits[i].duration0 = one ? 8 : 3;
                bits[i].level1 = 0;
                bits[i].duration1 = one ? 4 : 9;
                i++;
            }
    }
    rmtWrite(pin, bits, i, RMT_WAIT_FOR_EVER);
}

void send(const ledbar::Rgb* c) {
    write(PIN_LED_STICK, c, ledbar::COUNT);
#if PIN_LED_RING >= 0
    if (ring_ok) write(PIN_LED_RING, c, RING);
#endif
}

}  // namespace

void say() {
    out::eventf("{\"type\":\"leds\",\"state\":\"%s\",\"count\":%d,\"ts\":%lu}", ok ? "ready" : "failed", ledbar::COUNT,
                (unsigned long)millis());
}

void begin() {
    ok = rmtInit(PIN_LED_STICK, RMT_TX_MODE, RMT_MEM_NUM_BLOCKS_1, RMT_HZ);
#if PIN_LED_RING >= 0
    ring_ok = rmtInit(PIN_LED_RING, RMT_TX_MODE, RMT_MEM_NUM_BLOCKS_1, RMT_HZ);
#endif
    say();
    if (ok) {
        // A moment of the whole stick at the cap, then dark: it is wired.
        ledbar::State hello;
        ledbar::parse("led bar 100 g", hello);
        ledbar::Rgb c[ledbar::COUNT];
        ledbar::render(hello, 0, LED_BRIGHTNESS, c);
        send(c);
        delay(150);
        ledbar::render(ledbar::State(), 0, LED_BRIGHTNESS, c);
        send(c);
    }
}

bool line(const std::string& text) {
    ledbar::State next;
    if (!ledbar::parse(text, next)) return false;
    state = next;
    renewed = millis() | 1;
    return true;
}

void loop(uint32_t now) {
    // Said again when the lines turn to Wi-Fi and once a minute: the app
    // sends the stick nothing until it has heard there is one.
    static bool was_wifi = false;
    static uint32_t said_at = 0;
    const bool wifi = out::route_wifi();
    if ((wifi && !was_wifi) || now - said_at >= 60000) {
        said_at = now;
        say();
    }
    was_wifi = wifi;
    if (!ok || now - last_draw < 20) return;  // 50 frames a second at most
    last_draw = now;
    if (renewed && now - renewed > LED_STALE_MS) {
        state = ledbar::State();
        renewed = 0;
    }
    ledbar::Rgb c[ledbar::COUNT];
    animator.frame(state, now, LED_BRIGHTNESS, c);
    bool same = drawn_once;
    for (int i = 0; i < ledbar::COUNT && same; i++) same = c[i] == shown[i];
    if (same) return;
    memcpy(shown, c, sizeof shown);
    drawn_once = true;
    send(c);
}

}  // namespace leds

#else

namespace leds {
void begin() {
    out::eventf("{\"type\":\"leds\",\"state\":\"none\",\"ts\":%lu}", (unsigned long)millis());
}
bool line(const std::string& text) { return text.compare(0, 4, "led ") == 0; }
void loop(uint32_t) {}
}  // namespace leds

#endif
