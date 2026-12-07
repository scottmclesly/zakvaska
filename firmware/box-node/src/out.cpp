#include "out.h"

#include <Arduino.h>

#include <algorithm>
#include <cstdarg>

#include "linequeue.h"

namespace out {
namespace {

SemaphoreHandle_t print_mutex, queue_mutex;
// Room for two photographs' pieces (a 640x480 frame is about 15 kB as
// base64) and the lines around them; a piece is one line of about 4 kB.
linequeue::LineQueue queue(4 * linequeue::POST_MAX, 4400);
bool wifi = false;  // guarded by queue_mutex

struct Lock {
    explicit Lock(SemaphoreHandle_t m) : m_(m) { xSemaphoreTake(m_, portMAX_DELAY); }
    ~Lock() { xSemaphoreGive(m_); }
    SemaphoreHandle_t m_;
};

// A line is printed whole or not at all. Nobody listening is not a reason to
// wait: the scale's readings must not stall on a port with no reader. A
// reply is worth a short wait, because somebody asked.
// A line longer than the port's whole buffer goes in pieces: it is still
// written whole or not at all, as far as anything else printing is concerned.
bool print(const char* line, size_t len, uint32_t patience_ms) {
    Lock lock(print_mutex);
    if (!Serial) return false;
    const uint32_t start = millis();
    size_t done = 0;
    while (done < len) {
        const size_t room = (size_t)Serial.availableForWrite();
        if (room == 0) {
            if (millis() - start >= patience_ms) {
                if (done) Serial.write('\n');  // end the damage: the broken line fails to parse
                return false;
            }
            delay(2);
            continue;
        }
        const size_t n = std::min(room, len - done);
        done += Serial.write((const uint8_t*)line + done, n);
    }
    Serial.write('\n');
    return true;
}

bool print(const std::string& line, uint32_t patience_ms = 0) { return print(line.data(), line.size(), patience_ms); }

}  // namespace

void begin() {
    print_mutex = xSemaphoreCreateMutex();
    queue_mutex = xSemaphoreCreateMutex();
}

void reply(const std::string& line) { print(line, 500); }

void usb_only(const char* line) { print(line, strlen(line), 0); }

void status(const char* state, const char* extra_members) {
    char line[224];
    const int n = snprintf(line, sizeof line, "{\"type\":\"status\",\"state\":\"%s\"%s%s,\"ts\":%lu}", state,
                           *extra_members ? "," : "", extra_members, (unsigned long)millis());
    if (n <= 0 || n >= (int)sizeof line) return;
    print(line, n, 0);
    Lock lock(queue_mutex);
    if (wifi) queue.push(line);
}

void event(const char* line) {
    {
        Lock lock(queue_mutex);
        if (wifi) {
            queue.push(line);
            return;
        }
    }
    print(line, strlen(line), 0);
}

void eventf(const char* format, ...) {
    char line[256];
    va_list args;
    va_start(args, format);
    const int n = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (n > 0 && n < (int)sizeof line) event(line);
}

bool offer(const std::string& line, uint32_t patience_ms) {
    {
        Lock lock(queue_mutex);
        if (wifi) {
            if (queue.bytes() + line.size() + 1 > 4 * linequeue::POST_MAX) return false;
            return queue.push(line);
        }
    }
    return print(line, patience_ms);
}

bool route_wifi() {
    Lock lock(queue_mutex);
    return wifi;
}

void set_route(bool to_wifi, const std::string& unsent) {
    std::vector<std::string> stranded;
    {
        Lock lock(queue_mutex);
        if (wifi == to_wifi) return;
        wifi = to_wifi;
        if (!wifi) {
            stranded = linequeue::lines_worth_printing(unsent);
            for (std::string& line : queue.drain()) stranded.push_back(std::move(line));
        }
    }
    for (const std::string& line : stranded) print(line, 20);
    // Said after the change, so on the way to Wi-Fi the server hears it too.
    status("route", to_wifi ? "\"route\":\"wifi\"" : "\"route\":\"usb\"");
}

bool waiting() {
    Lock lock(queue_mutex);
    return !queue.empty();
}

std::string take() {
    Lock lock(queue_mutex);
    return queue.take();
}

}  // namespace out
