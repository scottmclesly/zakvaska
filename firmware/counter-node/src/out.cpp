#include "out.h"

#include <Arduino.h>

#include <cstdarg>

#include "linequeue.h"

namespace out {
namespace {

SemaphoreHandle_t print_mutex, queue_mutex;
linequeue::LineQueue queue;
bool wifi = false;  // guarded by queue_mutex

struct Lock {
    explicit Lock(SemaphoreHandle_t m) : m_(m) { xSemaphoreTake(m_, portMAX_DELAY); }
    ~Lock() { xSemaphoreGive(m_); }
    SemaphoreHandle_t m_;
};

// A line is printed whole or not at all. Nobody listening is not a reason to
// wait: the scale's readings must not stall on a port with no reader. A
// reply is worth a short wait, because somebody asked.
void print(const char* line, size_t len, uint32_t patience_ms) {
    Lock lock(print_mutex);
    const uint32_t start = millis();
    while ((size_t)Serial.availableForWrite() < len + 1) {
        if (!Serial || millis() - start >= patience_ms) break;
        delay(2);
    }
    if (Serial && (size_t)Serial.availableForWrite() < len + 1) return;
    Serial.write((const uint8_t*)line, len);
    Serial.write('\n');
}

void print(const std::string& line, uint32_t patience_ms = 0) { print(line.data(), line.size(), patience_ms); }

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
