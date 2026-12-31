"""The box follows its jars and says when it does not look normal
(services/box_track.py), tested on drawn frames moved about."""

from __future__ import annotations

import io
import json

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import select

from app.models import BoxFrame, JarRoi, RiseLabel, RiseReading
from app.services import box, box_track, rise_dataset
from tests.synth_jars import Jar as Drawn
from tests.synth_jars import frame as draw_frame
from tests.test_box import T0, clock, jar, mark, post_frame  # noqa: F401 - fixtures
from tests.test_box import _fresh_box  # noqa: F401 - autouse fixture
from tests.test_rise_dataset import collect, frames


def shifted(jars: list[Drawn], dx: int = 0, dy: int = 0, *, basket: bool = False, lit: bool = True) -> bytes:
    """A drawn frame as the camera sees it after a nudge of (dx, dy) pixels,
    with a proofing basket set down in front if asked."""
    made = draw_frame(jars, lit=lit)
    image = made.image.convert("RGB")
    moved = Image.new("RGB", image.size, image.getpixel((5, 5)))
    moved.paste(image, (dx, dy))
    if basket:
        w, h = moved.size
        ImageDraw.Draw(moved).ellipse([w * 0.02, h * 0.55, w * 0.55, h * 1.1], fill=(70, 55, 40))
    out = io.BytesIO()
    moved.save(out, format="JPEG", quality=85)
    return out.getvalue()


def post(client, data: bytes):
    return client.post("/api/sensors/box/image", content=data,
                       headers={"Content-Type": "image/jpeg", "X-Device": "box-node"})


def latest(session) -> BoxFrame:
    return frames(session)[-1]


def drawn_on(client, jar, level=0.3):
    _, made = post_frame(client, [Drawn(level)])
    mark(client, jar, made.rois[0])
    return made.rois[0]


class TestFollowing:
    def test_a_nudged_camera_moves_the_box_and_the_level_still_reads(self, client, session, clock, jar):
        roi = drawn_on(client, jar)
        clock.tick(minutes=5)
        answer = post(client, shifted([Drawn(0.45)], dx=96, dy=24))   # 6% and 2% of the frame
        frame = latest(session)
        assert frame.unusual is None
        x, y, w, h = rise_dataset.frame_rois(frame)[jar.id]
        assert abs(x - (roi[0] + 0.06)) <= 0.015 and abs(y - (roi[1] + 0.02)) <= 0.015
        level = answer.json()["jars"][0]["level"]
        assert abs(level - 0.45) <= 0.03

    def test_the_drawn_box_is_left_as_drawn(self, client, session, clock, jar):
        roi = drawn_on(client, jar)
        clock.tick(minutes=5)
        post(client, shifted([Drawn(0.3)], dx=96))
        kept = session.scalars(select(JarRoi)).one()
        assert (kept.x, kept.y) == (roi[0], roi[1])

    def test_the_next_frame_starts_from_where_the_camera_was(self, client, session, clock, jar, monkeypatch):
        monkeypatch.setattr(box_track, "CAMERA_X", 0.07)
        drawn_on(client, jar)
        for step in (1, 2):
            clock.tick(minutes=5)
            post(client, shifted([Drawn(0.3)], dx=96 * step))   # 12% in all, more than one reach
        assert latest(session).unusual is None
        assert abs(json.loads(latest(session).track_json)["camera"][0] - 0.12) <= 0.015


class TestNotNormal:
    def test_the_light_off_is_dark_and_reads_nothing(self, client, session, clock, jar):
        drawn_on(client, jar)
        clock.tick(minutes=5)
        answer = post(client, shifted([Drawn(0.3)], lit=False))
        assert latest(session).unusual == box_track.DARK and answer.json()["jars"] == []

    def test_a_basket_in_the_box_is_busy_and_reads_nothing(self, client, session, clock, jar):
        drawn_on(client, jar)
        clock.tick(minutes=5)
        answer = post(client, shifted([Drawn(0.3)], basket=True))
        frame = latest(session)
        assert frame.unusual == box_track.BUSY_REASON and frame.unusual_by == "auto"
        assert answer.json()["jars"] == []

    def test_jars_set_out_somewhere_else_is_moved(self, client, session, clock, jar):
        drawn_on(client, jar)
        clock.tick(minutes=5)
        post(client, shifted([Drawn(0.3), Drawn(0.5), Drawn(0.4)]))
        assert latest(session).unusual in (box_track.MOVED, box_track.BUSY_REASON)

    def test_a_frame_not_normal_is_not_offered_for_marking(self, client, session, clock, jar):
        collect(client)
        drawn_on(client, jar)
        clock.tick(minutes=5)
        post(client, shifted([Drawn(0.3)], basket=True))
        offered = {i.frame.id for i in rise_dataset.items(session)}
        assert latest(session).id not in offered and len(offered) == 1
        assert rise_dataset.progress(session).left_out == {box_track.BUSY_REASON: 1}


    def test_a_marked_frame_found_unusual_later_stays_in_the_set(self, client, session, clock, jar):
        collect(client)
        drawn_on(client, jar)
        frame = latest(session)
        rise_dataset.label(session, frame, jar.id, 0.3, clock.now)
        frame.unusual, frame.unusual_by = box_track.MOVED, "auto"
        session.commit()
        assert frame.id in {i.frame.id for i in rise_dataset.items(session)}
        box.set_unusual(session, frame, True)    # but the baker leaving it out does
        assert frame.id not in {i.frame.id for i in rise_dataset.items(session)}


class TestTheBakerSays:
    def test_leave_out_and_take_back(self, client, session, clock, jar):
        drawn_on(client, jar)
        frame = latest(session)
        answer = client.post(f"/box/frame/{frame.id}/unusual", data={"on": "1"}, follow_redirects=False)
        assert answer.status_code == 303
        session.expire_all()
        assert (frame.unusual, frame.unusual_by) == (box_track.BAKER, "baker")
        assert session.scalars(select(RiseReading).where(RiseReading.frame_id == frame.id)).all() == []
        client.post(f"/box/frame/{frame.id}/unusual", data={}, follow_redirects=False)
        session.expire_all()
        assert (frame.unusual, frame.unusual_by) == (None, "baker")
        assert len(session.scalars(select(RiseReading).where(RiseReading.frame_id == frame.id)).all()) == 1

    def test_a_recheck_does_not_overrule_the_baker(self, client, session, clock, jar):
        collect(client)
        drawn_on(client, jar)
        clock.tick(minutes=5)
        post(client, shifted([Drawn(0.3)], basket=True))
        frame = latest(session)
        client.post(f"/box/frame/{frame.id}/unusual", data={}, follow_redirects=False)
        box.recheck(session)
        session.expire_all()
        assert frame.unusual is None and frame.unusual_by == "baker"

    def test_the_box_is_like_this_now(self, client, session, clock, jar):
        roi = drawn_on(client, jar)
        clock.tick(minutes=5)
        post(client, shifted([Drawn(0.3)], dx=96, basket=True))
        assert latest(session).unusual == box_track.BUSY_REASON
        client.post("/box/as-drawn", follow_redirects=False)
        session.expire_all()
        kept = session.scalars(select(JarRoi)).one()
        assert kept.frame_id == latest(session).id and abs(kept.x - (roi[0] + 0.06)) <= 0.015
        assert latest(session).unusual is None
        clock.tick(minutes=5)
        post(client, shifted([Drawn(0.35)], dx=96, basket=True))
        assert latest(session).unusual is None


class TestCheckingAgain:
    def test_old_frames_are_judged_and_a_labelled_frame_keeps_its_boxes(self, client, session, clock, jar):
        collect(client)
        drawn_on(client, jar)
        clock.tick(minutes=5)
        post(client, shifted([Drawn(0.32)], dx=96))
        clock.tick(minutes=5)
        post(client, shifted([Drawn(0.34)], dx=96))
        labelled, plain = frames(session)[1], frames(session)[2]
        rise_dataset.label(session, labelled, jar.id, 0.33, clock.now)
        # As if those two had come in before tracking: the boxes as drawn, and nothing judged.
        drawn = session.scalars(select(JarRoi)).one()
        for f in (labelled, plain):
            f.rois_json = json.dumps({str(jar.id): [drawn.x, drawn.y, drawn.w, drawn.h]})
            f.track_json = None
        session.commit()
        box.recheck(session)
        session.expire_all()
        assert rise_dataset.frame_rois(labelled)[jar.id][0] == drawn.x          # its label's box
        assert abs(rise_dataset.frame_rois(plain)[jar.id][0] - (drawn.x + 0.06)) <= 0.015
        assert session.scalars(select(RiseLabel)).one().level == 0.33

    def test_the_page_starts_it(self, client, session, clock, jar):
        collect(client)
        drawn_on(client, jar)
        answer = client.post("/box/recheck", follow_redirects=False)
        assert answer.status_code == 303 and box.recheck_state["running"] is False
        assert box.recheck_state["total"] == 1


def test_the_export_says_why_a_labelled_frame_was_left_out(client, session, clock, jar):
    import csv
    import zipfile

    collect(client)
    drawn_on(client, jar)
    frame = latest(session)
    rise_dataset.label(session, frame, jar.id, 0.3, clock.now)
    box.set_unusual(session, frame, True)
    archive = zipfile.ZipFile(io.BytesIO(client.get("/box/dataset.zip").content))
    rows = list(csv.DictReader(io.StringIO(archive.read("labels.csv").decode())))
    assert [r["box_state"] for r in rows] == [box_track.BAKER]


def test_the_migration_adds_in_place(tmp_path):
    import os
    import sqlite3
    import subprocess
    import sys

    from app.config import PROJECT_ROOT

    env = {**os.environ, "ZAKVASKA_DATA_DIR": str(tmp_path)}

    def alembic(*args: str) -> None:
        done = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=PROJECT_ROOT, env=env,
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stderr

    alembic("upgrade", "d3f7b2a9e6c1")
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        conn.execute("INSERT INTO box_frame (taken_at, path, width, height, kept) VALUES ('2026-12-13 00:43:23', 'a.jpg', 640, 480, 1)")
        conn.execute("INSERT INTO box_frame (taken_at, path, width, height, kept) VALUES ('2026-12-13 00:48:23', 'b.jpg', 640, 480, 1)")
        conn.execute("INSERT INTO jar_roi (jar_id, x, y, w, h, updated_at) VALUES (1, 0.1, 0.2, 0.3, 0.4, '2026-12-13 00:43:49')")
    alembic("upgrade", "e5a9c3d7f1b2")
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        assert conn.execute("SELECT frame_id FROM jar_roi").fetchone() == (1,)
        assert conn.execute("SELECT unusual, unusual_by, track_json FROM box_frame").fetchall() == [(None,) * 3] * 2
    alembic("downgrade", "d3f7b2a9e6c1")
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        assert conn.execute("SELECT count(*) FROM box_frame").fetchone()[0] == 2


_ = T0


def banded(jars: list[Drawn], colours: list[str | None]) -> tuple[bytes, list]:
    """A drawn frame with each jar standing on a silicone band of a colour."""
    made = draw_frame(jars)
    image = made.image.convert("RGB")
    w, h = image.size
    draw = ImageDraw.Draw(image)
    for (x, y, bw, bh), colour in zip(made.rois, colours, strict=True):
        if colour:
            top = (y + bh + 0.03) * h
            draw.rectangle([x * w, top, (x + bw) * w, top + 0.05 * h], fill=colour)
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=85)
    return out.getvalue(), made.rois


class TestTheRightJarInEachBox:
    BLUE, RED, GREY = "#2f6f9f", "#c0392b", "#8c8984"

    def test_a_band_shows_its_colour(self):
        data, rois = banded([Drawn(0.3), Drawn(0.3)], [self.BLUE, self.RED])
        image = Image.open(io.BytesIO(data))
        colours = {1: self.BLUE, 2: self.RED}
        assert box_track.misplaced(box_track.bands(image, {1: rois[0], 2: rois[1]}, colours)) == {}
        assert box_track.misplaced(box_track.bands(image, {1: rois[1], 2: rois[0]}, colours)) == {1: 2, 2: 1}

    def test_grey_and_no_colour_say_nothing(self):
        assert box_track.colour_hue(self.GREY) is None and box_track.colour_hue(None) is None
        data, rois = banded([Drawn(0.3), Drawn(0.3)], [self.GREY, None])
        image = Image.open(io.BytesIO(data))
        assert box_track.misplaced(box_track.bands(image, {1: rois[1], 2: rois[0]}, {1: self.GREY, 2: None})) == {}

    def test_a_coloured_jar_in_the_grey_jars_place(self):
        data, rois = banded([Drawn(0.3), Drawn(0.3)], [self.RED, self.GREY])
        image = Image.open(io.BytesIO(data))
        assert box_track.misplaced(box_track.bands(image, {1: rois[1], 2: rois[0]}, {1: self.RED, 2: self.GREY})) == {2: 1}

    def test_a_band_the_box_is_drawn_over_is_still_seen(self):
        data, rois = banded([Drawn(0.3), Drawn(0.3)], [self.GREY, self.BLUE])
        image = Image.open(io.BytesIO(data))
        x, y, w, h = rois[1]
        over = {1: (x, y, w, h + 0.06), 3: rois[0]}
        assert box_track.bands(image, over, {1: self.BLUE, 3: self.GREY}) == {1: 1}

    def test_a_faint_blue_on_the_floor_is_not_a_band(self):
        """26 Dec 2026: the floor under the jars passed for Rye DIY's band."""
        data, rois = banded([Drawn(0.3), Drawn(0.3)], [self.GREY, None])
        image = Image.open(io.BytesIO(data)).convert("RGB")
        w, h = image.size
        x, y, bw, bh = rois[0]
        ImageDraw.Draw(image).rectangle([x * w, (y + bh + 0.09) * h, (x + bw) * w, h], fill=self.BLUE)
        standing = box_track.bands(image, {3: rois[0], 1: rois[1]}, {1: self.BLUE, 3: self.GREY})
        assert box_track.misplaced(standing) == {}

    def test_a_colour_as_strong_in_two_places_says_nothing(self):
        data, rois = banded([Drawn(0.3), Drawn(0.3), Drawn(0.3)], [self.BLUE, self.BLUE, None])
        image = Image.open(io.BytesIO(data))
        boxes = dict(zip((2, 3, 1), rois, strict=True))
        assert box_track.bands(image, boxes, {1: self.BLUE, 2: None, 3: self.GREY}) == {1: None}

    def test_swapped_jars_are_left_out_and_named(self, client, session, clock):
        from app.services import jars as jar_service
        from app.models.enums import JarOrigin

        rye = jar_service.create_jar(session, name="Rye DIY", origin=JarOrigin.HOMEMADE, cap_color=self.BLUE)
        old = jar_service.create_jar(session, name="Old Rye", origin=JarOrigin.PURCHASED, cap_color=self.RED)
        session.commit()
        data, rois = banded([Drawn(0.3), Drawn(0.3)], [self.BLUE, self.RED])
        post(client, data)
        for each, roi in zip((rye, old), rois, strict=True):
            mark(client, each, roi)
        clock.tick(minutes=5)
        data, _ = banded([Drawn(0.3), Drawn(0.3)], [self.RED, self.BLUE])
        answer = post(client, data)
        frame = latest(session)
        assert frame.unusual == box_track.MISPLACED and answer.json()["jars"] == []
        page = client.get("/box/setup").text
        assert "Old Rye is where Rye DIY&#39;s box is" in page or "Old Rye is where Rye DIY's box is" in page
        box.recheck(session)
        session.expire_all()
        assert latest(session).unusual == box_track.MISPLACED


class TestFollowingASwap:
    BLUE, RED, GREY = TestTheRightJarInEachBox.BLUE, TestTheRightJarInEachBox.RED, TestTheRightJarInEachBox.GREY

    def test_the_whole_swap_or_nothing(self):
        colours = {1: self.BLUE, 2: self.RED, 3: self.GREY}
        assert box_track.swap_of({1: 2, 2: 1}, colours) == {1: 2, 2: 1}
        assert box_track.swap_of({}, colours) is None
        assert box_track.swap_of({1: 2, 3: 2}, colours) is None  # one jar in two places
        # the red jar stands where the grey one was, so grey stands in red's place
        assert box_track.swap_of({3: 2}, colours) == {3: 2, 2: 3}
        # but not while another coloured jar was not seen: it may be that one there
        assert box_track.swap_of({3: 1}, colours, {1: 3, 2: None}) is None
        assert box_track.swap_of({3: 1}, colours, {1: 3, 2: 2}) == {3: 1, 1: 3}
        # blue in red's place, and blue's own place unaccounted for, with blue coloured: unsure
        assert box_track.swap_of({2: 1}, {1: self.BLUE, 2: self.RED}) is None

    def _two(self, session):
        from app.models.enums import JarOrigin
        from app.services import jars as jar_service

        rye = jar_service.create_jar(session, name="Rye DIY", origin=JarOrigin.HOMEMADE, cap_color=self.BLUE)
        old = jar_service.create_jar(session, name="Old Rye", origin=JarOrigin.PURCHASED, cap_color=self.RED)
        session.commit()
        return rye, old

    def test_two_photos_agreeing_move_the_boxes_with_the_jars(self, client, session, clock):
        rye, old = self._two(session)
        data, rois = banded([Drawn(0.3), Drawn(0.5)], [self.BLUE, self.RED])
        post(client, data)
        for each, roi in zip((rye, old), rois, strict=True):
            mark(client, each, roi)
        swapped, _ = banded([Drawn(0.5), Drawn(0.3)], [self.RED, self.BLUE])

        clock.tick(minutes=5)
        assert post(client, swapped).json()["jars"] == []  # one photo alone: left out
        assert latest(session).unusual == box_track.MISPLACED

        clock.tick(minutes=5)
        answer = post(client, swapped).json()
        frame = latest(session)
        assert frame.unusual is None
        assert json.loads(frame.track_json)["followed"] == {str(rye.id): old.id, str(old.id): rye.id}
        session.expire_all()
        boxes = {r.jar_id: (r.x, r.y) for r in session.scalars(select(JarRoi))}
        assert boxes[rye.id] == pytest.approx(rois[1][:2], abs=0.02)
        assert boxes[old.id] == pytest.approx(rois[0][:2], abs=0.02)
        levels = {r["jar_id"]: r["level"] for r in answer["jars"]}
        assert levels[rye.id] == pytest.approx(0.3, abs=0.08)
        assert levels[old.id] == pytest.approx(0.5, abs=0.08)
        page = client.get("/box/setup").text
        assert "The jars changed places" in page and "Rye DIY is where Old Rye was" in page

        clock.tick(minutes=5)
        post(client, swapped)
        assert latest(session).unusual is None  # and now it is the normal

    def test_a_swap_seen_once_between_normal_photos_moves_nothing(self, client, session, clock):
        rye, old = self._two(session)
        data, rois = banded([Drawn(0.3), Drawn(0.5)], [self.BLUE, self.RED])
        post(client, data)
        for each, roi in zip((rye, old), rois, strict=True):
            mark(client, each, roi)
        swapped, _ = banded([Drawn(0.5), Drawn(0.3)], [self.RED, self.BLUE])
        clock.tick(minutes=5)
        post(client, swapped)
        clock.tick(minutes=5)
        post(client, data)
        clock.tick(minutes=5)
        post(client, swapped)
        assert latest(session).unusual == box_track.MISPLACED
        session.expire_all()
        boxes = {r.jar_id: (r.x, r.y) for r in session.scalars(select(JarRoi))}
        assert boxes[rye.id] == pytest.approx(rois[0][:2], abs=0.02)


# --- after a feed the view is a new one ---------------------------------------------


class TestTheViewSettlesAfterAFeed:
    """31 Dec 2026: two jars fed, put back a little off, a fob hung somewhere
    else. Every photograph after was "moved" (29.6 against 26), no jar was
    read, and the boxes had to be drawn again by hand. Scott: "Make it
    automatic"."""

    AFTER = [Drawn(0.3), Drawn(0.5), Drawn(0.4)]

    def fed(self, client, session, clock, jar):
        from app.services import jars as jar_service

        drawn_on(client, jar)
        clock.tick(minutes=1)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()

    def photographs(self, client, session, clock, views):
        out = []
        for view in views:
            clock.tick(minutes=5)
            post(client, view)
            out.append(latest(session))
        return out

    def test_three_photographs_of_the_same_view_make_it_the_normal_one(self, client, session, clock, jar):
        self.fed(client, session, clock, jar)
        first, second, third = self.photographs(client, session, clock, [shifted(self.AFTER)] * 3)
        assert first.unusual and second.unusual
        assert third.unusual is None and json.loads(third.track_json)["settled"] is True
        assert session.scalars(select(RiseReading).where(RiseReading.frame_id == third.id)).all()
        assert session.scalars(select(JarRoi)).one().frame_id == third.id

    def test_and_the_ones_after_it_are_read_against_it(self, client, session, clock, jar):
        self.fed(client, session, clock, jar)
        *_, fourth = self.photographs(client, session, clock, [shifted(self.AFTER)] * 4)
        track = json.loads(fourth.track_json)
        assert fourth.unusual is None and "settled" not in track and track["score"] < 5

    def test_two_are_a_jar_out_while_the_next_is_fed(self, client, session, clock, jar):
        self.fed(client, session, clock, jar)
        frames_ = self.photographs(client, session, clock, [shifted(self.AFTER)] * 2)
        assert all(f.unusual for f in frames_)

    def test_a_view_still_changing_is_waited_for(self, client, session, clock, jar):
        self.fed(client, session, clock, jar)
        other = shifted([Drawn(0.3), Drawn(0.5), Drawn(0.4)], basket=True)
        frames_ = self.photographs(client, session, clock, [shifted(self.AFTER), other, shifted(self.AFTER)])
        assert all(f.unusual for f in frames_)

    def test_with_no_feed_a_moved_view_stays_a_question(self, client, session, clock, jar):
        drawn_on(client, jar)
        frames_ = self.photographs(client, session, clock, [shifted(self.AFTER)] * 4)
        assert all(f.unusual for f in frames_)

    def test_nor_a_view_that_moved_long_after_the_feed(self, client, session, clock, jar):
        self.fed(client, session, clock, jar)
        clock.tick(minutes=40)
        post(client, shifted([Drawn(0.3)]))
        assert latest(session).unusual is None   # normal, well after the feed
        frames_ = self.photographs(client, session, clock, [shifted(self.AFTER)] * 4)
        assert all(f.unusual for f in frames_)

    def test_what_the_baker_left_out_is_not_taken_back(self, client, session, clock, jar):
        self.fed(client, session, clock, jar)
        first, second = self.photographs(client, session, clock, [shifted(self.AFTER)] * 2)
        box.set_unusual(session, second, True)
        (third,) = self.photographs(client, session, clock, [shifted(self.AFTER)])
        assert third.unusual

    def test_not_while_a_feed_is_under_way_at_the_station(self, client, session, clock, jar, monkeypatch):
        from app.services import station

        self.fed(client, session, clock, jar)
        monkeypatch.setattr(station, "current", lambda: object())
        frames_ = self.photographs(client, session, clock, [shifted(self.AFTER)] * 3)
        assert all(f.unusual for f in frames_)

    def test_the_light_off_is_not_a_view(self, client, session, clock, jar):
        self.fed(client, session, clock, jar)
        frames_ = self.photographs(client, session, clock, [shifted(self.AFTER, lit=False)] * 3)
        assert all(f.unusual == box_track.DARK for f in frames_)
