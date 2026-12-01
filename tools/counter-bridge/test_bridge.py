"""Run with:  python -m pytest tools/counter-bridge/test_bridge.py
Needs nothing but pytest: no board, no pyserial, no network."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
import pytest  # noqa: E402

import bridge  # noqa: E402


def port(device, vid=0x303A, pid=0x1001):
    return SimpleNamespace(device=device, vid=vid, pid=pid)


class TestFindPort:
    def test_finds_the_espressif_board(self):
        ports = [port("/dev/cu.Bluetooth-Incoming-Port", None, None), port("/dev/cu.usbmodem2101")]
        assert bridge.find_port(ports) == "/dev/cu.usbmodem2101"

    def test_nothing_attached(self):
        assert bridge.find_port([port("/dev/cu.usbserial-1", 0x10C4, 0xEA60)]) is None

    def test_prefers_the_callout_device(self):
        assert bridge.find_port([port("/dev/tty.usbmodem1"), port("/dev/cu.usbmodem1")]) == "/dev/cu.usbmodem1"

    def test_two_boards_is_an_error_not_a_guess(self):
        with pytest.raises(LookupError):
            bridge.find_port([port("/dev/cu.usbmodem1"), port("/dev/cu.usbmodem2")])


class TestParseLine:
    def test_weight(self):
        line = '{"type":"weight","g":518.0,"stable":true,"ts":82702}\r\n'
        assert bridge.parse_line(line, "counter-node") == {
            "type": "weight", "g": 518.0, "stable": True, "ts": 82702, "device": "counter-node"}

    def test_negative_weight(self):
        assert bridge.parse_line('{"type":"weight","g":-518.0,"stable":true,"ts":1}')["g"] == -518.0

    def test_tare(self):
        assert bridge.parse_line('{"type":"tare","ts":80633}') == {"type": "tare", "ts": 80633}

    @pytest.mark.parametrize("line", [
        "",
        "ESP-ROM:esp32c3-api1-20210207",
        '{"type":"status","state":"scanning","ts":1}',
        '{"type":"hello","node":"counter-node"}',
        '{"type":"weight","g":51',                 # half a line
        '{"type":"weight","stable":true}',         # no weight in it
        '{"type":"weight","g":"518"}',
        '{"type":"weight","g":true}',
        '[1, 2]',
    ])
    def test_everything_else_is_ignored(self, line):
        assert bridge.parse_line(line) is None


class TestOutbox:
    def make(self, fail):
        sent, logs, now = [], [], [0.0]

        def send(event):
            if fail["with"]:
                raise fail["with"]
            sent.append(event)

        box = bridge.Outbox(send, limit=3, retry_s=5.0, clock=lambda: now[0], log=logs.append)
        return box, sent, logs, now

    def test_delivers_in_order(self):
        box, sent, _, _ = self.make({"with": None})
        box.add({"n": 1})
        box.add({"n": 2})
        assert sent == [{"n": 1}, {"n": 2}] and not box.queue

    def test_holds_while_the_server_is_down_then_catches_up(self):
        fail = {"with": OSError("refused")}
        box, sent, logs, now = self.make(fail)
        box.add({"n": 1})
        box.add({"n": 2})
        assert sent == [] and len(box.queue) == 2
        fail["with"] = None
        box.flush()                      # too soon: still backing off
        assert sent == []
        now[0] = 6.0
        box.flush()
        assert sent == [{"n": 1}, {"n": 2}]
        assert sum("unreachable" in m for m in logs) == 1 and "Zakvaska is back" in logs

    def test_keeps_the_newest_when_it_overflows(self):
        box, _, _, _ = self.make({"with": OSError("down")})
        for n in range(5):
            box.add({"n": n})
        assert [e["n"] for e in box.queue] == [2, 3, 4]

    def test_a_refused_event_is_dropped_and_the_rest_go(self):
        fail = {"with": ValueError("HTTP 422")}
        box, sent, logs, _ = self.make(fail)
        box.add({"n": 1})
        assert not box.queue and "refused" in logs[0]
        fail["with"] = None
        box.add({"n": 2})
        assert sent == [{"n": 2}]


def test_status_heartbeats_differ_only_by_time():
    a = bridge.status_key('{"type":"status","state":"scanning","ts":10378}')
    b = bridge.status_key('{"type":"status","state":"scanning","ts":20383}')
    c = bridge.status_key('{"type":"status","state":"ready","ts":20390}')
    assert a == b != c
    assert bridge.status_key("ESP-ROM:esp32s3-20210327\r\n") == "ESP-ROM:esp32s3-20210327"
