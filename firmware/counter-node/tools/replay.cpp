// Replays recorded scale notifications through the firmware's own protocol
// code, on the host, and prints the events the firmware would have sent.
// See tools/replay.py. Build: c++ -std=c++17 -Ilib/vsv3/src tools/replay.cpp lib/vsv3/src/*.cpp -o /tmp/replay
//
// stdin: first line "<k1 hex> <iv hex>", then one "<ms> <hex bytes of one notification>" per line.
#include <cstdio>
#include <iostream>
#include <sstream>
#include <string>

#include "vsv3.h"

using namespace vsv3;

static Bytes unhex(const std::string& s) {
    Bytes out;
    for (size_t i = 0; i + 1 < s.size(); i += 2) out.push_back(std::stoul(s.substr(i, 2), nullptr, 16));
    return out;
}

int main() {
    std::string k1_hex, iv_hex, line;
    std::cin >> k1_hex >> iv_hex;
    std::getline(std::cin, line);
    const Bytes k1 = unhex(k1_hex), iv = unhex(iv_hex);
    Assembler assembler;
    WeightFilter filter;
    long frames = 0, weights = 0, bad = 0;
    while (std::getline(std::cin, line)) {
        std::istringstream in(line);
        unsigned long ms;
        std::string data;
        if (!(in >> ms >> data)) continue;
        const Bytes chunk = unhex(data);
        assembler.push(chunk.data(), chunk.size());
        Bytes raw;
        while (assembler.pop(raw)) {
            Frame f;
            Bytes plain;
            if (!parse_frame(raw, f) || (f.key_type == 1 && !decrypt(k1.data(), iv.data(), f.payload, plain))) {
                bad++;
                continue;
            }
            frames++;
            if (f.is_reply() || f.key_type != 1) continue;
            if (f.command == CMD_TARE_REPORT) printf("{\"type\":\"tare\",\"ts\":%lu}\n", ms);
            Measurement m;
            if (f.command != CMD_MEASUREMENT || !decode_measurement(plain, m)) continue;
            weights++;
            if (!m.grams()) {
                filter.reset();
                continue;
            }
            int32_t dg;
            if (filter.feed(m, ms, dg))
                printf("{\"type\":\"weight\",\"g\":%s%d.%d,\"stable\":true,\"ts\":%lu}\n", dg < 0 ? "-" : "",
                       abs(dg) / 10, abs(dg) % 10, ms);
        }
    }
    fprintf(stderr, "%ld frames, %ld weight reports, %ld undecodable\n", frames, weights, bad);
    return bad ? 1 : 0;
}
