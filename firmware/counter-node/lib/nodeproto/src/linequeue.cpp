#include "linequeue.h"

namespace linequeue {

bool is_live(const std::string& line) { return line.compare(0, 14, "{\"type\":\"live\"") == 0; }

bool LineQueue::drop_oldest(bool live) {
    for (auto it = lines_.begin(); it != lines_.end(); ++it) {
        if (is_live(*it) != live) continue;
        bytes_ -= it->size() + 1;
        lines_.erase(it);
        dropped_++;
        return true;
    }
    return false;
}

bool LineQueue::push(const std::string& line) {
    const size_t cost = line.size() + 1;
    if (line.empty() || line.size() > line_max_ || cost > capacity_ || line.find('\n') != std::string::npos) {
        dropped_++;
        return false;
    }
    const bool live = is_live(line);
    while (bytes_ + cost > capacity_) {
        if (drop_oldest(true)) continue;
        if (live || !drop_oldest(false)) {
            dropped_++;
            return false;
        }
    }
    lines_.push_back(line);
    bytes_ += cost;
    return true;
}

std::string LineQueue::take(size_t max_bytes) {
    std::string body;
    while (!lines_.empty() && body.size() + lines_.front().size() + 1 <= max_bytes) {
        body += lines_.front();
        body += '\n';
        bytes_ -= lines_.front().size() + 1;
        lines_.pop_front();
    }
    return body;
}

std::vector<std::string> LineQueue::drain() {
    std::vector<std::string> out;
    for (const std::string& line : lines_)
        if (!is_live(line)) out.push_back(line);
    lines_.clear();
    bytes_ = 0;
    return out;
}

std::vector<std::string> lines_worth_printing(const std::string& body) {
    std::vector<std::string> out;
    size_t from = 0;
    while (from < body.size()) {
        size_t to = body.find('\n', from);
        if (to == std::string::npos) to = body.size();
        const std::string line = body.substr(from, to - from);
        if (!line.empty() && !is_live(line)) out.push_back(line);
        from = to + 1;
    }
    return out;
}

bool Route::due(uint32_t now_ms, bool have_lines) const {
    if (!ever_) return true;
    const uint32_t since = now_ms - last_;
    if (unpaired_) return since >= UNPAIRED_MS;
    if (!wifi_) return since >= IDLE_POST_MS;
    if (have_lines || fails_ > 0) return since >= BATCH_MS;
    return since >= IDLE_POST_MS;
}

bool Route::posted(Post how, uint32_t now_ms) {
    const bool was = wifi_;
    ever_ = true;
    last_ = now_ms;
    switch (how) {
        case Post::Ok:
            wifi_ = true;
            unpaired_ = false;
            fails_ = 0;
            break;
        case Post::Unauthorized:
            wifi_ = false;
            unpaired_ = true;
            fails_ = 0;
            break;
        case Post::Failed:
            unpaired_ = false;
            if (!wifi_ || ++fails_ >= FAILS_TO_USB) {
                wifi_ = false;
                fails_ = 0;
            }
            break;
    }
    return was != wifi_;
}

bool Route::link_down() {
    const bool was = wifi_;
    wifi_ = false;
    fails_ = 0;
    if (!unpaired_) ever_ = false;  // the first post after the link is back goes at once
    return was;
}

void Route::fresh() {
    ever_ = false;
    unpaired_ = false;
    fails_ = 0;
}

}  // namespace linequeue
