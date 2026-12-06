"""Run with:  python -m pytest tools/counter-bridge/test_bridge.py
Needs nothing but pytest: no board, no pyserial, no network."""
from __future__ import annotations

import base64
import io
import json
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
import pytest  # noqa: E402

import bridge  # noqa: E402

#: Made up, like every token in these tests. No Zakvaska ever issued it.
TOKEN = "made-up-bridge-token-0123456789"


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


class TestLivePayload:
    def test_a_live_line_is_a_reading(self):
        line = '{"type":"live","g":431.0,"stable":false,"ts":124180}'
        assert bridge.live_payload(line) == {"g": 431.0, "stable": False}

    def test_a_status_line_is_the_nodes_state(self):
        assert bridge.live_payload('{"type":"status","state":"scale_off","ts":9}') == {"state": "scale_off"}

    @pytest.mark.parametrize("line", [
        "", "ESP-ROM:esp32s3", '{"type":"weight","g":5.0,"stable":true}', '{"type":"tare"}',
        '{"type":"live","g":"4"}', '{"type":"live"}', '{"type":"status"}', "[]",
    ])
    def test_nothing_else_is(self, line):
        assert bridge.live_payload(line) is None

    def test_a_settled_weight_is_still_an_event_to_keep(self):
        assert bridge.parse_line('{"type":"live","g":431.0,"stable":false}') is None
        assert bridge.parse_line('{"type":"weight","g":431.0,"stable":true}')["g"] == 431.0


class TestLiveLink:
    def make(self, answers):
        sent, logs, now = [], [], [0.0]

        def send(payload):
            sent.append(payload)
            answer = answers.pop(0) if answers else {}
            if isinstance(answer, Exception):
                raise answer
            return answer

        return bridge.LiveLink(send, clock=lambda: now[0], log=logs.append), sent, logs, now

    def test_a_command_in_the_answer_comes_back(self):
        link, _, _, _ = self.make([{"ok": True, "commands": ["tare"]}, {"ok": True, "commands": []}])
        assert link.push({"g": 4.0, "stable": True}) == ["tare"]
        assert link.push({"g": 0.0, "stable": True}) == []

    def test_only_commands_it_knows_reach_the_serial_port(self):
        link, _, _, _ = self.make([{"commands": ["tare", "factory_reset", 7]}])
        assert link.push({"g": 4.0, "stable": True}) == ["tare"]

    def test_a_server_that_is_down_is_left_alone_for_a_bit_and_said_once(self):
        link, sent, logs, now = self.make([OSError("refused"), OSError("refused"), {}])
        assert link.push({"g": 1.0, "stable": False}) == []
        for _ in range(9):                       # two seconds of readings
            now[0] += 0.2
            link.push({"g": 1.0, "stable": False})
        assert len(sent) == 1 and len(logs) == 1
        now[0] += 0.5
        link.push({"g": 1.0, "stable": False})   # tried again, still down, said nothing new
        assert len(sent) == 2 and len(logs) == 1
        now[0] += 2.1
        link.push({"g": 1.0, "stable": False})
        assert len(sent) == 3 and logs[-1] == "live readings getting through again"

    def test_a_zakvaska_from_before_the_endpoint_is_asked_once_a_minute(self):
        link, sent, logs, now = self.make([ValueError("HTTP 404"), ValueError("HTTP 404")])
        link.push({"g": 1.0, "stable": False})
        now[0] += 30
        link.push({"g": 1.0, "stable": False})
        assert len(sent) == 1 and "refused" in logs[0]
        now[0] += 31
        link.push({"g": 1.0, "stable": False})
        assert len(sent) == 2 and len(logs) == 1


class TestTagPayload:
    def test_a_tag_arriving(self):
        assert bridge.tag_payload('{"type":"tag","uid":"04a1b2c3d4e5f6","ts":20533}') == {
            "uid": "04a1b2c3d4e5f6", "present": True}

    def test_a_tag_leaving(self):
        assert bridge.tag_payload('{"type":"tag_gone","uid":"04a1b2c3d4e5f6","ts":41200}') == {
            "uid": "04a1b2c3d4e5f6", "present": False}

    def test_a_reader_that_stopped_answering_has_nothing_on_it(self):
        assert bridge.tag_payload('{"type":"nfc","state":"absent","ts":812}') == {"present": False}

    @pytest.mark.parametrize("line", [
        "", '{"type":"nfc","state":"ready","fw":"1.6","ts":830}', '{"type":"tag"}',
        '{"type":"tag","uid":7}', '{"type":"weight","g":5.0}', '{"type":"live","g":5.0}', "[]",
    ])
    def test_nothing_else_is_about_a_tag(self, line):
        assert bridge.tag_payload(line) is None

    def test_a_tag_is_neither_a_weight_nor_a_live_reading(self):
        line = '{"type":"tag","uid":"04a1b2c3d4e5f6","ts":1}'
        assert bridge.parse_line(line) is None and bridge.live_payload(line) is None


class TestCommandsForTheScalesScreen:
    def test_the_two_screen_commands_pass(self):
        assert bridge.allowed("tare")
        assert bridge.allowed("send 4444 0857617465720000 0b")
        assert bridge.allowed("send 4440 010100 02")
        assert bridge.allowed("send 4444  00")        # an empty payload

    @pytest.mark.parametrize("command", [
        "send a087 01 01",         # factory reset
        "send 8034 00 00",         # firmware update
        "send 4447 01 01",         # language: restarts the scale
        "send 4444 0857",          # no checksum on the end
        "send 4444 XYZ 00", "send 4444 08 08\nsend a087 01 01", "SEND 4444 08 08", "send 44440 08 08",
        "reboot", "", 7, None, "send 4444 " + "0" * 1401 + " 00",
    ])
    def test_nothing_else_does(self, command):
        assert not bridge.allowed(command)

    def test_the_led_stick_and_a_gift_sticker_pass(self):
        for line in ("led off", "led pulse", "led bar 0 a", "led bar 57 a", "led bar 100 g", "led bar 100 r",
                     "led pulse 4bb2ff", "led pulse ff4c39 4bb2ff ff6e00 ffffff",
                     "sticker 04a1b2c3d4e5f6 https://x.io/loaf/#n=Rye 5f"):
            assert bridge.allowed(line), line

    @pytest.mark.parametrize("command", [
        "led bar 101 a", "led bar 50 x", "led on", "led bar 50 a\ntare",
        "led pulse FF0000", "led pulse ff000", "led pulse ff0000 ", "led pulse ff0000\ntare",
        "led pulse 111111 222222 333333 444444 555555",
        "sticker deadbeef https://x.io/ 00",               # a fob's four-byte UID
        "sticker 04a1b2c3d4e5f6 http://192.168.1.2/ 00",   # not a public page
        "sticker 04a1b2c3d4e5f6 https://x.io/ a b 00",     # a space in the link
    ])
    def test_and_nothing_like_them(self, command):
        assert not bridge.allowed(command)

    def test_the_nodes_device_lines_go_to_the_live_endpoint(self):
        line = '{"type":"sticker","uid":"04a1b2c3d4e5f6","ok":true,"bytes":96,"ts":5}'
        assert bridge.live_payload(line) == {"line": {"type": "sticker", "uid": "04a1b2c3d4e5f6", "ok": True,
                                                      "bytes": 96, "ts": 5}}

    def test_the_link_hands_them_on(self):
        link = bridge.LiveLink(lambda p: {"commands": ["send 4444 0857 5f", "send a087 01 01", "tare"]},
                               clock=lambda: 0.0, log=lambda m: None)
        assert link.push({"g": 1.0, "stable": True}) == ["send 4444 0857 5f", "tare"]

    def test_an_ack_and_a_food_chosen_on_the_scale_go_to_the_live_endpoint(self):
        assert bridge.live_payload('{"type":"ack","op":"4444","ok":true,"ts":5}') == {"ack": "4444", "ok": True}
        assert bridge.live_payload('{"type":"ack","op":"4440","ok":false,"why":"not_connected","ts":5}') == {
            "ack": "4440", "ok": False}
        assert bridge.live_payload('{"type":"food","name":"Bread flour","ts":9}') == {"food": "Bread flour"}

    def test_a_long_line_is_written_in_pieces_with_a_newline_on_the_end(self):
        written, naps = [], []
        line = "send 4440 " + "ab" * 600 + " 00"
        bridge.write_line(written.append, line, sleep=naps.append)
        assert b"".join(written) == line.encode() + b"\n"
        assert max(len(piece) for piece in written) <= 128 and len(written) == 10
        assert len(naps) == 11                    # a pause after each piece, and one after the line


class TestSeveralBoards:
    PORTS = [port("/dev/cu.usbmodem1"), port("/dev/cu.usbmodem2")]

    def test_each_is_asked_its_name_and_the_right_one_is_taken(self):
        names = {"/dev/cu.usbmodem1": "box-node", "/dev/cu.usbmodem2": "counter-node"}
        assert bridge.find_port(self.PORTS, node="counter-node", ask=names.get) == "/dev/cu.usbmodem2"
        assert bridge.find_port(self.PORTS, node="box-node", ask=names.get) == "/dev/cu.usbmodem1"

    def test_one_board_is_not_asked_anything(self):
        asked = []
        assert bridge.find_port(self.PORTS[:1], node="counter-node", ask=asked.append) == "/dev/cu.usbmodem1"
        assert asked == []

    def test_a_board_that_says_nothing_is_not_guessed_at(self):
        with pytest.raises(LookupError):
            bridge.find_port(self.PORTS, node="counter-node", ask=lambda p: None)

    def test_two_that_say_the_same_name_is_an_error(self):
        with pytest.raises(LookupError):
            bridge.find_port(self.PORTS, node="counter-node", ask=lambda p: "counter-node")

    def test_a_nodes_name_is_read_from_its_first_line(self):
        hello = '{"type":"hello","node":"box-node","fw":"0.1.0","board":"xiao_esp32s3","camera":"ok"}'
        assert bridge.node_name(hello) == "box-node"
        assert bridge.node_name('{"type":"status","state":"scanning","ts":1}') is None
        assert bridge.node_name("ESP-ROM:esp32s3-20210327") is None


class TestTheBoxNode:
    def test_a_reading_becomes_the_body_for_the_box_endpoint(self):
        line = ('{"type":"box","device":"box-node","ts":30000,"air_c":24.31,"rh":61.20,'
                '"probes":{"28ff641e0f3c4a11":24.06}}')
        assert bridge.box_payload(line) == {
            "device": "box-node", "ts": 30000, "air_c": 24.31, "rh": 61.2,
            "probes": {"28ff641e0f3c4a11": 24.06}}

    def test_one_without_the_air_sensor(self):
        line = '{"type":"box","device":"box-node","ts":1,"probes":{"28ff641e0f3c4a11":24.06}}'
        assert "air_c" not in bridge.box_payload(line)

    def test_nothing_else_is_a_box_reading(self):
        for line in ("", '{"type":"box","probes":{}}', '{"type":"live","g":4}', '{"type":"weight","g":4.0}'):
            assert bridge.box_payload(line) is None
        assert bridge.parse_line('{"type":"box","air_c":24.3,"probes":{}}') is None

    def lines(self, data: bytes, image_id: int = 7, size: int = 3072) -> list[str]:
        import base64
        import zlib
        parts = [data[i:i + size] for i in range(0, len(data), size)]
        out = [json.dumps({"type": "image", "id": image_id, "bytes": len(data), "chunks": len(parts)},
                          separators=(",", ":"))]
        out += [json.dumps({"type": "chunk", "id": image_id, "i": i, "b64": base64.b64encode(p).decode()},
                           separators=(",", ":")) for i, p in enumerate(parts)]
        out.append(json.dumps({"type": "image_end", "id": image_id, "crc": f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"},
                              separators=(",", ":")))
        return out

    def test_a_photograph_is_put_back_together(self):
        data = bytes(range(256)) * 40
        assembler, got = bridge.ImageAssembler(log=lambda m: None), None
        for line in self.lines(data):
            got = assembler.feed(line) or got
        assert got == data

    def test_other_lines_between_the_pieces_do_not_matter(self):
        data = b"jpeg" * 3000
        assembler, got = bridge.ImageAssembler(log=lambda m: None), None
        for line in self.lines(data):
            assert assembler.feed('{"type":"box","air_c":24.3,"probes":{}}') is None
            got = assembler.feed(line) or got
        assert got == data

    def test_a_missing_piece_drops_the_photograph_and_says_so(self):
        data, said = b"jpeg" * 3000, []
        lines = self.lines(data)
        del lines[2]
        assembler = bridge.ImageAssembler(log=said.append)
        assert all(assembler.feed(line) is None for line in lines)
        assert said == ["a photograph arrived damaged and was dropped"]

    def test_a_damaged_piece_fails_the_checksum(self):
        data = b"jpeg" * 3000
        lines = self.lines(data)
        lines[1] = lines[1].replace("anBlZ", "anBlY", 1)
        assembler = bridge.ImageAssembler(log=lambda m: None)
        assert all(assembler.feed(line) is None for line in lines)

    def test_a_new_photograph_starting_abandons_the_old_one(self):
        first, second = b"a" * 5000, b"b" * 5000
        assembler, got = bridge.ImageAssembler(log=lambda m: None), []
        for line in self.lines(first, image_id=1)[:2] + self.lines(second, image_id=2):
            done = assembler.feed(line)
            if done:
                got.append(done)
        assert got == [second]

    def test_an_absurd_size_is_not_started(self):
        assembler = bridge.ImageAssembler(log=lambda m: None)
        assert assembler.feed('{"type":"image","id":1,"bytes":999999999,"chunks":4}') is None
        assert assembler.id is None


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class TestReleaseSeconds:
    def test_the_number_asked_for(self):
        assert bridge.release_seconds({"release": 30}) == 30.0
        assert bridge.release_seconds({"release": 2.5}) == 2.5

    @pytest.mark.parametrize("answer", [
        {}, None, [], "release", {"release": None}, {"release": "30"}, {"release": True},
        {"release": 0}, {"release": -5}, {"release": float("nan")}, {"release": float("inf")},
        {"release": bridge.MAX_RELEASE_S + 1},
    ])
    def test_anything_else_is_no_release(self, answer):
        assert bridge.release_seconds(answer) == 0.0


class TestHeartbeat:
    def make(self, answers):
        clock, sent, said = Clock(), [], []

        def send(payload):
            sent.append(payload)
            answer = answers.pop(0) if answers else {}
            if isinstance(answer, Exception):
                raise answer
            return answer

        return bridge.Heartbeat(send, "counter-node", clock=clock, log=said.append), clock, sent, said

    def test_says_where_it_is(self):
        heart, _, sent, _ = self.make([])
        heart.beat("/dev/cu.usbmodem1", True)
        assert sent == [{"port": "/dev/cu.usbmodem1", "node": "counter-node", "open": True}]
        assert not heart.released()

    def test_every_two_seconds_not_every_tick(self):
        heart, clock, sent, _ = self.make([])
        for _ in range(10):
            heart.beat("/dev/cu.usbmodem1", True)
            clock.now += 0.3
        assert len(sent) == 2

    def test_a_change_is_said_at_once(self):
        heart, clock, sent, _ = self.make([])
        heart.beat("/dev/cu.usbmodem1", True)
        clock.now += 0.1
        heart.beat("/dev/cu.usbmodem1", False)
        assert [p["open"] for p in sent] == [True, False]

    def test_lets_go_when_asked_and_takes_it_back_when_not(self):
        heart, clock, sent, said = self.make([{"release": 30}, {"release": 28}, {}])
        heart.beat("/dev/cu.usbmodem1", True)
        assert heart.released()
        clock.now += 0.1
        heart.beat("/dev/cu.usbmodem1", False)      # closed: said at once
        assert heart.released()
        clock.now += 2.0
        heart.beat("/dev/cu.usbmodem1", False)      # Zakvaska is done early
        assert not heart.released()
        assert len(sent) == 3
        assert "let go" in said[0] and "ours again" in said[-1]

    def test_a_release_runs_out_when_zakvaska_goes_quiet(self):
        heart, clock, _, _ = self.make([{"release": 10}] + [OSError("refused")] * 20)
        heart.beat("/dev/cu.usbmodem1", True)
        clock.now += 9.0
        heart.beat("/dev/cu.usbmodem1", False)
        assert heart.released()
        clock.now += 1.5
        heart.beat("/dev/cu.usbmodem1", False)
        assert not heart.released()

    def test_an_older_zakvaska_is_asked_once_a_minute(self):
        heart, clock, sent, _ = self.make([ValueError("HTTP 404")] * 5)
        for _ in range(50):
            heart.beat("/dev/cu.usbmodem1", True)
            heart.beat("/dev/cu.usbmodem1", False)
            clock.now += 1.0
        assert len(sent) == 1
        assert not heart.released()
        clock.now += 15.0
        heart.beat("/dev/cu.usbmodem1", True)
        assert len(sent) == 2

    def test_no_board_is_said_too(self):
        heart, _, sent, _ = self.make([])
        heart.beat(None, False)
        assert sent == [{"port": None, "node": "counter-node", "open": False}]


class TestRedact:
    @pytest.mark.parametrize("line", [
        '{"type":"debug","psk":"SENTINEL-psk","ssid":"ExampleNet"}',
        '{"cmd":"provision","ssid":"ExampleNet","psk":"SENTINEL-psk","token":"SENTINEL-token"}',
        '{"type":"debug", "token" : "SENTINEL-token", "ssid":"ExampleNet"}',
        '{"ssid":"ExampleNet","psk":"SENTINEL-psk cut off',
        '{"ssid":"ExampleNet","psk":"SENTINEL \\" , } psk"}',
    ])
    def test_a_password_or_token_is_never_logged(self, line):
        out = bridge.redact(line)
        assert "SENTINEL" not in out and "***" in out
        assert "ExampleNet" in out

    def test_other_lines_are_untouched(self):
        line = '{"type":"status","state":"wifi_up","ip":"192.0.2.7","ts":5}'
        assert bridge.redact(line) == line
        assert bridge.redact(line, TOKEN) == line

    @pytest.mark.parametrize("line", [
        "X-Node-Token: SENTINEL-token-0123456789",
        "x-node-token: SENTINEL-token-0123456789, ExampleNet",
        "headers={'Content-Type': 'application/json', 'X-Node-Token': 'SENTINEL-token-0123456789'} ExampleNet",
        '{"X-Node-Token": "SENTINEL-token-0123456789", "ssid": "ExampleNet"}',
        "X-Node-Token=SENTINEL-token-0123456789 ExampleNet",
        "X-Node-Token: 'SENTINEL-token cut off",
    ])
    def test_the_header_is_never_logged(self, line):
        out = bridge.redact(line)
        assert "SENTINEL" not in out and "***" in out
        assert "Content-Type" not in line or "application/json" in out

    @pytest.mark.parametrize("line", [
        f"refused, dropped: {{'type': 'tare'}} (HTTP 400: b'{TOKEN}')",
        f"lost /dev/cu.usbmodem1: {TOKEN}",
        f"{TOKEN}{TOKEN}",
        f"board: {{\"type\":\"debug\",\"said\":\"{TOKEN}\"}}",
    ])
    def test_this_bridges_own_token_is_never_logged_wherever_it_turns_up(self, line):
        out = bridge.redact(line, TOKEN)
        assert TOKEN not in out and "***" in out


def token_at(tmp_path, text=TOKEN + "\n", mode=0o600):
    path = tmp_path / "bridge-token"
    path.write_text(text)
    path.chmod(mode)
    return str(path)


class TestTheTokenFile:
    def test_it_is_read_and_the_line_end_dropped(self, tmp_path):
        assert bridge.read_token(token_at(tmp_path)) == TOKEN
        assert bridge.read_token(token_at(tmp_path, f"  {TOKEN}  \r\n", 0o400)) == TOKEN

    @pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660, 0o606, 0o666, 0o620, 0o602, 0o610, 0o601, 0o777])
    def test_one_that_others_can_get_at_is_refused_in_plain_words(self, tmp_path, mode):
        path = token_at(tmp_path, mode=mode)

        with pytest.raises(bridge.TokenFileError) as said:
            bridge.read_token(path)

        message = str(said.value)
        assert "can be read by other users" in message and f"chmod 600 {path}" in message
        assert f"{mode:04o}" in message
        assert TOKEN not in message

    @pytest.mark.parametrize("text", [
        "", "\n", "short", "two words-0123456789abcdef", TOKEN + "\n" + TOKEN + "\n",
        "x" * 65, '{"token": "' + TOKEN + '"}',
    ])
    def test_one_that_does_not_hold_a_token_is_refused_without_quoting_it(self, tmp_path, text):
        with pytest.raises(bridge.TokenFileError) as said:
            bridge.read_token(token_at(tmp_path, text))

        assert "does not hold a token" in str(said.value)
        assert TOKEN not in str(said.value) and "short" not in str(said.value)

    def test_one_that_is_not_there_is_said(self, tmp_path):
        with pytest.raises(bridge.TokenFileError, match="could not be read"):
            bridge.read_token(str(tmp_path / "nothing-here"))

    def test_a_directory_is_not_a_token(self, tmp_path):
        with pytest.raises(bridge.TokenFileError):
            bridge.read_token(str(tmp_path))

    def test_which_file_the_option_then_the_environment_then_the_usual_place(self, tmp_path):
        env = {bridge.TOKEN_ENV: "/somewhere/from-env"}
        usual = bridge.os.path.expanduser(bridge.TOKEN_FILE)

        assert bridge.token_file("/given", env, exists=lambda p: True) == "/given"
        assert bridge.token_file(None, env, exists=lambda p: True) == "/somewhere/from-env"
        assert bridge.token_file(None, {}, exists=lambda p: p == usual) == usual
        # Nothing said and nothing there: a bridge with no token, which is not an error.
        assert bridge.token_file(None, {}, exists=lambda p: False) is None
        # A file that was named is never quietly skipped for not being there.
        assert bridge.token_file(None, env, exists=lambda p: False) == "/somewhere/from-env"

    def test_the_bridge_will_not_start_on_a_file_others_can_read(self, tmp_path, monkeypatch, capsys):
        path = token_at(tmp_path, mode=0o644)
        monkeypatch.setattr(sys, "argv", ["bridge.py", "--token-file", path])
        monkeypatch.setattr(bridge, "find_port", lambda **_: pytest.fail("it went on to look for a board"))

        with pytest.raises(SystemExit) as stopped:
            bridge.main()

        assert "can be read by other users" in str(stopped.value.code)
        assert TOKEN not in str(stopped.value.code) + "".join(capsys.readouterr())

    def test_nor_on_a_named_file_that_is_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["bridge.py"])
        monkeypatch.setenv(bridge.TOKEN_ENV, str(tmp_path / "nothing-here"))
        monkeypatch.setattr(bridge, "find_port", lambda **_: pytest.fail("it went on to look for a board"))

        with pytest.raises(SystemExit, match="could not be read"):
            bridge.main()

    @pytest.mark.parametrize("argv", [["--token", TOKEN], ["--token=" + TOKEN], ["--tok", TOKEN]])
    def test_there_is_no_way_to_give_the_token_on_the_command_line(self, argv, capsys):
        with pytest.raises(SystemExit) as stopped:
            bridge.arguments().parse_args(argv)

        assert stopped.value.code == 2
        assert "--token " not in bridge.arguments().format_help().replace("--token-file", "")


class Wire:
    """What `urllib.request.urlopen` was handed, and an answer for it."""

    def __init__(self, monkeypatch, status=200, body=b"{}"):
        self.requests, self.status, self.body = [], status, body
        monkeypatch.setattr(bridge.urllib.request, "urlopen", self.open)

    def open(self, request, timeout=None):
        self.requests.append(request)
        if self.status >= 400:
            raise bridge.urllib.error.HTTPError(request.full_url, self.status, "no", {}, io.BytesIO(self.body))
        return io.BytesIO(self.body)

    def tokens(self):
        return [request.get_header("X-node-token") for request in self.requests]


class TestTheTokenOnEveryPost:
    def test_a_post_carries_it(self, monkeypatch):
        wire = Wire(monkeypatch)
        bridge.post("http://zakvaska.test/api/sensors/scale", {"type": "tare"}, token=TOKEN)
        assert wire.tokens() == [TOKEN]

    def test_a_photograph_carries_it(self, monkeypatch):
        wire = Wire(monkeypatch)
        bridge.post_image("http://zakvaska.test/api/sensors/box/image", b"jpeg", "box-node", token=TOKEN)
        assert wire.tokens() == [TOKEN]
        assert wire.requests[0].get_header("X-device") == "box-node"

    def test_a_bridge_with_no_token_sends_no_header(self, monkeypatch):
        wire = Wire(monkeypatch)
        bridge.post("http://zakvaska.test/api/sensors/scale", {"type": "tare"})
        bridge.post_image("http://zakvaska.test/api/sensors/box/image", b"jpeg", "box-node")
        assert wire.tokens() == [None, None]

    def test_a_401_is_not_paired_and_any_other_refusal_is_not(self, monkeypatch):
        Wire(monkeypatch, status=401, body=b'{"detail":"no"}')
        with pytest.raises(bridge.NotPaired):
            bridge.post("http://zakvaska.test/api/sensors/scale", {"type": "tare"}, token=TOKEN)
        with pytest.raises(bridge.NotPaired):
            bridge.post_image("http://zakvaska.test/api/sensors/box/image", b"jpeg", "box-node")

        Wire(monkeypatch, status=422)
        with pytest.raises(ValueError) as refused:
            bridge.post("http://zakvaska.test/api/sensors/scale", {"type": "tare"}, token=TOKEN)
        assert not isinstance(refused.value, bridge.NotPaired)

    def test_what_went_wrong_never_names_the_token(self, monkeypatch):
        for status in (401, 403, 422, 500):
            Wire(monkeypatch, status=status)
            with pytest.raises((ValueError, OSError)) as failed:
                bridge.post("http://zakvaska.test/api/sensors/scale", {"type": "tare"}, token=TOKEN)
            assert TOKEN not in str(failed.value) + repr(failed.value)

    def test_every_endpoint_the_bridge_posts_to_gets_it(self, tmp_path, monkeypatch, capsys):
        """The bridge itself, start to finish, against a board that says one
        of everything and a Zakvaska that is a list."""
        wire = Wire(monkeypatch, body=b'{"commands": []}')
        photo = b"\xff\xd8 a photograph \xff\xd9"
        lines = [
            '{"type":"weight","g":518.0,"stable":true,"ts":1}',
            '{"type":"live","g":12.0,"stable":false}',
            '{"type":"tag","uid":"04a1b2c3d4e5f6"}',
            '{"type":"box","air_c":27.5,"rh":70}',
            json.dumps({"type": "image", "id": 1, "bytes": len(photo), "chunks": 1}, separators=(",", ":")),
            json.dumps({"type": "chunk", "id": 1, "i": 0, "b64": base64.b64encode(photo).decode()},
                       separators=(",", ":")),
            json.dumps({"type": "image_end", "id": 1, "crc": f"{zlib.crc32(photo):08x}"},
                       separators=(",", ":")),
        ]

        def read_board(port, on_line, baud=115200, keep=lambda: True):
            on_line(None, None)
            for line in lines:
                on_line(line, None)
            raise KeyboardInterrupt

        monkeypatch.setattr(bridge, "read_board", read_board)
        monkeypatch.setattr(sys, "argv", ["bridge.py", "--port", "/dev/cu.usbmodem-fake1", "--verbose",
                                          "--url", "http://zakvaska.test", "--token-file", token_at(tmp_path)])

        bridge.main()

        posted = {request.full_url.removeprefix("http://zakvaska.test") for request in wire.requests}
        assert posted == {
            "/api/nodes/bridge", "/api/sensors/scale", "/api/sensors/scale/live",
            "/api/sensors/tag", "/api/sensors/box", "/api/sensors/box/image",
        }
        assert set(wire.tokens()) == {TOKEN}
        assert TOKEN not in "".join(capsys.readouterr())

    def test_a_dry_run_reads_no_token_file(self, tmp_path, monkeypatch):
        wire = Wire(monkeypatch)
        monkeypatch.setattr(bridge, "read_board", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt))
        monkeypatch.setattr(bridge, "read_token", lambda path: pytest.fail("a dry run read the token"))
        monkeypatch.setattr(sys, "argv", ["bridge.py", "--port", "/dev/cu.usbmodem-fake1", "--dry-run",
                                          "--token-file", token_at(tmp_path)])
        bridge.main()
        assert wire.requests == []


class TestPairing:
    """A Zakvaska that says 401: said once, asked again once a minute."""

    def make(self, has_token=False):
        clock, said = Clock(), []
        return bridge.Pairing(has_token, clock=clock, log=said.append), clock, said

    @staticmethod
    def answering(answers, sent):
        def do():
            sent.append(1)
            answer = answers.pop(0) if answers else {}
            if isinstance(answer, Exception):
                raise answer
            return answer
        return do

    def test_an_answer_is_passed_straight_back(self):
        pairing, _, said = self.make()
        assert pairing.send(lambda: {"commands": ["tare"]}) == {"commands": ["tare"]}
        assert said == [] and not pairing.refused

    def test_a_401_is_said_once_and_asked_again_once_a_minute(self):
        pairing, clock, said = self.make()
        sent = []
        do = self.answering([bridge.NotPaired("HTTP 401")] * 10, sent)

        for _ in range(60 * 5 * 3):         # three minutes of live readings
            with pytest.raises(bridge.NotPaired):
                pairing.send(do)
            clock.now += 0.2

        assert len(sent) == 3
        assert len(said) == 1 and "Pair a bridge" in said[0] and "has no token" in said[0]
        assert bridge.TOKEN_FILE in said[0]

    def test_with_a_token_it_says_the_token_is_not_known(self):
        pairing, _, said = self.make(has_token=True)
        with pytest.raises(bridge.NotPaired):
            pairing.send(self.answering([bridge.NotPaired("HTTP 401")], []))
        assert "does not know this bridge's token" in said[0] and "Pair it again" in said[0]

    def test_once_it_is_let_in_that_is_said_once_and_posts_flow_again(self):
        pairing, clock, said = self.make()
        sent = []
        do = self.answering([bridge.NotPaired("HTTP 401"), {"ok": True}], sent)
        with pytest.raises(bridge.NotPaired):
            pairing.send(do)
        clock.now += 61

        assert pairing.send(do) == {"ok": True}
        for _ in range(5):
            pairing.send(do)

        assert len(sent) == 7
        assert len(said) == 2 and "getting through again" in said[1]

    def test_turned_away_again_later_is_said_again(self):
        pairing, clock, said = self.make(has_token=True)
        do = self.answering([bridge.NotPaired("HTTP 401"), {}, bridge.NotPaired("HTTP 401")], [])
        with pytest.raises(bridge.NotPaired):
            pairing.send(do)
        clock.now += 61
        pairing.send(do)
        with pytest.raises(bridge.NotPaired):
            pairing.send(do)
        assert [("does not know" in m) for m in said] == [True, False, True]

    def test_a_zakvaska_that_is_down_is_not_a_refusal(self):
        pairing, _, said = self.make()
        sent = []
        do = self.answering([OSError("refused")] * 3, sent)
        for _ in range(3):
            with pytest.raises(OSError):
                pairing.send(do)
        assert len(sent) == 3 and said == [] and not pairing.refused

    def test_down_in_the_middle_of_it_changes_nothing(self):
        pairing, clock, said = self.make()
        do = self.answering([bridge.NotPaired("HTTP 401"), OSError("refused")], [])
        with pytest.raises(bridge.NotPaired):
            pairing.send(do)
        clock.now += 61
        with pytest.raises(OSError):
            pairing.send(do)
        assert pairing.refused and len(said) == 1

    def test_a_refusal_of_what_was_sent_means_the_pairing_held(self):
        pairing, clock, said = self.make()
        do = self.answering([bridge.NotPaired("HTTP 401"), ValueError("HTTP 422")], [])
        with pytest.raises(bridge.NotPaired):
            pairing.send(do)
        clock.now += 61
        with pytest.raises(ValueError):
            pairing.send(do)
        assert not pairing.refused and "getting through again" in said[-1]

    def test_settled_weights_wait_for_the_pairing_and_are_not_dropped(self):
        pairing, clock, said = self.make()
        delivered, refusing = [], [True]

        def post(event):
            if refusing[0]:
                raise bridge.NotPaired("HTTP 401")
            delivered.append(event)

        logs = []
        box = bridge.Outbox(lambda e: pairing.send(lambda: post(e)), clock=clock, log=logs.append)
        box.add({"n": 1})
        box.add({"n": 2})
        assert [e["n"] for e in box.queue] == [1, 2] and logs == []

        refusing[0] = False
        box.flush()                          # still the quiet minute
        assert delivered == []
        clock.now += 61
        box.flush()
        assert delivered == [{"n": 1}, {"n": 2}] and not box.queue
        assert len(said) == 2

    def test_the_live_links_and_the_heartbeat_say_nothing_of_their_own(self):
        pairing, clock, said = self.make()
        sent, logs = [], []
        do = self.answering([bridge.NotPaired("HTTP 401")] * 9, sent)
        live = bridge.LiveLink(lambda p: pairing.send(do), clock=clock, log=logs.append)
        heart = bridge.Heartbeat(lambda p: pairing.send(do), "counter-node", clock=clock, log=logs.append)

        for _ in range(100):
            assert live.push({"g": 1.0, "stable": True}) == []
            heart.beat("/dev/cu.usbmodem1", True)
            clock.now += 0.5

        assert len(sent) == 1 and len(said) == 1 and logs == []
        assert not heart.released()
        # Paired: the very next minute's post gets through and so does the rest.
        clock.now += 11
        live = bridge.LiveLink(lambda p: pairing.send(lambda: {"commands": ["tare"]}), clock=clock,
                               log=logs.append)
        assert live.push({"g": 1.0, "stable": True}) == ["tare"]

    def test_a_release_in_hand_still_runs_out_while_turned_away(self):
        pairing, clock, _ = self.make()
        do = self.answering([{"release": 10}] + [bridge.NotPaired("HTTP 401")] * 5, [])
        heart = bridge.Heartbeat(lambda p: pairing.send(do), "counter-node", clock=clock, log=lambda m: None)
        heart.beat("/dev/cu.usbmodem1", True)
        assert heart.released()
        clock.now += 5
        heart.beat("/dev/cu.usbmodem1", False)
        assert heart.released()
        clock.now += 6
        assert not heart.released()
