// Which networks the node keeps, which it tries first, and when it gives up
// (docs/node-protocol.md, sections 1 and 2).
//
// Plain C++, tested on the host. The radio and the flash are src/net.cpp's.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace netpolicy {

struct Network {
    std::string ssid, psk;
    uint32_t joined = 0;  // the counter's value the last time it was joined: larger is more recent
};

// Up to three networks. A known SSID is replaced; otherwise the least
// recently joined makes room.
class Store {
   public:
    static constexpr size_t MAX = 3;

    // A network that has just been joined for the first time, or again with
    // a new password. Returns the place it took.
    size_t remember(const std::string& ssid, const std::string& psk);

    // A stored network was joined. False when nothing changed (it was the
    // most recent already), so the flash need not be written.
    bool joined(const std::string& ssid);

    void clear();
    // As read back from flash.
    void load(const std::vector<Network>& networks, uint32_t counter);

    size_t size() const { return nets_.size(); }
    bool empty() const { return nets_.empty(); }
    const std::vector<Network>& networks() const { return nets_; }
    uint32_t counter() const { return counter_; }
    const Network* find(const std::string& ssid) const;

    struct Sighting {
        std::string ssid;
        int rssi = 0;
    };
    // The order to try them in: those in sight, strongest first, then those
    // not in sight (a hidden network never is), most recently joined first.
    std::vector<Network> order(const std::vector<Sighting>& in_sight) const;

   private:
    std::vector<Network> nets_;
    uint32_t counter_ = 0;
};

// Three rounds, then quiet, then one round every ten minutes.
class GiveUp {
   public:
    static constexpr int ROUNDS = 3;
    static constexpr uint32_t RETRY_MS = 10UL * 60UL * 1000UL;

    // A round through every stored network joined none. True when that was
    // the last one and the node now goes idle.
    bool round_failed(uint32_t now_ms);
    void joined() { reset(); }
    void reset();  // a provision, a forget, a dropped link: start counting again

    bool idle() const { return idle_; }
    // While idle: true once, when ten minutes have gone by; the round that
    // follows is the only one before going idle again.
    bool time_to_retry(uint32_t now_ms);

   private:
    int failed_ = 0;
    bool idle_ = false;
    uint32_t idle_since_ = 0;
};

// Why a join did not happen, from the Wi-Fi driver's reason code.
enum class JoinFault { Auth, NotFound, Other };
JoinFault join_fault(int reason);
// What `provision` answers after the tries it had: "auth", "not_found" or
// "timeout".
const char* provision_error(int auth_faults, int not_found_faults);

}  // namespace netpolicy
