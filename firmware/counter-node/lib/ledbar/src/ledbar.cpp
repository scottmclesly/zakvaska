#include "ledbar.h"

#include <cmath>

namespace ledbar {

namespace {

Rgb full(Colour c) {
    switch (c) {
        case Colour::Green: return {0, 255, 0};
        case Colour::Red: return {255, 0, 0};
        case Colour::Amber: break;
    }
    return {255, 110, 0};
}

Rgb scale(Rgb c, uint32_t num, uint32_t den) {
    return {static_cast<uint8_t>(c.r * num / den), static_cast<uint8_t>(c.g * num / den),
            static_cast<uint8_t>(c.b * num / den)};
}

}  // namespace

bool parse(const std::string& line, State& out) {
    if (line == "led off") {
        out = State();
        return true;
    }
    if (line == "led pulse") {
        out = State();
        out.mode = Mode::Pulse;
        return true;
    }
    // "led bar NNN c"
    if (line.compare(0, 8, "led bar ") != 0) return false;
    size_t at = 8;
    unsigned value = 0;
    size_t digits = 0;
    while (at < line.size() && line[at] >= '0' && line[at] <= '9' && digits < 3) {
        value = value * 10 + (line[at] - '0');
        at++;
        digits++;
    }
    if (digits == 0 || value > 100 || at + 2 != line.size() || line[at] != ' ') return false;
    Colour colour;
    switch (line[at + 1]) {
        case 'a': colour = Colour::Amber; break;
        case 'g': colour = Colour::Green; break;
        case 'r': colour = Colour::Red; break;
        default: return false;
    }
    out.mode = Mode::Bar;
    out.tenths = static_cast<uint8_t>(value);
    out.colour = colour;
    return true;
}

void render(const State& state, uint32_t now_ms, uint8_t cap, Rgb out[COUNT]) {
    for (int i = 0; i < COUNT; i++) out[i] = Rgb();
    switch (state.mode) {
        case Mode::Off:
            return;
        case Mode::Pulse: {
            // A triangle from a glimmer up to the cap and back: 0..1000.
            const uint32_t t = now_ms % PULSE_MS;
            const uint32_t half = PULSE_MS / 2;
            const uint32_t level = 50 + 950 * (t < half ? t : PULSE_MS - t) / half;
            const Rgb c = scale(scale(full(Colour::Amber), cap, 255), level, 1000);
            for (int i = 0; i < COUNT; i++) out[i] = c;
            return;
        }
        case Mode::Bar: {
            const Rgb c = scale(full(state.colour), cap, 255);
            const int whole = state.tenths / 10, part = state.tenths % 10;
            for (int i = 0; i < whole && i < COUNT; i++) out[i] = c;
            if (whole < COUNT && part) out[whole] = scale(c, part, 10);
            return;
        }
    }
}

void Animator::frame(const State& target, uint32_t now_ms, uint8_t cap, Rgb out[COUNT]) {
    const float goal = target.mode == Mode::Bar ? static_cast<float>(target.tenths) : 0.0f;
    float dt = started_ ? static_cast<float>(now_ms - last_) : 0.0f;
    if (dt > 250.0f) dt = 250.0f;  // a long gap is one frame's worth of movement, not a jump
    last_ = now_ms;

    if (!started_) {
        level_ = goal;
    } else {
        level_ += (goal - level_) * (1.0f - std::exp(-dt / FILL_MS));
        if (std::fabs(goal - level_) < 0.5f) level_ = goal;
    }

    State shown = target;
    if (shown.mode == Mode::Bar) shown.tenths = static_cast<uint8_t>(std::lround(level_));
    Rgb want[COUNT];
    render(shown, now_ms, cap, want);
    if (target.mode == Mode::Bar && target.colour == Colour::Amber) {
        const Rgb track = scale(scale(full(Colour::Amber), cap, 255), 1, TRACK_DIV);
        for (int i = 0; i < COUNT; i++)
            if (want[i].r < track.r && want[i].g <= track.g) want[i] = track;
    }

    const float k = started_ ? 1.0f - std::exp(-dt / BLEND_MS) : 1.0f;
    for (int i = 0; i < COUNT; i++) {
        const uint8_t w[3] = {want[i].r, want[i].g, want[i].b};
        uint8_t o[3];
        for (int c = 0; c < 3; c++) {
            px_[i][c] += (w[c] - px_[i][c]) * k;
            if (std::fabs(w[c] - px_[i][c]) < 0.5f) px_[i][c] = w[c];
            long v = std::lround(px_[i][c]);
            o[c] = static_cast<uint8_t>(v < 0 ? 0 : v > cap ? cap : v);
        }
        out[i] = {o[0], o[1], o[2]};
    }
    started_ = true;
}

}  // namespace ledbar
