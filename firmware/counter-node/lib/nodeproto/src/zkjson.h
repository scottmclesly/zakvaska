// Just enough JSON to read one command line and the server's answer.
//
// Plain C++, tested on the host. It reads; it never builds a tree. A View
// is a piece of the text it was given, so nothing here outlives that text.
// Anything it does not understand is refused, never guessed at.
#pragma once

#include <cstddef>
#include <string>
#include <vector>

namespace zkjson {

struct View {
    const char* p = nullptr;
    size_t n = 0;
    bool empty() const { return n == 0; }
};

inline View view(const std::string& s) { return View{s.data(), s.size()}; }

// The whole text is one JSON object and nothing else (white space aside).
bool is_object(View text);

// The value under `key` at the top level of an object. False when the text
// is not a sound object or has no such key. The first one wins.
bool find(View object, const char* key, View& value);

// A string value, unescaped. False if it is not a string, is longer than
// `max` bytes once unescaped, or holds an escape that is not understood.
bool as_string(View value, std::string& out, size_t max);

// A whole number, with no fraction or exponent, that fits.
bool as_int(View value, long long& out);

bool as_bool(View value, bool& out);

// The elements of an array, at most `max` of them (more is a refusal).
bool elements(View array, std::vector<View>& out, size_t max);

// A string as it goes inside quotes: " and \ escaped, control characters
// as \u00XX. Bytes over 0x7F pass as they are.
std::string escape(const std::string& s);

}  // namespace zkjson
