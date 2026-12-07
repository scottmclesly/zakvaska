#include "ota.h"

#include <Arduino.h>
#include <esp_flash.h>
#include <esp_ota_ops.h>
#include <esp_partition.h>

#include <atomic>

#include "config.h"
#include "otaflow.h"
#include "out.h"
#include "zksha256.h"

// The Arduino core marks a pending image valid before setup() runs, which
// would make every image "proved" by merely starting. Defining this (it is
// weak in cores/esp32/esp32-hal-misc.c) leaves that decision to ota::tick.
extern "C" bool verifyRollbackLater() { return true; }

namespace ota {
namespace {

const esp_partition_t* running = nullptr;
const esp_partition_t* spare = nullptr;
esp_ota_handle_t handle = 0;
bool handle_open = false;
std::atomic<bool> claimed{false};
std::atomic<bool> post_ok{false};

otaflow::OtaFlow flow;
otaflow::Prover prover;
std::string usb_sha;
uint32_t rx_buffer = 0;  // the USB receive buffer's size: what the window is cut from

// Erasing the slot for an update over USB, in a task that lives only that
// long. `erased` is how it tells the loop it is done: 1 ready, 2 failed.
enum : int { ERASING = 0, ERASED = 1, ERASE_FAILED = 2 };
std::atomic<int> erased{ERASING};
uint32_t erase_size = 0;

void act(otaflow::Prover::Act what) {
    if (what == otaflow::Prover::Act::Keep) {
        esp_ota_mark_app_valid_cancel_rollback();
        out::status("image_valid");
    } else if (what == otaflow::Prover::Act::RollBack) {
        out::status("rollback");
        delay(800);  // long enough for the line to leave, by either route
        esp_ota_mark_app_invalid_rollback_and_reboot();
        out::status("rollback_failed");  // only reached when there is nothing to go back to
    }
}

// Read the slot back and hash what is really there.
bool slot_matches(uint32_t size, const std::string& want_hex) {
    static uint8_t buf[4096];
    zksha256::Sha256 sha;
    for (uint32_t at = 0; at < size; at += sizeof buf) {
        const size_t n = size - at < sizeof buf ? size - at : sizeof buf;
        if (esp_partition_read(spare, at, buf, n) != ESP_OK) return false;
        sha.update(buf, n);
        if ((at & 0xFFFF) == 0) delay(1);  // let the scale's task breathe
    }
    return sha.finish_hex() == want_hex;
}

std::string usb_fail(const char* re, const char* error) {
    abandon();
    flow.finish();
    return nodecmd::reply_error(re, error);
}

// The piece size, and how many pieces may be on their way at once
// (docs/node-protocol.md, "Windowed"). No window is said when the receive
// buffer cannot hold one with room to spare: the host then goes slowly.
std::string usb_begun() {
    std::string members = "\"chunk\":" + std::to_string(otaflow::CHUNK);
    const uint32_t window = otaflow::window_for(rx_buffer);
    if (window) members += ",\"window\":" + std::to_string(window);
    return nodecmd::reply_ok("ota_begin", members);
}

// Given the image's size, esp_ota_begin erases all of it now, in 64 kB
// blocks, and the writes that follow erase nothing. That is several times
// quicker than a 4 kB sector before each piece, which is most of what an
// update over USB would otherwise wait for. It takes seconds, so it is not
// done on the loop: the scale and the port are still served in the gaps
// (the flash driver gives way between blocks), and the host is answered
// when the slot is ready, so no piece is ever sent into the wait.
// The task has the loop task's stack (8 kB), which is where esp_ota_begin
// ran in 0.5.0, and gives it back when it ends.
void erase_task(void*) {
    esp_ota_handle_t opened = 0;
    const bool ok = esp_ota_begin(spare, erase_size, &opened) == ESP_OK;
    handle = opened;
    erased = ok ? ERASED : ERASE_FAILED;  // last: the loop reads `handle` after this
    vTaskDelete(nullptr);
}

}  // namespace

void begin() {
    running = esp_ota_get_running_partition();
    const esp_partition_t* next = esp_ota_get_next_update_partition(nullptr);
    const bool running_is_ota = running && running->type == ESP_PARTITION_TYPE_APP &&
                                running->subtype >= ESP_PARTITION_SUBTYPE_APP_OTA_MIN &&
                                running->subtype < ESP_PARTITION_SUBTYPE_APP_OTA_MAX;
    spare = (running_is_ota && next && next != running) ? next : nullptr;

    esp_ota_img_states_t state = ESP_OTA_IMG_UNDEFINED;
    const bool is_pending =
        running && esp_ota_get_state_partition(running, &state) == ESP_OK && state == ESP_OTA_IMG_PENDING_VERIFY;
    prover.begin(is_pending, ROLLBACK_AFTER_MS, ZK_BAD_IMAGE != 0);
}

bool available() { return spare != nullptr; }
uint32_t slot_size() { return spare ? spare->size : 0; }
const char* slot() { return running ? running->label : "?"; }
bool pending() { return prover.pending(); }

int flash_mb() {
    uint32_t bytes = 0;
    if (esp_flash_get_physical_size(nullptr, &bytes) != ESP_OK) return 0;
    return (int)(bytes / (1024UL * 1024UL));
}

void hello_answered(bool networks_stored) { act(prover.hello_answered(networks_stored)); }

void post_succeeded() { post_ok = true; }

void tick(uint32_t now_ms) {
    if (post_ok.exchange(false)) act(prover.post_succeeded());
    act(prover.tick(now_ms));
    if (flow.is_opening()) {
        const int how = erased.exchange(ERASING);
        if (how == ERASED) {
            handle_open = true;
            flow.opened(now_ms);  // the 30 s start here, not when the erase began
            out::reply(usb_begun());
        } else if (how == ERASE_FAILED) {
            out::reply(usb_fail("ota_begin", "write"));
        }
    }
    if (flow.abandoned(now_ms)) {
        abandon();
        out::status("ota_failed", "\"error\":\"timeout\"");
    }
}

bool claim() {
    bool expected = false;
    return claimed.compare_exchange_strong(expected, true);
}

void release() { claimed = false; }

bool busy() { return claimed; }

void set_rx_buffer(uint32_t bytes) { rx_buffer = bytes; }
bool receiving() { return flow.active(); }

bool open() {
    if (!spare) return false;
    // Erased as it is written, a sector at a time: erasing the whole slot
    // first would stop the caller for seconds. (The update over USB does
    // erase first, off the loop: see erase_task.)
    handle_open = esp_ota_begin(spare, OTA_WITH_SEQUENTIAL_WRITES, &handle) == ESP_OK;
    return handle_open;
}

bool write(const uint8_t* data, size_t len) { return handle_open && esp_ota_write(handle, data, len) == ESP_OK; }

void abandon() {
    if (handle_open) esp_ota_abort(handle);
    handle_open = false;
    release();
}

const char* finish(uint32_t size, const std::string& sha256_hex) {
    const char* error = nullptr;
    if (!handle_open) {
        error = "write";
    } else if (!slot_matches(size, sha256_hex)) {
        esp_ota_abort(handle);
        // Not what was promised: leave nothing in the slot that could boot.
        esp_partition_erase_range(spare, 0, 4096);
        error = "sha256";
    } else if (esp_ota_end(handle) != ESP_OK || esp_ota_set_boot_partition(spare) != ESP_OK) {
        error = "write";  // the right bytes, but not an image this chip will run
    }
    handle_open = false;
    release();
    return error;
}

std::string usb_begin(const nodecmd::Command& cmd, uint32_t now_ms) {
    if (cmd.bad) return nodecmd::reply_error("ota_begin", "bad_request");
    const bool resumed = flow.active();  // one of ours, left over 30 s ago
    const otaflow::Verdict v = flow.begin(cmd.size, slot_size(), busy() && !resumed, now_ms);
    if (v != otaflow::Verdict::Ok) return nodecmd::reply_error("ota_begin", otaflow::name(v));
    if (resumed) abandon();
    if (!claim()) {
        flow.finish();
        return nodecmd::reply_error("ota_begin", "busy");
    }
    usb_sha = cmd.sha256;
    erase_size = cmd.size;
    erased = ERASING;
    flow.opening();
    if (xTaskCreate(erase_task, "ota_erase", 8192, nullptr, 1, nullptr) == pdPASS) return "";  // tick() answers
    // No memory for the task: erase a sector as each piece is written, as
    // 0.5.0 did. Slower, and nothing waits for it.
    flow.opened(now_ms);
    if (!open()) return usb_fail("ota_begin", "write");
    return usb_begun();
}

std::string usb_chunk(const nodecmd::Command& cmd, uint32_t now_ms) {
    if (cmd.bad) return nodecmd::reply_error("ota_chunk", "bad_request");
    const otaflow::Verdict v = flow.chunk(cmd.index, cmd.data.size(), now_ms);
    if (v == otaflow::Verdict::Order)
        return nodecmd::reply_error("ota_chunk", "order", "\"want\":" + std::to_string(flow.want()));
    if (v != otaflow::Verdict::Ok) return nodecmd::reply_error("ota_chunk", otaflow::name(v));
    if (!write(cmd.data.data(), cmd.data.size())) return usb_fail("ota_chunk", "write");
    flow.wrote(cmd.data.size());
    return nodecmd::reply_ok("ota_chunk", "\"i\":" + std::to_string(cmd.index));
}

std::string usb_end(bool& restart) {
    restart = false;
    const otaflow::Verdict v = flow.end();
    if (v == otaflow::Verdict::Order)  // pieces are still missing: the update stays open for them
        return nodecmd::reply_error("ota_end", "order", "\"want\":" + std::to_string(flow.want()));
    if (v != otaflow::Verdict::Ok) return nodecmd::reply_error("ota_end", otaflow::name(v));
    const char* error = finish(flow.size(), usb_sha);
    flow.finish();
    if (error) return nodecmd::reply_error("ota_end", error);
    restart = true;
    return nodecmd::reply_ok("ota_end");
}

}  // namespace ota
