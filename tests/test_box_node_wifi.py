"""The box node over Wi-Fi: its readings and photographs come as lines to
`/api/nodes/lines`, as the counter node's do, and are kept as the bridge's
posts to `/api/sensors/box` are. It is told nothing but an update.

The node is `tests/fake_node.py`'s; the photographs are drawn
(`tests/synth_jars.py`). Nothing here touches a serial port or the network.
"""

from __future__ import annotations

import base64
import json
import shutil
import zlib

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import BoxFrame, BoxReading, Probe
from app.services import box_aim, box_live, box_node, node_lines, nodes
from app.services.node_lines import registry
from tests import fake_node
from tests.fake_node import FakeNode
from tests.synth_jars import Jar as Drawn
from tests.synth_jars import jpeg

ROM = "28ff641e0f3c4a11"
CHUNK = 3072  # the node's IMAGE_CHUNK_BYTES


@pytest.fixture(autouse=True)
def _fresh():
    box_live.live.reset()
    box_live.aim.reset()
    box_live.view.reset()
    box_aim.reset()
    box_node.assembler.reset()
    shutil.rmtree(get_settings().box_dir, ignore_errors=True)
    yield
    box_live.live.reset()
    box_live.aim.reset()
    box_live.view.reset()
    box_aim.reset()
    box_node.assembler.reset()
    shutil.rmtree(get_settings().box_dir, ignore_errors=True)


@pytest.fixture
def bench(monkeypatch):
    return fake_node.setup(monkeypatch)[0]


@pytest.fixture
def box(bench, session) -> FakeNode:
    board = FakeNode(node="box-node", fw="0.3.0", mac="aa:bb:cc:dd:ee:0b")
    fake_node.pair(session, board)
    return board


def photo_lines(data: bytes, ident: int = 1, crc: str | None = None) -> list[str]:
    """A photograph as the node says it: `image`, its chunks, `image_end`."""
    pieces = [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)]
    lines = [json.dumps({"type": "image", "id": ident, "bytes": len(data), "chunks": len(pieces), "ts": 5})]
    lines += [json.dumps({"type": "chunk", "id": ident, "i": i, "b64": base64.b64encode(p).decode()})
              for i, p in enumerate(pieces)]
    lines.append(json.dumps({"type": "image_end", "id": ident,
                             "crc": crc or f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"}))
    return lines


def by_post(lines: list[str], limit: int = 8192) -> list[list[str]]:
    """Lines into posts as the node's queue makes them: whole lines, 8 kB at most."""
    posts, body, size = [], [], 0
    for line in lines:
        if body and size + len(line) + 1 > limit:
            posts.append(body)
            body, size = [], 0
        body.append(line)
        size += len(line) + 1
    return posts + [body] if body else posts


class TestReadings:
    def test_a_reading_is_held_live_and_written_down(self, client, session, box):
        line = json.dumps({"type": "box", "device": "box-node", "ts": 1000, "air_c": 26.5,
                           "rh": 70.0, "probes": {ROM: 25.9}})

        assert box.post(client, line).status_code == 200

        assert box_live.live.probe(ROM, _now()) is not None
        kept = session.scalars(select(BoxReading)).one()
        assert (kept.air_c, kept.rh_pct, kept.device) == (26.5, 70.0, "box-node")
        assert session.scalars(select(Probe)).one().rom == ROM

    def test_a_reading_with_nothing_in_it_is_passed_over(self, client, session, box):
        assert box.post(client, '{"type":"box","ts":1,"probes":{}}').status_code == 200
        assert session.scalars(select(BoxReading)).first() is None

    def test_the_box_is_told_nothing_meant_for_the_counter_node(self, client, box, monkeypatch):
        monkeypatch.setattr(node_lines, "counter_commands", lambda *a, **k: ["led off"])

        assert box.post(client).json() == {"commands": []}


class TestPhotographs:
    def test_a_photograph_over_several_posts_is_kept(self, client, session, box):
        data, _ = jpeg([Drawn(level=0.5)], size=(640, 480))
        posts = by_post(photo_lines(data))
        assert len(posts) > 1

        for lines in posts:
            assert box.post(client, *lines).status_code == 200

        frame = session.scalars(select(BoxFrame)).one()
        assert frame.device == "box-node"
        assert (get_settings().box_dir / frame.path).read_bytes() == data

    def test_one_that_fails_its_checksum_is_dropped(self, client, session, box):
        data, _ = jpeg([Drawn(level=0.5)], size=(640, 480))

        for lines in by_post(photo_lines(data, crc="00000000")):
            box.post(client, *lines)

        assert session.scalars(select(BoxFrame)).first() is None

    def test_one_with_a_piece_missing_is_dropped(self, client, session, box):
        data, _ = jpeg([Drawn(level=0.5)], size=(640, 480))
        lines = photo_lines(data)
        del lines[2]

        box.post(client, *lines[:3])
        box.post(client, *lines[3:])

        assert session.scalars(select(BoxFrame)).first() is None

    def test_a_new_photograph_starts_over(self, client, session, box):
        first, _ = jpeg([Drawn(level=0.5)], size=(640, 480))
        second, _ = jpeg([Drawn(level=0.3)], size=(640, 480))
        lost = photo_lines(first, ident=1)

        box.post(client, *lost[:2])  # the node restarted half way through
        for lines in by_post(photo_lines(second, ident=1)):
            box.post(client, *lines)

        frame = session.scalars(select(BoxFrame)).one()
        assert (get_settings().box_dir / frame.path).read_bytes() == second

    def test_the_counter_node_cannot_send_one(self, client, session, bench):
        counter = FakeNode()
        fake_node.pair(session, counter)
        data, _ = jpeg([Drawn(level=0.5)], size=(640, 480))

        for lines in by_post(photo_lines(data)):
            counter.post(client, *lines)

        assert session.scalars(select(BoxFrame)).first() is None


class TestAnUpdate:
    def test_the_box_node_is_offered_its_own_firmware(self, client, session, box, bench, tmp_path):
        newer = bench.carry(fake_node.make_bundle(tmp_path, "0.3.1", node="box-node"))
        bench.carry(fake_node.make_bundle(tmp_path, "0.9.0"))  # the counter node's, not for it
        box.post(client)

        assert nodes.request_update(session, "box-node") == "wifi"

        assert box.post(client).json()["ota"] == {
            "url": "/api/nodes/firmware/esp32s3.bin", "version": "0.3.1",
            "size": newer.app_size, "sha256": newer.app_sha256,
        }
        served = client.get("/api/nodes/firmware/esp32s3.bin", headers=box.headers())
        assert served.status_code == 200 and served.content == newer.app_path.read_bytes()
        assert nodes.panel(session).box.newer == "0.3.1"

    def test_a_rollback_is_said_on_the_card(self, client, session, box, bench, tmp_path):
        bench.carry(fake_node.make_bundle(tmp_path, "0.3.1", node="box-node"))
        box.post(client)
        nodes.request_update(session, "box-node")

        box.post(client, '{"type":"status","state":"ota_start"}')
        box.post(client, '{"type":"status","state":"rollback"}')

        assert registry.get(box.mac).offer.error == "rollback"
        page = client.get("/settings/node?part=status").text
        assert "did not go through" in page and "went back" in page

    def test_a_feed_in_progress_does_not_hold_it_up(self, client, session, box, bench, tmp_path, monkeypatch):
        bench.carry(fake_node.make_bundle(tmp_path, "0.3.1", node="box-node"))
        box.post(client)
        nodes.request_update(session, "box-node")
        monkeypatch.setattr(node_lines, "feeding_in_progress", lambda: True)

        assert "ota" in box.post(client).json()


def _now():
    from app.models.base import utcnow

    return utcnow()


class TestAiming:
    """Placing jars and turning a lens by a photograph every five minutes is
    no way to look: for ten minutes the node is asked for one every few
    seconds, and those are shown and never kept."""

    def test_start_tells_the_node_once_and_again_only_after_a_while(self, client, box):
        assert client.post("/box/aim", follow_redirects=False).status_code == 303

        (line,) = box.post(client).json()["commands"]
        assert line.startswith("aim ") and 590 <= int(line[4:]) <= 600
        assert box.post(client).json() == {"commands": []}

    def test_stop_tells_it_to_stop(self, client, box):
        client.post("/box/aim")
        box.post(client)
        client.post("/box/aim/stop")

        assert box.post(client).json() == {"commands": ["aim 0"]}
        assert box.post(client).json() == {"commands": []}

    def test_nothing_is_said_when_nobody_is_aiming(self, client, box):
        assert box.post(client).json() == {"commands": []}

    def test_a_photograph_while_aiming_is_shown_and_not_kept(self, client, session, box):
        client.post("/box/aim")
        data, _ = jpeg([Drawn(level=0.5)], size=(640, 480))

        for lines in by_post(photo_lines(data)):
            box.post(client, *lines)

        assert session.scalars(select(BoxFrame)).first() is None
        assert client.get("/box/aim/photo.jpg").content == data
        state = client.get("/box/aim/state").json()
        assert state["on"] and state["seq"] == 1 and state["sharp"] > 0
        page = client.get("/box/aim")
        assert page.status_code == 200 and "/box/aim/photo.jpg" in page.text

    def test_one_that_comes_when_not_aiming_is_kept_and_shown(self, client, session, box):
        data, _ = jpeg([Drawn(level=0.5)], size=(640, 480))
        for lines in by_post(photo_lines(data)):
            box.post(client, *lines)

        assert session.scalars(select(BoxFrame)).one()
        assert client.get("/box/aim/photo.jpg").content == data

    def test_a_sharp_picture_scores_over_the_same_one_blurred(self):
        import io

        from PIL import Image, ImageFilter

        data, _ = jpeg([Drawn(level=0.5)], size=(640, 480))
        sharp = Image.open(io.BytesIO(data))
        assert box_aim.sharpness(sharp) > 2 * box_aim.sharpness(sharp.filter(ImageFilter.GaussianBlur(2)))

    def test_the_page_before_any_photograph(self, client):
        page = client.get("/box/aim")
        assert page.status_code == 200 and "No photograph yet" in page.text
        assert client.get("/box/aim/photo.jpg").status_code == 404

    def test_aiming_with_nothing_coming_says_so(self, client, box, monkeypatch):
        client.post("/box/aim")
        assert client.get("/box/aim/state").json()["trouble"] is None

        box.post(client, '{"type":"status","state":"camera_absent","ts":9}')
        monkeypatch.setattr(box_aim, "QUIET_S", 0)

        assert "camera is not answering" in client.get("/box/aim/state").json()["trouble"]
