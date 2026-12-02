#include "netpolicy.h"

#include <algorithm>

namespace netpolicy {

size_t Store::remember(const std::string& ssid, const std::string& psk) {
    size_t at = nets_.size();
    for (size_t i = 0; i < nets_.size(); i++)
        if (nets_[i].ssid == ssid) at = i;
    if (at == nets_.size()) {
        if (nets_.size() < MAX) {
            nets_.push_back(Network{});
        } else {
            at = 0;
            for (size_t i = 1; i < nets_.size(); i++)
                if (nets_[i].joined < nets_[at].joined) at = i;
        }
    }
    nets_[at].ssid = ssid;
    nets_[at].psk = psk;
    nets_[at].joined = ++counter_;
    return at;
}

bool Store::joined(const std::string& ssid) {
    Network* mine = nullptr;
    uint32_t newest = 0;
    for (Network& n : nets_) {
        if (n.ssid == ssid) mine = &n;
        newest = std::max(newest, n.joined);
    }
    if (!mine || (mine->joined == newest && newest != 0)) return false;
    mine->joined = ++counter_;
    return true;
}

void Store::clear() {
    nets_.clear();
    counter_ = 0;
}

void Store::load(const std::vector<Network>& networks, uint32_t counter) {
    nets_.clear();
    counter_ = counter;
    for (const Network& n : networks) {
        if (n.ssid.empty() || nets_.size() >= MAX || find(n.ssid)) continue;
        nets_.push_back(n);
        counter_ = std::max(counter_, n.joined);
    }
}

const Network* Store::find(const std::string& ssid) const {
    for (const Network& n : nets_)
        if (n.ssid == ssid) return &n;
    return nullptr;
}

std::vector<Network> Store::order(const std::vector<Sighting>& in_sight) const {
    struct Ranked {
        const Network* net;
        bool seen;
        int rssi;
    };
    std::vector<Ranked> ranked;
    for (const Network& n : nets_) {
        Ranked r{&n, false, 0};
        for (const Sighting& s : in_sight)
            if (s.ssid == n.ssid && (!r.seen || s.rssi > r.rssi)) {
                r.seen = true;
                r.rssi = s.rssi;
            }
        ranked.push_back(r);
    }
    std::stable_sort(ranked.begin(), ranked.end(), [](const Ranked& a, const Ranked& b) {
        if (a.seen != b.seen) return a.seen;
        if (a.seen) return a.rssi > b.rssi;
        return a.net->joined > b.net->joined;
    });
    std::vector<Network> out;
    for (const Ranked& r : ranked) out.push_back(*r.net);
    return out;
}

bool GiveUp::round_failed(uint32_t now_ms) {
    if (++failed_ < ROUNDS) return false;
    idle_ = true;
    idle_since_ = now_ms;
    return true;
}

void GiveUp::reset() {
    failed_ = 0;
    idle_ = false;
}

bool GiveUp::time_to_retry(uint32_t now_ms) {
    if (!idle_ || now_ms - idle_since_ < RETRY_MS) return false;
    idle_ = false;
    failed_ = ROUNDS - 1;  // one round, and idle again if it joins nothing
    return true;
}

JoinFault join_fault(int reason) {
    switch (reason) {
        case 14:   // MIC failure
        case 15:   // 4-way handshake timeout: what a wrong password looks like
        case 202:  // auth fail
        case 204:  // handshake timeout
        case 210:  // found, but not with security this password fits
        case 211:
            return JoinFault::Auth;
        case 201:  // no AP found
        case 212:  // found, but too weak to use
            return JoinFault::NotFound;
        default:
            return JoinFault::Other;
    }
}

const char* provision_error(int auth_faults, int not_found_faults) {
    if (auth_faults > 0) return "auth";
    if (not_found_faults > 0) return "not_found";
    return "timeout";
}

}  // namespace netpolicy
