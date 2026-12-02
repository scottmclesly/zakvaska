"""Putting firmware on a node. esptool is a recorder here and the node is a
simulation: nothing in this file runs esptool or opens a port."""

from __future__ import annotations

import hashlib

import pytest

from app.services import node_bridge, node_firmware, node_flash, node_serial
from app.services.node_flash import FlashError
from app.services.node_serial import Link
from tests.node_fakes import Clock, FakePort, OtaNode, make_bundle

PORT = "/dev/cu.usbmodem1"
CHIP_ID_S3 = """esptool v5.7.0
Connected to ESP32-S3 on /dev/cu.usbmodem1:
Chip type:          ESP32-S3 (QFN56) (revision v0.2)
Features:           Wi-Fi, BT 5 (LE), Dual Core + LP Core, 240MHz
Chip ID: 0x00000000
Hard resetting via RTS pin...
"""


@pytest.fixture(autouse=True)
def _fresh_ports():
    node_bridge.ports.clear()
    yield
    node_bridge.ports.clear()


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(node_firmware, "BUNDLE_DIR", tmp_path)
    make_bundle(tmp_path, app_bytes=bytes(range(256)) * 40 + b"the end")
    return node_firmware.bundle("counter-node", "esp32s3")


class Recorder:
    """Stands where esptool is run and writes down what was asked."""

    def __init__(self, monkeypatch, chip_said: str = CHIP_ID_S3, write_code: int = 0,
                 write_said: str = "") -> None:
        self.calls: list[list[str]] = []
        self.held: list[bool] = []
        self.chip_said, self.write_code, self.write_said = chip_said, write_code, write_said
        monkeypatch.setattr(node_flash, "run_esptool", self)

    def __call__(self, args, on_line=None, timeout=0.0):
        node_flash.check_args(args)
        self.calls.append(list(args))
        self.held.append(node_bridge.ports.held(PORT))
        if args[-1] == "chip-id":
            return 0, self.chip_said
        for line in self.write_said.splitlines():
            if on_line is not None:
                on_line(line)
        return self.write_code, self.write_said


class Steps(list):
    def __call__(self, fraction: float, text: str) -> None:
        self.append((fraction, text))


class TestChipOf:
    def test_reads_the_chip_and_only_asks(self, monkeypatch):
        esptool = Recorder(monkeypatch)
        assert node_flash.chip_of(PORT) == "esp32s3"
        assert esptool.calls == [["--port", PORT, "--before", "default-reset",
                                  "--after", "hard-reset", "chip-id"]]
        assert esptool.held == [True]
        assert not node_bridge.ports.held(PORT)

    def test_a_c5(self, monkeypatch):
        Recorder(monkeypatch, CHIP_ID_S3.replace("ESP32-S3", "ESP32-C5"))
        assert node_flash.chip_of(PORT) == "esp32c5"

    def test_nothing_answering_is_none(self, monkeypatch):
        Recorder(monkeypatch, "A fatal error occurred: Failed to connect to Espressif device\n")
        assert node_flash.chip_of(PORT) is None

    def test_esptool_failing_to_start_is_none(self, monkeypatch):
        def broken(args, on_line=None, timeout=0.0):
            raise FlashError("esptool could not be started")

        monkeypatch.setattr(node_flash, "run_esptool", broken)
        assert node_flash.chip_of(PORT) is None


class TestFlashFull:
    def test_checks_the_chip_first_then_writes_the_four_files(self, monkeypatch, bundle):
        esptool, steps = Recorder(monkeypatch), Steps()
        node_flash.flash_full(PORT, bundle, steps)
        directory = bundle.app_path.parent
        assert esptool.calls == [
            ["--port", PORT, "--before", "default-reset", "--after", "hard-reset", "chip-id"],
            ["--chip", "esp32s3", "--port", PORT,
             "--before", "default-reset", "--after", "hard-reset",
             "write-flash", "--flash-mode", "dio", "--flash-freq", "80m", "--flash-size", "4MB",
             "0x0", str(directory / "bootloader.bin"),
             "0x8000", str(directory / "partitions.bin"),
             "0xe000", str(directory / "boot_app0.bin"),
             "0x10000", str(directory / "firmware.bin")],
        ]
        assert esptool.held == [True, True]
        assert not node_bridge.ports.held(PORT)
        assert steps[0][0] == 0.0 and steps[-1][0] == 1.0

    def test_never_erases(self, monkeypatch, bundle):
        esptool = Recorder(monkeypatch)
        node_flash.flash_full(PORT, bundle, Steps())
        # Everything but the files' own paths, which are named after this test.
        said = " ".join(arg for call in esptool.calls for arg in call if not arg.endswith(".bin"))
        assert "erase" not in said and "force" not in said and "encrypt" not in said

    def test_the_wrong_chip_is_not_written(self, monkeypatch, bundle):
        esptool = Recorder(monkeypatch, CHIP_ID_S3.replace("ESP32-S3", "ESP32-C5"))
        with pytest.raises(FlashError, match="Nothing was written"):
            node_flash.flash_full(PORT, bundle, Steps())
        assert [call[-1] for call in esptool.calls] == ["chip-id"]
        assert not node_bridge.ports.held(PORT)

    def test_a_board_that_does_not_answer_is_not_written(self, monkeypatch, bundle):
        esptool = Recorder(monkeypatch, "A fatal error occurred: No serial data received.\n")
        with pytest.raises(FlashError):
            node_flash.flash_full(PORT, bundle, Steps())
        assert len(esptool.calls) == 1

    def test_esptool_failing_says_why(self, monkeypatch, bundle):
        Recorder(monkeypatch, write_code=2,
                 write_said="Writing at 0x00010000\nA fatal error occurred: Serial port closed\n")
        with pytest.raises(FlashError, match="Serial port closed"):
            node_flash.flash_full(PORT, bundle, Steps())

    def test_progress_follows_the_address_being_written(self, monkeypatch, bundle):
        lines = "\n".join(f"Writing at {at:#010x} [====>   ]  50.0% 1/2 bytes..."
                          for at in (0x0, 0x1000, 0x8000, 0xE000, 0x10000, 0x11000, 0x12800))
        Recorder(monkeypatch, write_said=lines)
        steps = Steps()
        node_flash.flash_full(PORT, bundle, steps)
        fractions = [f for f, _ in steps]
        assert fractions == sorted(fractions)
        assert all(0.0 <= f <= 1.0 for f in fractions)
        assert len(set(fractions)) >= 7

    def test_an_image_aimed_at_the_stored_networks_is_refused_before_anything_runs(
            self, monkeypatch, bundle):
        import dataclasses

        esptool = Recorder(monkeypatch)
        bad = dataclasses.replace(bundle, flash_args=[(0x9000, bundle.app_path)])
        with pytest.raises(FlashError, match="stored networks"):
            node_flash.flash_full(PORT, bad, Steps())
        assert esptool.calls == []


class TestGuard:
    """What may be asked of esptool at all. Proven here, never at a board."""

    def test_the_two_commands_pass(self):
        node_flash.check_args(["--port", PORT, "chip-id"])
        node_flash.check_args(["--chip", "esp32s3", "--port", PORT, "write-flash", "0x0", "/b/boot.bin"])

    @pytest.mark.parametrize("args", [
        ["--port", PORT, "erase-flash"],
        ["--port", PORT, "erase-region", "0x9000", "0x5000"],
        ["--port", PORT, "write-flash", "--erase-all", "0x0", "/b/boot.bin"],
        ["--port", PORT, "write-flash", "-e", "0x0", "/b/boot.bin"],
        ["--port", PORT, "write-flash", "--force", "0x0", "/b/boot.bin"],
        ["--port", PORT, "write-flash", "--encrypt", "0x0", "/b/boot.bin"],
        ["--port", PORT, "write-flash", "0x0", "/b/boot.bin", "erase-flash"],
        ["--port", PORT, "chip-id", "write-flash", "0x0", "/b/boot.bin"],
        ["--port", PORT, "write-mem", "0x0", "0x0"],
        ["--port", PORT, "read-flash", "0x9000", "0x5000", "/tmp/nvs.bin"],
        ["--port", PORT, "write-flash", "@/tmp/more-arguments"],
        ["--port", PORT],
        ["--port", PORT, "chip-id", ""],
        ["--port", PORT, "chip-id", None],
    ])
    def test_everything_else_is_refused(self, args):
        with pytest.raises(FlashError):
            node_flash.check_args(args)

    def test_refused_before_any_program_is_started(self, monkeypatch):
        started = []
        monkeypatch.setattr(node_flash.subprocess, "Popen", lambda *a, **k: started.append(a))
        with pytest.raises(FlashError):
            node_flash.run_esptool(["--port", PORT, "erase-flash"])
        assert started == []


class TestWhereEsptoolIs:
    """esptool is somebody else's program (GPL) and is only ever started,
    never loaded: a module of this Python from source and in Docker, an
    executable of its own beside the frozen desktop server."""

    def frozen(self, monkeypatch, tmp_path, with_tool: bool = True):
        import sys

        server = tmp_path / "Resources" / "server" / "zakvaska-server"
        server.parent.mkdir(parents=True)
        server.write_bytes(b"")
        tool = tmp_path / "Resources" / "esptool" / "esptool"
        if with_tool:
            tool.parent.mkdir()
            tool.write_bytes(b"")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(server))
        monkeypatch.setattr(sys, "platform", "darwin")
        return tool.resolve()

    def test_from_source_it_is_a_module_of_this_python(self):
        import sys

        assert node_flash.esptool_command() == [sys.executable, "-m", "esptool"]

    def test_frozen_it_is_the_program_in_the_next_folder(self, monkeypatch, tmp_path):
        tool = self.frozen(monkeypatch, tmp_path)
        assert node_flash.esptool_command() == [str(tool)]

    def test_frozen_on_windows_it_is_an_exe(self, monkeypatch, tmp_path):
        import sys

        tool = self.frozen(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "platform", "win32")
        assert node_flash.frozen_esptool() == tool.with_name("esptool.exe")

    def test_the_frozen_server_never_starts_itself_as_esptool(self, monkeypatch, tmp_path):
        import sys

        self.frozen(monkeypatch, tmp_path)
        assert sys.executable not in node_flash.esptool_command()

    def test_frozen_without_it_says_this_install_cannot(self, monkeypatch, tmp_path):
        self.frozen(monkeypatch, tmp_path, with_tool=False)
        with pytest.raises(FlashError, match="cannot put firmware on a blank board"):
            node_flash.run_esptool(["--port", PORT, "chip-id"])

    def test_from_source_without_it_says_so_and_starts_nothing(self, monkeypatch):
        started = []
        monkeypatch.setattr(node_flash.importlib.util, "find_spec", lambda name: None)
        monkeypatch.setattr(node_flash.subprocess, "Popen", lambda *a, **k: started.append(a))
        with pytest.raises(FlashError, match="cannot put firmware on a blank board"):
            node_flash.run_esptool(["--port", PORT, "chip-id"])
        assert started == []

    def test_a_full_flash_without_it_says_so_rather_than_blaming_the_board(
            self, monkeypatch, bundle):
        monkeypatch.setattr(node_flash.importlib.util, "find_spec", lambda name: None)
        with pytest.raises(FlashError, match="cannot put firmware on a blank board"):
            node_flash.flash_full(PORT, bundle, Steps())
        assert not node_bridge.ports.held(PORT)


def ota(node: OtaNode, bundle, piece: int = 4096):
    clock = Clock()
    port = FakePort(clock, node, piece=piece)
    steps = Steps()
    node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), bundle, steps)
    return port, steps


class TestOtaUsb:
    def test_the_whole_image_arrives_and_the_node_switches(self, bundle):
        node = OtaNode(chunk=3072)
        port, steps = ota(node, bundle)
        assert node.got == bundle.app_path.read_bytes()
        assert node.switched
        assert node.seen == [0, 1, 2, 3]
        assert port.lines[0] == (f'{{"cmd":"ota_begin","size":{bundle.app_size},'
                                 f'"sha256":"{bundle.app_sha256}"}}')
        assert port.lines[-1] == '{"cmd":"ota_end"}'
        fractions = [f for f, _ in steps]
        assert fractions == sorted(fractions) and fractions[-1] == 1.0

    def test_pieces_are_the_size_the_node_asks_for(self, bundle):
        node = OtaNode(chunk=1000)
        ota(node, bundle)
        assert node.got == bundle.app_path.read_bytes()
        assert len(node.seen) == -(-bundle.app_size // 1000)

    def test_a_lost_answer_is_put_right_by_the_node_saying_what_it_wants(self, bundle):
        # The node wrote piece 1 but its answer never came. The piece is sent
        # again, the node says "order, want 2", and the update carries on.
        node = OtaNode(chunk=3072)
        node.drop_reply_to = {1}
        ota(node, bundle)
        assert node.seen == [0, 1, 1, 2, 3]
        assert node.got == bundle.app_path.read_bytes() and node.switched

    def test_a_piece_out_of_turn_goes_back_to_the_one_wanted(self, bundle):
        node = OtaNode(chunk=3072)
        skipped = []
        inner = node.__call__

        def skipping(line):
            # The node never saw piece 1: it turns up as piece 2 arriving early.
            if '"i":1,' in line and not skipped:
                skipped.append(1)
                return ['{"re":"ota_chunk","ok":true,"i":1}']
            return inner(line)

        clock = Clock()
        port = FakePort(clock, skipping)
        node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), bundle, Steps())
        assert node.seen == [0, 2, 1, 2, 3]
        assert node.got == bundle.app_path.read_bytes() and node.switched

    def test_a_node_that_wrote_something_else_does_not_switch(self, bundle):
        node = OtaNode(chunk=3072)
        node.corrupt = {2}
        with pytest.raises(FlashError, match="did not match"):
            ota(node, bundle)
        assert not node.switched

    @pytest.mark.parametrize("error,words", [("too_big", "too big"), ("busy", "busy"),
                                             ("no_ota", "full flash"), ("mystery", "mystery")])
    def test_a_refusal_to_begin_is_said_in_words(self, bundle, error, words):
        node = OtaNode()
        node.refuse_begin = error
        with pytest.raises(FlashError, match=words):
            ota(node, bundle)
        assert node.seen == []

    def test_a_node_that_keeps_refusing_a_piece_is_given_up_on(self, bundle):
        def stubborn(line):
            if "ota_begin" in line:
                return ['{"re":"ota_begin","ok":true,"chunk":3072}']
            return ['{"re":"ota_chunk","ok":false,"error":"order","want":0}']

        clock = Clock()
        port = FakePort(clock, stubborn)
        with pytest.raises(FlashError, match="lost count"):
            node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), bundle, Steps())
        assert len(port.lines) == 1 + node_flash.PIECE_TRIES

    def test_a_write_error_stops_at_once(self, bundle):
        def failing(line):
            if "ota_begin" in line:
                return ['{"re":"ota_begin","ok":true,"chunk":3072}']
            return ['{"re":"ota_chunk","ok":false,"error":"write"}']

        clock = Clock()
        port = FakePort(clock, failing)
        with pytest.raises(FlashError, match="could not write"):
            node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), bundle, Steps())
        assert len(port.lines) == 2

    def test_a_node_that_goes_silent(self, bundle):
        def silent(line):
            return ['{"re":"ota_begin","ok":true,"chunk":3072}'] if "ota_begin" in line else []

        clock = Clock()
        port = FakePort(clock, silent)
        with pytest.raises(FlashError, match="stopped answering"):
            node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), bundle, Steps())

    @pytest.mark.parametrize("chunk", [0, -1, 16, 100000, "3072", True, None])
    def test_a_piece_size_that_makes_no_sense(self, bundle, chunk):
        import json

        clock = Clock()
        port = FakePort(clock, lambda line: [json.dumps({"re": "ota_begin", "ok": True, "chunk": chunk})])
        with pytest.raises(FlashError, match="makes no sense"):
            node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), bundle, Steps())
        assert len(port.lines) == 1

    def test_a_bundle_changed_since_it_was_loaded_is_not_sent(self, bundle):
        bundle.app_path.write_bytes(b"shorter")
        node = OtaNode()
        with pytest.raises(FlashError, match="changed on disk"):
            ota(node, bundle)

    def test_what_is_sent_is_what_the_manifest_promised(self, bundle):
        node = OtaNode(chunk=2048)
        ota(node, bundle)
        assert hashlib.sha256(node.got).hexdigest() == bundle.app_sha256


@pytest.fixture
def big(tmp_path, monkeypatch):
    """An image of forty pieces of 1000 bytes, no two alike."""
    monkeypatch.setattr(node_firmware, "BUNDLE_DIR", tmp_path)
    make_bundle(tmp_path, app_bytes=b"".join(hashlib.sha256(bytes([n])).digest() for n in range(250)) * 5)
    return node_firmware.bundle("counter-node", "esp32s3")


def sizes_of(port: FakePort) -> tuple[list[int], list[int]]:
    """How the pieces were written: the sizes of the writes that carried a
    whole line at once, and the 128-byte parts of the lines that were paced.
    (A piece of 1000 bytes is a line of 1.4 kB; nothing else said is long.)"""
    whole = [n for n in port.writes if n > node_serial.WRITE_CHUNK]
    parts = [n for n in port.writes if n == node_serial.WRITE_CHUNK]
    return whole, parts


class TestOtaUsbWindowed:
    """A node that says `window` is sent that many pieces ahead of their
    answers, each line whole. Anything that goes wrong on the way drops to
    one piece at a time for the rest (docs/node-protocol.md, "Windowed")."""

    def test_the_fast_way_arrives_whole_and_in_order(self, big):
        node = OtaNode(chunk=1000, window=4)
        port, steps = ota(node, big)
        assert node.got == big.app_path.read_bytes() and node.switched
        assert node.seen == list(range(40))
        whole, parts = sizes_of(port)
        assert len(whole) == 40 and not parts          # every piece one write, none paced
        assert port.clock.now - 1000.0 < 1.0           # and nothing waited for
        fractions = [f for f, _ in steps]
        assert fractions == sorted(fractions) and fractions[-1] == 1.0
        assert len(fractions) >= 40

    def test_no_more_than_the_window_is_ever_unanswered(self, big):
        import json

        node = OtaNode(chunk=1000, window=4)
        answered, ahead = [0], []

        def progress(fraction, message):
            if message == "Sending the firmware":
                answered[0] = round((fraction - 0.02) / 0.93 * 40)

        def counting(line):
            if "ota_chunk" in line:
                ahead.append(json.loads(line)["i"] + 1 - answered[0])
            return node(line)

        clock = Clock()
        port = FakePort(clock, counting)
        node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), big, progress)
        assert node.switched
        assert max(ahead) == 4 and ahead[3:] == [4] * 37   # full, and kept full

    def test_a_piece_lost_in_a_full_window_is_gone_back_to(self, big):
        # Piece 9 never arrives; 10, 11 and 12 were already on their way and
        # each answers "order, want 9". They are sent again from 9, once.
        node = OtaNode(chunk=1000, window=4)
        node.lose = {9}
        port, _ = ota(node, big)
        assert node.seen == list(range(9)) + [10, 11, 12] + list(range(9, 40))
        assert node.got == big.app_path.read_bytes() and node.switched
        whole, parts = sizes_of(port)
        assert not parts                               # it stayed on the fast way
        assert port.clock.now - 1000.0 < 1.0

    def test_the_first_piece_can_be_the_lost_one(self, big):
        node = OtaNode(chunk=1000, window=4)
        node.lose = {0}
        ota(node, big)
        assert node.seen[:3] == [1, 2, 3] and node.seen[3:] == list(range(40))
        assert node.got == big.app_path.read_bytes() and node.switched

    def test_a_lost_answer_is_covered_by_the_next_one(self, big):
        # The node wrote piece 5 and its answer never came. The answer to 6
        # says as much: nothing is sent twice.
        node = OtaNode(chunk=1000, window=4)
        node.drop_reply_to = {5}
        ota(node, big)
        assert node.seen == list(range(40)) and node.switched

    def test_a_timeout_drops_to_one_at_a_time_and_still_finishes(self, big, caplog):
        # The last piece is lost, so nothing comes after it to say so: ten
        # seconds pass, and the rest goes the slow way.
        node = OtaNode(chunk=1000, window=4)
        node.lose = {39}
        port, _ = ota(node, big)
        assert node.got == big.app_path.read_bytes() and node.switched
        assert node.seen == list(range(40))
        whole, parts = sizes_of(port)
        assert len(whole) == 40                        # 39 was sent fast once too
        assert len(parts) == 10                        # and once more, in parts
        assert port.clock.now - 1000.0 >= node_flash.PIECE_S
        said = [r.getMessage() for r in caplog.records if r.name == node_flash.__name__]
        assert any("nothing was answered at piece 40 of 40" in line for line in said)

    def test_after_a_timeout_everything_left_goes_slowly(self, big):
        # Piece 20 and the three behind it vanish: nothing is answered.
        node = OtaNode(chunk=1000, window=4)
        node.lose = {20, 21, 22, 23}
        port, _ = ota(node, big)
        assert node.got == big.app_path.read_bytes() and node.switched
        whole, parts = sizes_of(port)
        assert len(whole) == 24                        # 0..23 fast, and never again
        lines = [line for line in port.lines if "ota_chunk" in line]
        assert len(lines) == 24 + 20                   # 20..39 once more, one at a time

    def test_a_write_that_fails_drops_to_one_at_a_time(self, big):
        node = OtaNode(chunk=1000, window=4)
        clock = Clock()
        port = FakePort(clock, node)
        port.fail_writes = {8}                         # the begin, seven pieces, then this one
        node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), big, Steps())
        assert node.got == big.app_path.read_bytes() and node.switched
        whole, parts = sizes_of(port)
        assert len(whole) == 8 and parts               # the failed one was the last sent whole
        assert node.seen == list(range(40))            # half a line was never taken for a piece

    def test_a_write_that_fails_on_the_slow_way_is_the_end(self, big):
        node = OtaNode(chunk=1000)
        clock = Clock()
        port = FakePort(clock, node)
        port.fail_writes = {30}
        with pytest.raises(FlashError, match="port went away"):
            node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), big, Steps())
        assert not node.switched

    def test_a_damaged_line_drops_to_one_at_a_time(self, big):
        node = OtaNode(chunk=1000, window=4)
        node.damage = {12}
        port, _ = ota(node, big)
        assert node.got == big.app_path.read_bytes() and node.switched
        whole, parts = sizes_of(port)
        assert parts and len(whole) < 40

    def test_a_node_without_a_window_is_sent_one_piece_at_a_time(self, big):
        # Firmware 0.5.0: its reply to ota_begin has "chunk" and nothing else.
        node = OtaNode(chunk=1000)
        port, _ = ota(node, big)
        assert node.got == big.app_path.read_bytes() and node.switched
        assert node.seen == list(range(40))
        whole, parts = sizes_of(port)
        assert not whole and len(parts) == 40 * 10
        assert port.clock.now - 1000.0 > 3.9             # 400 pauses of 10 ms

    @pytest.mark.parametrize("window", [0, -1, 9, 1000, "4", True, 2.5])
    def test_a_window_that_makes_no_sense_is_no_window(self, big, window):
        node = OtaNode(chunk=1000, window=window)
        port, _ = ota(node, big)
        assert node.switched and not sizes_of(port)[0]

    def test_a_window_of_one_is_fast_and_one_at_a_time(self, big):
        node = OtaNode(chunk=1000, window=1)
        port, _ = ota(node, big)
        assert node.seen == list(range(40)) and node.switched
        assert not sizes_of(port)[1]

    def test_a_damaged_image_does_not_switch_on_the_fast_way_either(self, big):
        node = OtaNode(chunk=1000, window=4)
        node.corrupt = {17}
        with pytest.raises(FlashError, match="did not match"):
            ota(node, big)
        assert not node.switched and node.seen == list(range(40))

    def test_a_write_error_stops_the_fast_way_at_once(self, big):
        def failing(line):
            if "ota_begin" in line:
                return ['{"re":"ota_begin","ok":true,"chunk":1000,"window":4}']
            return ['{"re":"ota_chunk","ok":false,"error":"write"}']

        clock = Clock()
        port = FakePort(clock, failing)
        with pytest.raises(FlashError, match="could not write"):
            node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), big, Steps())
        assert len(port.lines) == 1 + 4                # the first window, and no more

    def test_a_node_that_goes_silent_on_the_fast_way(self, big):
        def silent(line):
            return ['{"re":"ota_begin","ok":true,"chunk":1000,"window":4}'] if "ota_begin" in line else []

        clock = Clock()
        port = FakePort(clock, silent)
        with pytest.raises(FlashError, match="stopped answering"):
            node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), big, Steps())
        # one window fast, then the slow way's own tries, and it stops
        assert len([line for line in port.lines if "ota_chunk" in line]) == 4 + node_flash.PIECE_TRIES

    def test_a_node_that_only_ever_says_order_is_given_up_on(self, big):
        def stubborn(line):
            if "ota_begin" in line:
                return ['{"re":"ota_begin","ok":true,"chunk":1000,"window":4}']
            return ['{"re":"ota_chunk","ok":false,"error":"order","want":0}'] if "ota_chunk" in line else []

        clock = Clock()
        port = FakePort(clock, stubborn)
        with pytest.raises(FlashError, match="lost count"):
            node_flash.ota_usb(Link(port, None, clock=clock, sleep=clock.sleep), big, Steps())
        assert len(port.lines) < 60                    # and not for ever

    def test_the_node_is_given_a_minute_to_erase_its_slot(self, big):
        node = OtaNode(chunk=1000, window=4)
        asked = []
        clock = Clock()
        link = Link(FakePort(clock, node), None, clock=clock, sleep=clock.sleep)
        ask = link.ask
        link.ask = lambda cmd, timeout=5.0: (asked.append((cmd["cmd"], timeout)), ask(cmd, timeout))[1]
        node_flash.ota_usb(link, big, Steps())
        assert asked[0] == ("ota_begin", node_flash.BEGIN_S)


class TestRunning:
    """The plumbing around the program, with a stand-in program: a line of
    Python that is not esptool and goes nowhere near a port."""

    def stand_in(self, monkeypatch, code: str) -> None:
        import sys

        monkeypatch.setattr(node_flash, "esptool_command", lambda: [sys.executable, "-c", code])

    def test_lines_arrive_as_they_are_said_and_the_exit_code_comes_back(self, monkeypatch):
        self.stand_in(monkeypatch, "import sys; print('one'); print(sys.argv[1:]); sys.exit(3)")
        heard = []
        code, said = node_flash.run_esptool(["--port", PORT, "chip-id"], heard.append)
        assert code == 3
        assert heard == ["one\n", f"['--port', '{PORT}', 'chip-id']\n"]
        assert said == "".join(heard)

    def test_a_program_that_hangs_is_stopped(self, monkeypatch):
        self.stand_in(monkeypatch, "import time; print('started', flush=True); time.sleep(60)")
        with pytest.raises(FlashError, match="was stopped"):
            node_flash.run_esptool(["--port", PORT, "chip-id"], timeout=0.5)

    def test_a_program_that_is_not_there(self, monkeypatch):
        monkeypatch.setattr(node_flash, "esptool_command", lambda: ["/nonexistent/esptool"])
        with pytest.raises(FlashError, match="could not be started"):
            node_flash.run_esptool(["--port", PORT, "chip-id"])
