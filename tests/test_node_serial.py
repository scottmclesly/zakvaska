"""A node on USB: finding it, asking it, and taking turns on the port with
the bridge. No test here opens a serial port."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.services import node_bridge, node_serial
from app.services.node_serial import Link, NodeTimeout, PortInfo
from tests.node_fakes import Clock, FakePort

HELLO = '{"re":"hello","ok":true,"node":"counter-node","fw":"0.5.0","chip":"esp32s3"}'


def link(port: FakePort, clock: Clock, name: str | None = None) -> Link:
    return Link(port, name, clock=clock, sleep=clock.sleep)


@pytest.fixture(autouse=True)
def _fresh_ports():
    node_bridge.ports.clear()
    yield
    node_bridge.ports.clear()


def comport(device, vid=0x303A, pid=0x1001, serial_number=None):
    return SimpleNamespace(device=device, vid=vid, pid=pid, serial_number=serial_number)


class TestPorts:
    def test_espressif_boards_only(self, monkeypatch):
        monkeypatch.setattr(node_serial, "_comports", lambda: [
            comport("/dev/cu.Bluetooth-Incoming-Port", None, None),
            comport("/dev/cu.usbserial-1", 0x10C4, 0xEA60),
            comport("/dev/cu.usbmodem1", serial_number="TESTSERIAL"),
        ])
        assert node_serial.ports() == [PortInfo("/dev/cu.usbmodem1", "TESTSERIAL")]

    def test_prefers_the_callout_device(self, monkeypatch):
        monkeypatch.setattr(node_serial, "_comports", lambda: [
            comport("/dev/tty.usbmodem1"), comport("/dev/cu.usbmodem1"),
            comport("/dev/tty.usbmodem2"), comport("/dev/cu.usbmodem2"),
        ])
        assert [p.device for p in node_serial.ports()] == ["/dev/cu.usbmodem1", "/dev/cu.usbmodem2"]

    def test_linux_names_are_kept(self, monkeypatch):
        monkeypatch.setattr(node_serial, "_comports", lambda: [comport("/dev/ttyACM0")])
        assert node_serial.ports() == [PortInfo("/dev/ttyACM0", None)]

    def test_any_espressif_usb_product(self, monkeypatch):
        monkeypatch.setattr(node_serial, "_comports", lambda: [comport("/dev/ttyACM0", pid=0x0002)])
        assert len(node_serial.ports()) == 1

    def test_no_pyserial_is_no_ports(self, monkeypatch):
        def gone():
            raise ImportError("No module named 'serial'")

        monkeypatch.setattr(node_serial, "_comports", gone)
        assert node_serial.ports() == []

    def test_an_os_with_no_usb_is_no_ports(self, monkeypatch):
        def broken():
            raise OSError("no such directory: /sys/class/tty")

        monkeypatch.setattr(node_serial, "_comports", broken)
        assert node_serial.ports() == []

    def test_importing_the_module_does_not_import_pyserial(self):
        import subprocess
        import sys

        done = subprocess.run(
            [sys.executable, "-c",
             "import sys; import app.services.node_serial, app.services.node_flash, "
             "app.services.node_firmware; "
             "bad = [m for m in ('serial', 'esptool') if m in sys.modules]; sys.exit(bool(bad))"],
            capture_output=True,
        )
        assert done.returncode == 0


class TestAsk:
    def test_writes_one_json_line_and_returns_its_reply(self):
        clock = Clock()
        port = FakePort(clock, lambda line: [HELLO])
        reply = link(port, clock).ask({"cmd": "hello"})
        assert port.lines == ['{"cmd":"hello"}']
        assert reply["node"] == "counter-node" and reply["ok"] is True

    def test_steps_over_everything_that_is_not_the_reply(self):
        clock = Clock()
        port = FakePort(clock, lambda line: [
            "ESP-ROM:esp32s3-20210327",
            '{"type":"live","g":518.0,"stable":true,"ts":1}',
            '{"type":"status","state":"ready","ts":2}',
            '{"re":"scan","ok":true,"networks":[]}',      # an answer to something else
            '{"re":"hello","ok":tr',                       # not JSON
            "[1, 2]",
            HELLO,
        ])
        assert link(port, clock).ask({"cmd": "hello"})["fw"] == "0.5.0"

    def test_a_reply_that_arrives_in_pieces(self):
        clock = Clock()
        port = FakePort(clock, lambda line: ['{"type":"tare","ts":3}', HELLO], piece=7)
        assert link(port, clock).ask({"cmd": "hello"})["chip"] == "esp32s3"

    def test_half_a_line_waits_for_the_next_ask(self):
        clock = Clock()
        port = FakePort(clock)
        port.incoming = HELLO[:20].encode()
        ours = link(port, clock)
        with pytest.raises(NodeTimeout):
            ours.ask({"cmd": "hello"}, timeout=1.0)
        port.incoming = HELLO[20:].encode() + b"\r\n"
        assert ours.ask({"cmd": "hello"}, timeout=1.0)["ok"] is True

    def test_times_out_when_nothing_answers(self):
        clock = Clock()
        port = FakePort(clock)
        started = clock.now
        with pytest.raises(NodeTimeout):
            link(port, clock).ask({"cmd": "hello"}, timeout=3.0)
        assert 3.0 <= clock.now - started < 3.5

    def test_times_out_when_only_events_arrive(self):
        clock = Clock()

        class Chatty(FakePort):
            def read(self, n):
                self.clock.sleep(0.2)
                return b'{"type":"live","g":1.0,"stable":false,"ts":1}\n'

        with pytest.raises(NodeTimeout):
            link(Chatty(clock), clock).ask({"cmd": "hello"}, timeout=2.0)

    def test_a_long_line_is_written_in_pieces(self):
        clock = Clock()
        writes = []

        class Counting(FakePort):
            def write(self, data):
                writes.append(len(data))
                return super().write(data)

        port = Counting(clock, lambda line: ['{"re":"ota_chunk","ok":true,"i":0}'])
        link(port, clock).ask({"cmd": "ota_chunk", "i": 0, "b64": "A" * 4096})
        assert max(writes) <= node_serial.WRITE_CHUNK and len(writes) > 30
        assert json.loads(port.lines[0])["b64"] == "A" * 4096

    def test_a_command_needs_a_name(self):
        clock = Clock()
        with pytest.raises(ValueError):
            link(FakePort(clock), clock).ask({"hello": 1})

    def test_a_line_sent_fast_is_one_write_with_no_pause(self):
        clock = Clock()
        port = FakePort(clock)
        ours = link(port, clock)
        assert ours.send({"cmd": "ota_chunk", "i": 0, "b64": "A" * 4096}, fast=True) == "ota_chunk"
        assert len(port.writes) == 1 and port.writes[0] > 4096
        assert clock.now == 1000.0
        assert json.loads(port.lines[0])["b64"] == "A" * 4096

    def test_replies_to_lines_sent_ahead_are_heard_one_at_a_time(self):
        clock = Clock()
        port = FakePort(clock, lambda line: ['{"type":"live","g":1.0}', '{"re":"ota_chunk","ok":true,"i":%d}'
                                             % json.loads(line)["i"]])
        ours = link(port, clock)
        for i in range(3):
            ours.send({"cmd": "ota_chunk", "i": i, "b64": "AAAA"}, fast=True)
        assert [ours.hear("ota_chunk", 1.0)["i"] for _ in range(3)] == [0, 1, 2]
        assert ours.hear("ota_chunk", 1.0) is None       # and silence is None, not an error
        assert clock.now == pytest.approx(1001.0, abs=0.11)

    def test_a_fast_write_that_fails_is_port_busy_and_says_nothing(self):
        clock = Clock()
        port = FakePort(clock)
        port.fail_writes = {0}
        with pytest.raises(node_serial.PortBusy) as caught:
            link(port, clock).send({"cmd": "provision", "psk": "hunter2hunter2", "token": "t" * 24}, fast=True)
        assert "hunter2" not in repr(caught.value) and "provision" not in repr(caught.value)
        assert caught.value.__cause__ is None and caught.value.__context__ is None

    def test_a_real_port_is_asked_for_what_has_arrived_not_for_4096(self):
        # pyserial's read(n) waits its whole timeout for n bytes. Asking for
        # what is waiting (or the one byte that ends the wait) does not.
        clock = Clock()
        asked = []

        class Counted(FakePort):
            @property
            def in_waiting(self):
                return len(self.incoming)

            def read(self, n):
                asked.append(n)
                return super().read(n)

        port = Counted(clock, lambda line: [HELLO])
        assert link(port, clock).ask({"cmd": "hello"})["ok"] is True
        assert asked == [len(HELLO) + 1]
        port.answer = None
        with pytest.raises(NodeTimeout):
            link(port, clock).ask({"cmd": "hello"}, timeout=0.3)
        assert set(asked[1:]) == {1}

    def test_ending_a_line_writes_a_bare_newline(self):
        clock = Clock()
        port = FakePort(clock)
        link(port, clock).end_line()
        assert port.written == b"\n" and port.lines == [""]

    def test_closing_closes_the_port_once_and_frees_it(self):
        clock = Clock()
        port = FakePort(clock, lambda line: [HELLO])
        with link(port, clock, "/dev/cu.usbmodem1") as ours:
            ours.ask({"cmd": "hello"})
            assert node_bridge.ports.held("/dev/cu.usbmodem1")
        assert port.closed
        assert not node_bridge.ports.held("/dev/cu.usbmodem1")


class TestTurns:
    """The bridge and the app taking turns on a port."""

    def make(self):
        clock = Clock()
        return node_bridge.Ports(clock=clock, sleep=clock.sleep), clock

    def test_a_heartbeat_with_nothing_asked_is_answered_with_nothing(self):
        ports, _ = self.make()
        assert ports.heard("/dev/cu.usbmodem1", "counter-node", True) == {}

    def test_a_held_port_is_asked_for_with_the_time_left(self):
        ports, clock = self.make()
        ports.hold("/dev/cu.usbmodem1", 30)
        clock.now += 4
        assert ports.heard("/dev/cu.usbmodem1", "counter-node", True) == {"release": 26.0}

    def test_the_two_spellings_of_a_mac_port_are_one_port(self):
        ports, _ = self.make()
        ports.hold("/dev/cu.usbmodem1", 30)
        assert "release" in ports.heard("/dev/tty.usbmodem1", "counter-node", True)

    def test_another_port_is_left_alone(self):
        ports, _ = self.make()
        ports.hold("/dev/cu.usbmodem1", 30)
        assert ports.heard("/dev/cu.usbmodem2", "box-node", True) == {}

    def test_a_release_runs_out(self):
        ports, clock = self.make()
        ports.hold("/dev/cu.usbmodem1", 10)
        clock.now += 10.5
        assert ports.heard("/dev/cu.usbmodem1", "counter-node", False) == {}
        assert not ports.held("/dev/cu.usbmodem1")

    def test_letting_go_ends_it_early(self):
        ports, _ = self.make()
        ports.hold("/dev/cu.usbmodem1", 300)
        ports.let_go("/dev/cu.usbmodem1")
        assert ports.heard("/dev/cu.usbmodem1", "counter-node", False) == {}

    def test_asking_again_moves_the_end_and_is_capped(self):
        ports, _ = self.make()
        ports.hold("/dev/cu.usbmodem1", 10)
        ports.hold("/dev/cu.usbmodem1", 99999)
        assert ports.heard("/dev/cu.usbmodem1", None, True) == {"release": node_bridge.MAX_HOLD_S}

    def test_no_bridge_means_no_waiting(self):
        ports, clock = self.make()
        started = clock.now
        assert ports.wait_released("/dev/cu.usbmodem1") is True
        assert clock.now == started

    def test_a_bridge_gone_quiet_is_not_waited_for(self):
        ports, clock = self.make()
        ports.heard("/dev/cu.usbmodem1", "counter-node", True)
        clock.now += node_bridge.RECENT_S + 1
        started = clock.now
        assert ports.wait_released("/dev/cu.usbmodem1") is True
        assert clock.now == started

    def test_waits_for_the_bridge_to_say_it_let_go(self):
        ports, clock = self.make()
        ports.heard("/dev/cu.usbmodem1", "counter-node", True)
        ports.hold("/dev/cu.usbmodem1", 30)
        beats = iter([(1.0, True), (2.0, False)])
        coming = [next(beats)]
        started, real_sleep = clock.now, clock.sleep

        def sleep(seconds):
            real_sleep(seconds)
            if coming and clock.now - started >= coming[0][0]:
                ports.heard("/dev/cu.usbmodem1", "counter-node", coming[0][1])
                coming[:] = [next(beats)] if coming[0][1] else []

        ports.sleep = sleep
        assert ports.wait_released("/dev/cu.usbmodem1") is True
        assert 2.0 <= clock.now - started < 2.5

    def test_gives_up_on_a_bridge_that_keeps_the_port(self):
        ports, clock = self.make()
        started, real_sleep = clock.now, clock.sleep

        def sleep(seconds):
            real_sleep(seconds)
            ports.heard("/dev/cu.usbmodem1", "counter-node", True)

        ports.sleep = sleep
        ports.heard("/dev/cu.usbmodem1", "counter-node", True)
        assert ports.wait_released("/dev/cu.usbmodem1") is False
        assert node_bridge.WAIT_S <= clock.now - started < node_bridge.WAIT_S + 0.5


class TestOpenLink:
    def test_asks_the_bridge_off_then_opens(self, monkeypatch):
        clock = Clock()
        opened = []

        def fake_open(port):
            opened.append((port, node_bridge.ports.held(port)))
            return FakePort(clock, lambda line: [HELLO])

        monkeypatch.setattr(node_serial, "_open_serial", fake_open)
        with node_serial.open_link("/dev/cu.usbmodem1") as ours:
            assert opened == [("/dev/cu.usbmodem1", True)]
            assert ours.port == "/dev/cu.usbmodem1"
        assert not node_bridge.ports.held("/dev/cu.usbmodem1")

    def test_a_port_that_will_not_open_is_busy_and_not_held(self, monkeypatch):
        def refuse(port):
            raise OSError("Resource temporarily unavailable")

        monkeypatch.setattr(node_serial, "_open_serial", refuse)
        with pytest.raises(node_serial.PortBusy):
            node_serial.open_link("/dev/cu.usbmodem1")
        assert not node_bridge.ports.held("/dev/cu.usbmodem1")

    def test_released_holds_for_the_block_only(self):
        with node_serial.released("/dev/cu.usbmodem1", 120) as free:
            assert free is True
            answer = node_bridge.ports.heard("/dev/cu.usbmodem1", "counter-node", False)
            assert 100 < answer["release"] <= 120
        assert node_bridge.ports.heard("/dev/cu.usbmodem1", "counter-node", False) == {}

    def test_released_lets_go_when_the_block_fails(self):
        with pytest.raises(RuntimeError):
            with node_serial.released("/dev/cu.usbmodem1", 120):
                raise RuntimeError("the flash failed")
        assert not node_bridge.ports.held("/dev/cu.usbmodem1")


class TestHeartbeatRoute:
    def test_nothing_asked(self, client):
        answer = client.post("/api/nodes/bridge",
                             json={"port": "/dev/cu.usbmodem1", "node": "counter-node", "open": True})
        assert answer.status_code == 200 and answer.json() == {}
        assert node_bridge.ports.bridge("/dev/cu.usbmodem1").open is True

    def test_told_to_let_go(self, client):
        node_bridge.ports.hold("/dev/cu.usbmodem1", 30)
        answer = client.post("/api/nodes/bridge",
                             json={"port": "/dev/cu.usbmodem1", "node": "counter-node", "open": True})
        assert 29 < answer.json()["release"] <= 30

    def test_a_bridge_with_no_board(self, client):
        answer = client.post("/api/nodes/bridge", json={"port": None, "node": "counter-node", "open": False})
        assert answer.status_code == 200 and answer.json() == {}

    @pytest.mark.parametrize("body", [[1], "x", {"port": 5}, {"port": ""}, {"port": "p", "node": 3}])
    def test_nonsense_is_refused(self, client, body):
        assert client.post("/api/nodes/bridge", json=body).status_code == 422


SENTINEL = "hunter2-SENTINEL-psk"
TOKEN = "SENTINEL-token-0123456789abcdef"
PROVISION = {"cmd": "provision", "ssid": "ExampleNet", "psk": SENTINEL,
             "server_url": "http://host.local:8421", "token": TOKEN}


def everything_in(exc: BaseException) -> str:
    """All an exception says and carries, and all it brought along with it."""
    seen, out = set(), []
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        out += [str(exc), repr(exc), repr(exc.args), repr(getattr(exc, "__dict__", {}))]
        exc = exc.__cause__ or exc.__context__
    return " ".join(out)


class TestThePasswordOnlyPassesThrough:
    def test_a_timeout_says_nothing_of_what_was_asked(self, caplog):
        caplog.set_level("DEBUG")
        clock = Clock()
        port = FakePort(clock)
        with pytest.raises(NodeTimeout) as caught:
            link(port, clock).ask(PROVISION, timeout=2.0)
        said = everything_in(caught.value)
        assert SENTINEL not in said and TOKEN not in said
        assert "provision" not in said and "ExampleNet" not in said
        assert SENTINEL not in caplog.text and TOKEN not in caplog.text
        assert all(SENTINEL not in repr(r.args) and TOKEN not in repr(r.args) for r in caplog.records)
        assert SENTINEL.encode() in port.written      # it did go down the line

    def test_a_port_that_fails_mid_write_says_nothing_either(self, caplog):
        caplog.set_level("DEBUG")
        clock = Clock()

        class Unplugged(FakePort):
            def write(self, data):
                if len(self.written) >= node_serial.WRITE_CHUNK // 2:
                    # The worst case: a driver that quotes what it could not write.
                    raise OSError(f"write failed: {data!r}")
                return super().write(data[:node_serial.WRITE_CHUNK // 2])

        port = Unplugged(clock)
        with pytest.raises(node_serial.PortBusy) as caught:
            link(port, clock).ask(PROVISION)
        said = everything_in(caught.value)
        assert SENTINEL not in said and TOKEN not in said and "provision" not in said
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert SENTINEL not in caplog.text and TOKEN not in caplog.text

    def test_the_trace_stars_both_out_in_both_directions(self, caplog):
        caplog.set_level("DEBUG", logger="app.services.node_serial")
        clock = Clock()
        echo = ('{"type":"debug","heard":{"psk":"%s","token":"%s"}}' % (SENTINEL, TOKEN))
        port = FakePort(clock, lambda line: [echo, '{"re":"provision","ok":true,"ip":"192.0.2.7"}'])
        assert link(port, clock).ask(PROVISION)["ok"] is True
        assert len(caplog.records) == 3
        assert SENTINEL not in caplog.text and TOKEN not in caplog.text
        assert caplog.text.count('"psk":"***"') == 2 and caplog.text.count('"token":"***"') == 2
        assert "ExampleNet" in caplog.text            # the rest of the line is still there

    @pytest.mark.parametrize("line,kept", [
        ('{"cmd":"provision","psk":"p w, } \\\\" x","ssid":"a"}', '"ssid":"a"'),
        ('{"psk" : "spaced out", "ssid":"a"}', '"ssid":"a"'),
        ('{"token":"abc","psk":""}', "{"),
        ('{"ssid":"a","psk":"cut off in the mid', '"ssid":"a"'),
        ('{"psk":12345678,"ssid":"a"}', '"ssid":"a"'),
        ('{"psk":null}', "{"),
    ])
    def test_redact_on_awkward_lines(self, line, kept):
        out = node_serial.redact(line)
        for secret in ("p w", "spaced out", "abc", "cut off", "12345678"):
            assert secret not in out
        assert "***" in out and kept in out

    def test_redact_leaves_other_lines_alone(self):
        line = '{"type":"live","g":518.0,"stable":true,"ts":1}'
        assert node_serial.redact(line) == line

    def test_a_piece_of_firmware_is_cut_short_in_the_trace(self):
        out = node_serial.redact('{"cmd":"ota_chunk","i":3,"b64":"' + "QUJD" * 1024 + '"}')
        assert len(out) < 80 and '"i":3' in out


class TestWaitingForTheNodeToStart:
    """Opening the port restarts the board. Written to while it is still
    starting, the real ESP32-S3 went deaf until it was next flashed."""

    class Port:
        def __init__(self, chunks):
            self.chunks, self.written = list(chunks), []

        def read(self, n):
            return self.chunks.pop(0) if self.chunks else b""

        def write(self, data):
            self.written.append(data)

        def close(self):
            pass

    def link(self, chunks):
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        def clock():
            now[0] += 0.05
            return now[0]

        port = self.Port(chunks)
        return node_serial.Link(port, clock=clock, sleep=sleep), port

    def test_it_waits_for_the_boot_line_and_hears_the_name(self):
        link, port = self.link([b"ESP-ROM:esp32s3\r\n", b'{"type":"hello","node":"box-node","fw":"0.1.0"}\r\n'])
        assert link.settle() is True
        assert link.heard == "box-node"
        assert port.written == []

    def test_a_board_that_says_nothing_costs_the_wait_and_no_more(self):
        link, port = self.link([])
        assert link.settle(1.0) is False
        assert link.heard is None and port.written == []
