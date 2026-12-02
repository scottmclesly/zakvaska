#include "zkjson.h"

#include <cstdio>

namespace zkjson {

namespace {

const int MAX_DEPTH = 8;

struct Cursor {
    const char* p;
    const char* end;
    bool done() const { return p >= end; }
    void ws() {
        while (p < end && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')) p++;
    }
};

bool skip_value(Cursor& c, int depth);

bool skip_string(Cursor& c) {
    if (c.done() || *c.p != '"') return false;
    c.p++;
    while (!c.done()) {
        const unsigned char ch = static_cast<unsigned char>(*c.p);
        if (ch == '"') {
            c.p++;
            return true;
        }
        if (ch < 0x20) return false;
        if (ch == '\\') {
            c.p++;
            if (c.done()) return false;
        }
        c.p++;
    }
    return false;
}

bool skip_number(Cursor& c) {
    const char* start = c.p;
    if (!c.done() && *c.p == '-') c.p++;
    const char* digits = c.p;
    while (!c.done() && *c.p >= '0' && *c.p <= '9') c.p++;
    if (c.p == digits) return false;
    if (!c.done() && *c.p == '.') {
        c.p++;
        const char* frac = c.p;
        while (!c.done() && *c.p >= '0' && *c.p <= '9') c.p++;
        if (c.p == frac) return false;
    }
    if (!c.done() && (*c.p == 'e' || *c.p == 'E')) {
        c.p++;
        if (!c.done() && (*c.p == '+' || *c.p == '-')) c.p++;
        const char* exp = c.p;
        while (!c.done() && *c.p >= '0' && *c.p <= '9') c.p++;
        if (c.p == exp) return false;
    }
    return c.p > start;
}

bool skip_word(Cursor& c, const char* word) {
    const char* p = c.p;
    for (; *word; word++, p++)
        if (p >= c.end || *p != *word) return false;
    c.p = p;
    return true;
}

// Walks an object. With `key`, stops at that member and gives its value.
bool walk_object(Cursor& c, int depth, const char* key, View* found) {
    if (depth > MAX_DEPTH || c.done() || *c.p != '{') return false;
    c.p++;
    c.ws();
    if (!c.done() && *c.p == '}') {
        c.p++;
        return true;
    }
    for (;;) {
        c.ws();
        const char* name = c.p;
        if (!skip_string(c)) return false;
        const View name_view{name, static_cast<size_t>(c.p - name)};
        c.ws();
        if (c.done() || *c.p != ':') return false;
        c.p++;
        c.ws();
        const char* value = c.p;
        if (!skip_value(c, depth + 1)) return false;
        if (key && found && found->p == nullptr) {
            std::string plain;
            if (as_string(name_view, plain, 64) && plain == key) *found = View{value, static_cast<size_t>(c.p - value)};
        }
        c.ws();
        if (c.done()) return false;
        if (*c.p == ',') {
            c.p++;
            continue;
        }
        if (*c.p == '}') {
            c.p++;
            return true;
        }
        return false;
    }
}

bool walk_array(Cursor& c, int depth, std::vector<View>* out, size_t max) {
    if (depth > MAX_DEPTH || c.done() || *c.p != '[') return false;
    c.p++;
    c.ws();
    if (!c.done() && *c.p == ']') {
        c.p++;
        return true;
    }
    for (;;) {
        c.ws();
        const char* value = c.p;
        if (!skip_value(c, depth + 1)) return false;
        if (out) {
            if (out->size() >= max) return false;
            out->push_back(View{value, static_cast<size_t>(c.p - value)});
        }
        c.ws();
        if (c.done()) return false;
        if (*c.p == ',') {
            c.p++;
            continue;
        }
        if (*c.p == ']') {
            c.p++;
            return true;
        }
        return false;
    }
}

bool skip_value(Cursor& c, int depth) {
    if (c.done()) return false;
    switch (*c.p) {
        case '"': return skip_string(c);
        case '{': return walk_object(c, depth, nullptr, nullptr);
        case '[': return walk_array(c, depth, nullptr, 0);
        case 't': return skip_word(c, "true");
        case 'f': return skip_word(c, "false");
        case 'n': return skip_word(c, "null");
        default: return skip_number(c);
    }
}

int hex_digit(char ch) {
    if (ch >= '0' && ch <= '9') return ch - '0';
    if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
    if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
    return -1;
}

}  // namespace

bool is_object(View text) {
    if (!text.p) return false;
    Cursor c{text.p, text.p + text.n};
    c.ws();
    if (!walk_object(c, 0, nullptr, nullptr)) return false;
    c.ws();
    return c.done();
}

bool find(View object, const char* key, View& value) {
    if (!object.p) return false;
    Cursor c{object.p, object.p + object.n};
    c.ws();
    View found;
    if (!walk_object(c, 0, key, &found)) return false;
    c.ws();
    if (!c.done() || found.p == nullptr) return false;
    value = found;
    return true;
}

bool as_string(View value, std::string& out, size_t max) {
    out.clear();
    if (!value.p || value.n < 2 || value.p[0] != '"' || value.p[value.n - 1] != '"') return false;
    const char* p = value.p + 1;
    const char* end = value.p + value.n - 1;
    if (static_cast<size_t>(end - p) <= max) out.reserve(end - p);
    while (p < end) {
        char ch = *p++;
        if (ch == '"' || static_cast<unsigned char>(ch) < 0x20) return false;
        if (ch == '\\') {
            if (p >= end) return false;
            const char esc = *p++;
            switch (esc) {
                case '"': ch = '"'; break;
                case '\\': ch = '\\'; break;
                case '/': ch = '/'; break;
                case 'b': ch = '\b'; break;
                case 'f': ch = '\f'; break;
                case 'n': ch = '\n'; break;
                case 'r': ch = '\r'; break;
                case 't': ch = '\t'; break;
                case 'u': {
                    if (end - p < 4) return false;
                    unsigned code = 0;
                    for (int i = 0; i < 4; i++) {
                        const int d = hex_digit(p[i]);
                        if (d < 0) return false;
                        code = code << 4 | static_cast<unsigned>(d);
                    }
                    p += 4;
                    // Surrogates would need pairing; nothing this node is
                    // sent has them, so they are refused, not mangled.
                    if (code == 0 || (code >= 0xD800 && code <= 0xDFFF)) return false;
                    if (code < 0x80) {
                        out += static_cast<char>(code);
                    } else if (code < 0x800) {
                        out += static_cast<char>(0xC0 | code >> 6);
                        out += static_cast<char>(0x80 | (code & 0x3F));
                    } else {
                        out += static_cast<char>(0xE0 | code >> 12);
                        out += static_cast<char>(0x80 | ((code >> 6) & 0x3F));
                        out += static_cast<char>(0x80 | (code & 0x3F));
                    }
                    if (out.size() > max) return false;
                    continue;
                }
                default: return false;
            }
        }
        out += ch;
        if (out.size() > max) return false;
    }
    return true;
}

bool as_int(View value, long long& out) {
    if (!value.p || value.n == 0 || value.n > 18) return false;
    size_t i = 0;
    const bool negative = value.p[0] == '-';
    if (negative) i++;
    if (i >= value.n) return false;
    long long total = 0;
    for (; i < value.n; i++) {
        if (value.p[i] < '0' || value.p[i] > '9') return false;
        total = total * 10 + (value.p[i] - '0');
    }
    out = negative ? -total : total;
    return true;
}

bool as_bool(View value, bool& out) {
    if (!value.p) return false;
    const std::string s(value.p, value.n);
    if (s == "true") out = true;
    else if (s == "false") out = false;
    else return false;
    return true;
}

bool elements(View array, std::vector<View>& out, size_t max) {
    out.clear();
    if (!array.p) return false;
    Cursor c{array.p, array.p + array.n};
    c.ws();
    if (!walk_array(c, 0, &out, max)) {
        out.clear();
        return false;
    }
    c.ws();
    return c.done();
}

std::string escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 2);
    for (const char ch : s) {
        const unsigned char u = static_cast<unsigned char>(ch);
        if (ch == '"' || ch == '\\') {
            out += '\\';
            out += ch;
        } else if (u < 0x20 || u == 0x7F) {
            char buf[8];
            snprintf(buf, sizeof buf, "\\u%04x", u);
            out += buf;
        } else {
            out += ch;
        }
    }
    return out;
}

}  // namespace zkjson
