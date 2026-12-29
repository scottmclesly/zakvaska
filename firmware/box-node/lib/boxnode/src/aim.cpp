#include "aim.h"

namespace aim {

int32_t parse(const std::string& line) {
    static const std::string word = "aim ";
    if (line.compare(0, word.size(), word) != 0) return -1;
    const size_t digits = line.size() - word.size();
    if (digits == 0 || digits > 6) return -1;
    uint32_t seconds = 0;
    for (size_t i = word.size(); i < line.size(); i++) {
        if (line[i] < '0' || line[i] > '9') return -1;
        seconds = seconds * 10 + static_cast<uint32_t>(line[i] - '0');
    }
    return static_cast<int32_t>(seconds > MAX_SECONDS ? MAX_SECONDS : seconds);
}

}  // namespace aim
