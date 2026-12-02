// The node's lines on their way to the server over Wi-Fi, and which of the
// two routes they are on (docs/node-protocol.md, section 3).
//
// Plain C++, tested on the host. No locking here: src/out.cpp holds a mutex
// around every call.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <string>
#include <vector>

namespace linequeue {

constexpr size_t POST_MAX = 8192;  // the most a post carries

bool is_live(const std::string& line);

class LineQueue {
   public:
    explicit LineQueue(size_t capacity_bytes = 2 * POST_MAX, size_t line_max = 512)
        : capacity_(capacity_bytes), line_max_(line_max) {}

    // False when the line itself was not kept. When there is no room, live
    // lines go first, oldest first; a live line never pushes out anything
    // else; other lines push out the oldest.
    bool push(const std::string& line);

    // The next post's body: whole lines, oldest first, each ending in a
    // newline, at most `max_bytes`. They leave the queue.
    std::string take(size_t max_bytes = POST_MAX);

    // Everything, oldest first, for printing on USB when the route falls
    // back; live lines are stale by then and are left out.
    std::vector<std::string> drain();

    bool empty() const { return lines_.empty(); }
    size_t size() const { return lines_.size(); }
    size_t bytes() const { return bytes_; }
    uint32_t dropped() const { return dropped_; }

   private:
    bool drop_oldest(bool live);
    std::deque<std::string> lines_;
    size_t bytes_ = 0, capacity_, line_max_;
    uint32_t dropped_ = 0;
};

// A post's body back into its lines, live ones left out.
std::vector<std::string> lines_worth_printing(const std::string& body);

// One route at a time.
class Route {
   public:
    static constexpr uint32_t BATCH_MS = 200;
    static constexpr uint32_t IDLE_POST_MS = 10000;
    static constexpr uint32_t UNPAIRED_MS = 60000;
    static constexpr int FAILS_TO_USB = 3;

    enum class Post { Ok, Failed, Unauthorized };

    bool wifi() const { return wifi_; }
    bool unpaired() const { return unpaired_; }

    // Whether to post now. `have_lines`: something is waiting to go.
    bool due(uint32_t now_ms, bool have_lines) const;

    // How a post went. True when the route changed.
    bool posted(Post how, uint32_t now_ms);
    // Wi-Fi went away, or the server was changed. True when the route changed.
    bool link_down();
    // A new server or token: post at once, whatever was true of the old one.
    void fresh();

   private:
    bool wifi_ = false, ever_ = false, unpaired_ = false;
    int fails_ = 0;
    uint32_t last_ = 0;
};

}  // namespace linequeue
