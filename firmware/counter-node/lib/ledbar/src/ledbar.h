// The LED stick on the counter: what each of its ten lights shows.
//
// Plain C++, tested on the host. The app works out how far a pour has come
// (app/services/ledbar.py, where the non-linear mapping and the tolerance
// live) and says it as a host line; this turns that into ten colours, and
// src/leds.cpp sends them down the wire.
//
//   led off                   dark
//   led pulse [rrggbb ...]    a slow breath: a jar is due for a feed. Each
//                             colour (at most PULSE_COLOURS, lowercase hex)
//                             is one due jar's lid; one breath each, in turn.
//                             No colour: amber.
//   led bar <0..100> <a|g|r>  that many tenths of the stick lit, amber while
//                             pouring, green on target, red over
//
// Every colour is scaled to `cap` (0..255) last, so nothing this draws is
// ever brighter than the cap, whatever the line said.
#pragma once

#include <cstdint>
#include <string>

namespace ledbar {

constexpr int COUNT = 10;
// About a quarter of full brightness: ten WS2813s at full white draw 600 mA
// and are painful to look at across a counter.
constexpr uint8_t DEFAULT_CAP = 64;
// One breath of the pulse, in and out.
constexpr uint32_t PULSE_MS = 3000;
constexpr int PULSE_COLOURS = 4;

struct Rgb {
    uint8_t r = 0, g = 0, b = 0;
    bool operator==(const Rgb& o) const { return r == o.r && g == o.g && b == o.b; }
};

enum class Mode { Off, Pulse, Bar };
enum class Colour { Amber, Green, Red };

struct State {
    Mode mode = Mode::Off;
    uint8_t tenths = 0;  // Bar: 0..100, tenths of an LED
    Colour colour = Colour::Amber;
    uint8_t pulses = 0;  // Pulse: how many of `pulse` are given; 0 is amber
    Rgb pulse[PULSE_COLOURS] = {};
    bool operator==(const State& o) const {
        if (mode != o.mode || tenths != o.tenths || colour != o.colour || pulses != o.pulses) return false;
        for (int i = 0; i < pulses; i++)
            if (!(pulse[i] == o.pulse[i])) return false;
        return true;
    }
};

// "led ..." -> the state. False for anything else, or a line out of range:
// the stick keeps what it had.
bool parse(const std::string& line, State& out);

// Ten colours for `state` at `now_ms`, none brighter than `cap`. The lit
// part of a bar is full colour; the LED where it ends is faded by how far
// into it the value is, so 5.3 LEDs is five lit and the sixth at 30 %.
void render(const State& state, uint32_t now_ms, uint8_t cap, Rgb out[COUNT]);

// What is actually drawn. The app's lines arrive a few times a second and
// jump; this turns them into movement:
// - the fill slides to the new value (FILL_MS to cover most of the way),
// - every light eases to its new colour (BLEND_MS), so amber turning green,
//   a one-reading red flash, or the bar going out fade instead of snapping,
// - an amber bar keeps the lights it has not reached faintly blue (the
//   track, cap / TRACK_DIV), so an empty bar still reads as "pour here". Blue
//   because the bar itself never is: amber, green and red all mean something.
// Never brighter than `cap`, like render().
constexpr float FILL_MS = 220.0f;
constexpr float BLEND_MS = 140.0f;
constexpr uint8_t TRACK_DIV = 10;  // the track is blue at cap / TRACK_DIV

class Animator {
public:
    void frame(const State& target, uint32_t now_ms, uint8_t cap, Rgb out[COUNT]);

private:
    bool started_ = false;
    uint32_t last_ = 0;
    float level_ = 0;  // tenths, as shown
    float px_[COUNT][3] = {};
};

}  // namespace ledbar
