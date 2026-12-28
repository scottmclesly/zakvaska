"""The proofing box through the front door: readings and frames posted as
the box node would post them, the page where jars are marked, the ice bath,
and the chart on a jar's page. Frames are drawn (tests/synth_jars.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import BoxFrame, BoxReading, Jar, JarRoi, Probe, RiseReading
from app.models.enums import JarOrigin
from app.routes import deps
from app.services import box, box_chart, box_live, box_view
from app.services import jars as jar_service
from tests.synth_jars import Jar as Drawn
from tests.synth_jars import jpeg

ROM_A, ROM_B = "28ff641e0f3c4a11", "28ff641e0f3c4a22"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def tick(self, **delta) -> datetime:
        self.now += timedelta(**delta)
        return self.now


@pytest.fixture
def clock(monkeypatch) -> Clock:
    """The server's idea of now, in the test's hands."""
    clock = Clock()
    monkeypatch.setattr(deps, "utcnow", clock)
    return clock


@pytest.fixture(autouse=True)
def _fresh_box():
    import shutil

    box_live.live.reset()
    shutil.rmtree(get_settings().box_dir, ignore_errors=True)
    yield
    box_live.live.reset()
    shutil.rmtree(get_settings().box_dir, ignore_errors=True)


@pytest.fixture
def jar(session) -> Jar:
    jar = jar_service.create_jar(session, name="Old Rye", origin=JarOrigin.PURCHASED)
    session.commit()
    return jar


def reading(**fields) -> dict:
    return {"device": "box-node", "ts": 1000, "air_c": 24.3, "rh": 61.2,
            "probes": {ROM_A: 24.06, ROM_B: 23.9}, **fields}


def post_frame(client, jars: list[Drawn], **kwargs):
    data, made = jpeg(jars, **kwargs)
    answer = client.post("/api/sensors/box/image", content=data,
                         headers={"Content-Type": "image/jpeg", "X-Device": "box-node"})
    return answer, made


def mark(client, jar: Jar, roi) -> None:
    x, y, w, h = roi
    answer = client.post("/box/roi", data={"jar_id": jar.id, "x": x, "y": y, "w": w, "h": h},
                         follow_redirects=False)
    assert answer.headers["location"] == "/box/setup", answer.headers["location"]


class TestReadings:
    def test_the_first_is_kept_and_the_probes_are_met(self, client, session, clock):
        answer = client.post("/api/sensors/box", json=reading())
        assert answer.status_code == 200 and answer.json() == {"ok": True, "kept": True}
        row = session.scalars(select(BoxReading)).one()
        assert (row.air_c, row.rh_pct, row.device) == (24.3, 61.2, "box-node")
        assert sorted(p.celsius for p in row.probes) == [23.9, 24.06]
        probes = session.scalars(select(Probe).order_by(Probe.id)).all()
        assert [p.rom for p in probes] == [ROM_A, ROM_B] and probes[0].label == "Probe 1"
        assert probes[0].offset_c == 0.0 and probes[0].calibrated_at is None

    def test_half_a_minute_later_is_held_live_but_not_written_down(self, client, session, clock):
        client.post("/api/sensors/box", json=reading())
        clock.tick(seconds=30)
        answer = client.post("/api/sensors/box", json=reading(air_c=24.9))
        assert answer.json()["kept"] is False
        assert len(session.scalars(select(BoxReading)).all()) == 1
        assert box_live.live.air(clock.now).value == 24.9

    def test_one_in_five_minutes_is_kept(self, client, session, clock):
        for _ in range(21):                       # ten minutes at 30 s
            client.post("/api/sensors/box", json=reading())
            clock.tick(seconds=30)
        assert len(session.scalars(select(BoxReading)).all()) == 3

    def test_a_node_gone_quiet_is_not_the_present(self, client, clock):
        client.post("/api/sensors/box", json=reading())
        clock.tick(minutes=3)
        assert box_live.live.air(clock.now) is None

    def test_a_reading_without_the_air_sensor_is_still_a_reading(self, client, session, clock):
        body = reading()
        del body["air_c"], body["rh"]
        assert client.post("/api/sensors/box", json=body).json()["kept"] is True
        assert session.scalars(select(BoxReading)).one().air_c is None

    def test_upper_case_addresses_are_the_same_probe(self, client, session, clock):
        client.post("/api/sensors/box", json=reading(probes={ROM_A.upper(): 24.0}))
        assert [p.rom for p in session.scalars(select(Probe))] == [ROM_A]

    @pytest.mark.parametrize("body", [
        {}, [1], {"air_c": "warm"}, {"air_c": 400}, {"air_c": True}, {"rh": 140},
        {"probes": {"xyz": 20}}, {"probes": {ROM_A: "hot"}}, {"probes": {ROM_A: 900}},
        {"probes": [20.0]}, {"probes": {f"28ff641e0f3c4a{i:02x}": 20 for i in range(17)}},
    ])
    def test_anything_else_is_refused(self, client, session, clock, body):
        assert client.post("/api/sensors/box", json=body).status_code == 422
        assert session.scalars(select(BoxReading)).all() == []


class TestTheWayIn:
    def test_the_home_page_says_nothing_of_a_box_that_has_never_reported(self, client, clock):
        assert 'href="/box"' not in client.get("/").text

    def test_once_it_has_it_stands_on_the_shelf_and_leads_to_its_page(self, client, clock, jar):
        client.post("/api/sensors/box", json=reading(air_c=25.0))
        page = client.get("/").text
        assert 'id="box-link" href="/box"' in page and ">77°F</text>" in page
        assert "no photo yet" in page and "quiet" not in page.split('id="box-link"')[1].split("</a>")[0]

    def test_it_is_there_with_no_jars_too(self, client, clock):
        client.post("/api/sensors/box", json=reading())
        assert 'id="box-link"' in client.get("/").text

    def test_its_window_holds_the_newest_photograph(self, client, session, clock, jar):
        post_frame(client, [Drawn(0.3)])
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.3)])
        newest = box.latest_frame(session)
        stand = client.get("/").text.split('class="box-stand')[1].split('class="shelf-plank"')[0]
        assert f'href="/box/frame/{newest.id}.jpg"' in stand and stand.count("<image") == 1

    def test_its_window_shows_the_jars_and_not_the_walls(self, client, session, clock, jar):
        """Every jar's box and five in a hundred round them (Scott, 2026-12-25)."""
        frame = BoxFrame(taken_at=clock.now, path="x.jpg", width=640, height=480)
        session.add(frame)
        session.query(JarRoi).delete()
        assert box._view(session, frame) == (0, 0, 640, 480)  # no boxes: all of it
        for jar_id, x in ((1, 0.2), (2, 0.6)):
            session.add(JarRoi(jar_id=jar_id, x=x, y=0.3, w=0.2, h=0.5))
        session.flush()
        assert box._view(session, frame) == (108.8, 105.6, 422.4, 316.8)
        # The camera has moved, and only one jar was found again.
        frame.track_json = '{"camera": [-0.1, 0.0]}'
        frame.rois_json = '{"1": [0.1, 0.3, 0.2, 0.5]}'
        assert box._view(session, frame) == (44.8, 105.6, 422.4, 316.8)

    def test_the_windows_view_stays_inside_the_photograph(self, session, clock, jar):
        frame = BoxFrame(taken_at=clock.now, path="x.jpg", width=640, height=480)
        session.add(frame)
        session.query(JarRoi).delete()
        session.add(JarRoi(jar_id=1, x=0.0, y=0.6, w=0.2, h=0.4))  # one tall jar in a corner
        session.flush()
        x, y, w, h = box._view(session, frame)
        assert x == 0 and y + h <= 480 and round(w / h, 2) == 1.33

    def test_a_temperature_nobody_measures_is_dashes(self, client, clock, jar):
        post_frame(client, [Drawn(0.3)])
        stand = client.get("/").text.split('class="box-stand')[1]
        assert "\u2013 \u2013 °F" in stand and "no temperature reading" in stand
        client.post("/api/sensors/box", json=reading(air_c=25.0))
        assert "77°F" in client.get("/").text
        clock.tick(minutes=3)  # the node goes quiet: 77 is no longer the present
        assert "77°F" not in client.get("/").text

    def test_a_photograph_left_out_says_the_jars_were_not_read(self, client, session, clock, jar):
        post_frame(client, [Drawn(0.3)])
        assert "jars not read" not in client.get("/").text
        box.set_unusual(session, box.latest_frame(session), True)
        assert "jars not read" in client.get("/").text

    def test_an_old_photograph_says_so(self, client, clock, jar):
        post_frame(client, [Drawn(0.3)])
        assert 'class="box-stand"' in client.get("/").text
        clock.tick(hours=2)
        page = client.get("/").text
        assert 'class="box-stand is-quiet"' in page and "last photo 2h ago" in page

    def test_marking_and_calibrating_are_a_tab_of_settings(self, client, clock, jar):
        assert "/box/setup" not in client.get("/settings").text  # no box, no tabs
        client.post("/api/sensors/box", json=reading())
        assert 'href="/box/setup"' in client.get("/settings").text
        for path, words in (("/box/setup", "Jars in view"), ("/box/heater", "Heater"),
                            ("/box/calibrate", "Probes"), ("/box/label", "Mark the rise")):
            page = client.get(path).text
            assert "<h1>Settings</h1>" in page and "is-here" in page.split("nav-settings")[1][:12]
            assert "Proofing box" in page.split('class="tab is-current"')[1].split("</a>")[0]
            here = page.split('class="subtabs"')[1].split("</nav>")[0].split('aria-current="page"')[1]
            assert here.startswith(f">{words}<")
        own = client.get("/box").text
        assert "/box/label" not in own and "/box/calibrate" not in own
        main = own.split("<main")[1].split("</main>")[0]
        assert "<form" not in main and "<input" not in main
        assert "Set up the box" not in main and own.count('href="/settings"') >= 1  # the header's button is the one


class TestTheBoxsPage:
    def page(self, client):
        return client.get("/box").text.split("<main")[1].split("</main>")[0]

    def test_with_nothing_yet_it_says_so_once(self, client, jar):
        page = self.page(client)
        assert "No photo from the box yet" in page and page.count("bx-concern") == 1
        assert "bx-day" not in page and "bx-jars" not in page

    def test_the_air_stands_on_its_dial(self, client, session, clock, jar):
        client.post("/api/sensors/box", json=reading(air_c=25.0))
        page = self.page(client)
        assert ">77°F</strong>" in page and ">61%</strong>" in page
        assert page.count('class="bx-g ') == 2 and page.count("<i class=") == 10

    @pytest.mark.parametrize(("celsius", "how", "word"), [
        (20.0, "bad", "too cold"), (23.0, "warn", "cool"), (26.0, "ok", "right"),
        (29.0, "warn", "warm"), (33.0, "bad", "too hot"),
    ])
    def test_the_temperature_is_green_amber_or_red_by_its_target(self, client, clock, celsius, how, word):
        client.post("/api/sensors/box", json=reading(air_c=celsius))
        gauge = box_view.temperature(clock.now, 26.0)
        assert (gauge.how, gauge.word) == (how, word)
        # The marker stands in the zone it is coloured for.
        zone = next(z for z in gauge.zones if z.bottom <= gauge.at <= z.bottom + z.height)
        assert zone.how == how and sum(z.height for z in gauge.zones) == pytest.approx(100, abs=0.1)

    @pytest.mark.parametrize(("rh", "how"), [(30.0, "bad"), (50.0, "warn"), (70.0, "ok"), (90.0, "warn"), (98.0, "bad")])
    def test_the_humidity_too(self, client, clock, rh, how):
        client.post("/api/sensors/box", json=reading(rh=rh))
        assert box_view.humidity(clock.now).how == how

    def test_nothing_measured_is_no_colour(self, client, clock):
        gauge = box_view.temperature(clock.now, None)
        assert gauge.how == "" and gauge.at is None and gauge.target_at is None and len(gauge.zones) == 5

    def test_a_jar_in_the_box_shows_its_rise_and_the_day(self, client, session, clock, jar):
        TestTheRiseCurve().a_day(client, session, clock, jar, [0.3, 0.36, 0.45, 0.6])
        now = box.rise_now(session, jar, clock.now)
        page = self.page(client)
        assert f'>{round(now.rise_pct)}%</strong>' in page and f'href="/jars/{jar.id}"' in page
        assert "Last 24 hours" in page and "bx-concern" not in page
        assert page.count("bx-day is-strip") == 1 and page.count("bx-day is-card") == 1

    def test_the_level_zone_is_the_middle_of_the_picture(self, client, session, clock, jar):
        """Cards go over it and the chart under it, whatever the window."""
        _, made = post_frame(client, [Drawn(0.4)])
        mark(client, jar, made.rois[0])
        frame = box.latest_frame(session)
        x, y, w, h = box.wide_view(session, frame)
        roi = session.scalars(select(JarRoi)).one()
        assert y + h / 2 == pytest.approx((roi.y + roi.h / 2) * frame.height, abs=1)
        assert h > w and x < roi.x * frame.width and x + w > (roi.x + roi.w) * frame.width

    def test_a_jar_the_box_does_not_know_is_not_on_it(self, client, session, clock, jar):
        post_frame(client, [Drawn(0.4)])
        page = self.page(client)
        assert "bx-jars" not in page and "does not know its jars yet" in page

    def test_a_photo_left_out_is_one_line_and_a_way_to_settle_it(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.4)])
        mark(client, jar, made.rois[0])
        box.latest_frame(session).unusual = "moved"
        session.commit()
        page = self.page(client)
        assert "The view has moved" in page and 'href="/box/setup"' in page.split("bx-concern")[1]

    def test_no_photo_for_an_hour_and_a_half_is_said(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.4)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=90)
        assert "No photo from the box for 90 minutes" in self.page(client)


class TestTheLevelOnTheShelf:
    def risen(self, client, session, clock, jar, levels):
        TestTheRiseCurve().a_day(client, session, clock, jar, levels)

    def test_a_jar_the_box_reads_wears_its_rise(self, client, session, clock, jar):
        self.risen(client, session, clock, jar, [0.3, 0.36, 0.45, 0.6])
        now = box.rise_now(session, jar, clock.now)
        assert 85 <= now.rise_pct <= 115 and not now.fallen
        shelf = client.get("/").text.split('class="shelf-jars"')[1].split("</section>")[0]
        glance = shelf.split('class="jar-glance"')[1].split("</dl>")[0]
        assert f"<dd>{round(now.rise_pct)}%</dd>" in glance and "Highest" in glance
        assert 'class="jg-line"' in glance and glance.count("<svg") >= 5  # the curve, and an icon a line
        assert "%" not in shelf.split('class="shelf-jar"')[1].split("</a>")[0]  # nothing on the jar itself
        fill = float(shelf.split('data-fill="')[1].split('"')[0])
        assert fill == pytest.approx(70 - now.rise_pct / 150 * 38)

    def test_a_fall_leaves_its_line_at_the_peak(self, client, session, clock, jar):
        self.risen(client, session, clock, jar, [0.3, 0.45, 0.6, 0.6, 0.6, 0.45, 0.45])
        now = box.rise_now(session, jar, clock.now)
        assert now.fallen and now.peak_pct > now.rise_pct
        page = client.get("/").text
        assert f"{round(now.peak_pct)}% <span" in page and 'class="jar-tide"' in page

    def test_an_old_reading_is_not_now(self, client, session, clock, jar):
        self.risen(client, session, clock, jar, [0.3, 0.45])
        clock.tick(minutes=31)
        assert box.rise_now(session, jar, clock.now) is None
        page = client.get("/").text
        assert "not read</dd>" in page and "Highest" not in page

    def test_a_feed_with_no_photograph_since_has_no_rise(self, client, session, clock, jar):
        self.risen(client, session, clock, jar, [0.3, 0.45])
        clock.tick(minutes=1)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        assert box.rise_now(session, jar, clock.now) is None

    def test_a_feed_days_ago_is_still_what_it_rose_from(self, client, session, clock, jar):
        self.risen(client, session, clock, jar, [0.3, 0.45])
        for days in range(4):
            clock.tick(days=1)
            session.add(RiseReading(jar_id=jar.id, taken_at=clock.now, level=0.6, confidence=1.0))
        session.commit()
        assert 85 <= box.rise_now(session, jar, clock.now).rise_pct <= 115

    def test_an_unsure_reading_says_so(self, client, session, clock, jar):
        self.risen(client, session, clock, jar, [0.3, 0.45])
        clock.tick(minutes=5)
        session.add(RiseReading(jar_id=jar.id, taken_at=clock.now, level=0.6, confidence=0.1))
        session.commit()
        page = client.get("/").text
        assert "<dd>about " in page

    def test_a_jar_the_box_has_never_read_is_drawn_as_before(self, client, clock, jar):
        page = client.get("/").text
        assert 'class="jar-glance"' in page and "Rise now" not in page and "Last fed" in page


class TestFrames:
    def test_a_frame_is_kept_as_a_file(self, client, session, clock):
        answer, _ = post_frame(client, [Drawn(0.4)])
        assert answer.status_code == 201 and answer.json()["jars"] == []
        frame = session.scalars(select(BoxFrame)).one()
        assert (frame.width, frame.height, frame.device) == (1600, 1200, "box-node")
        assert frame.path == "20261201/120000.jpg" and box.frame_file(frame).is_file()
        served = client.get(f"/box/frame/{frame.id}.jpg")
        assert served.status_code == 200 and served.headers["content-type"] == "image/jpeg"

    def test_a_marked_jar_is_read_from_every_frame(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=5)
        answer, _ = post_frame(client, [Drawn(0.45)])
        read = answer.json()["jars"]
        assert len(read) == 1 and read[0]["jar_id"] == jar.id
        assert abs(read[0]["level"] - 0.45) <= 0.02 and read[0]["confidence"] > 0.5

    def test_marking_a_jar_reads_the_frame_already_there(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        assert session.scalars(select(RiseReading)).all() == []
        mark(client, jar, made.rois[0])
        (now_read,) = session.scalars(select(RiseReading)).all()
        assert abs(now_read.level - 0.3) <= 0.02

    def test_three_jars_three_boxes(self, client, session, clock, jar):
        others = [jar_service.create_jar(session, name=n, origin=JarOrigin.HOMEMADE) for n in ("Rye DIY", "Wheat DIY")]
        session.commit()
        _, made = post_frame(client, [Drawn(0.25), Drawn(0.5), Drawn(0.7)])
        for each, roi in zip([jar, *others], made.rois, strict=True):
            mark(client, each, roi)
        clock.tick(minutes=5)
        answer, _ = post_frame(client, [Drawn(0.3), Drawn(0.6), Drawn(0.65, smear=0.6)])
        by_jar = {r["jar_id"]: r["level"] for r in answer.json()["jars"]}
        assert abs(by_jar[jar.id] - 0.3) <= 0.02
        assert abs(by_jar[others[0].id] - 0.6) <= 0.02
        assert abs(by_jar[others[1].id] - 0.65) <= 0.03

    def test_a_frame_with_the_light_off_keeps_the_picture_and_reads_nothing(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=5)
        answer, _ = post_frame(client, [Drawn(0.5)], lit=False)
        assert answer.status_code == 201 and answer.json()["jars"] == []
        assert len(session.scalars(select(BoxFrame)).all()) == 2

    def test_an_archived_jar_is_not_read(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        jar_service.set_archived(session, jar, True)
        session.commit()
        clock.tick(minutes=5)
        answer, _ = post_frame(client, [Drawn(0.5)])
        assert answer.json()["jars"] == []

    @pytest.mark.parametrize("body, kind", [
        (b"", "image/jpeg"), (b"not a picture at all", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n" + b"0" * 64, "image/png"),
    ])
    def test_what_is_not_a_jpeg_is_refused(self, client, session, clock, body, kind):
        answer = client.post("/api/sensors/box/image", content=body, headers={"Content-Type": kind})
        assert answer.status_code == 422
        assert session.scalars(select(BoxFrame)).all() == []

    def test_a_png_is_refused_even_though_it_is_an_image(self, client, clock):
        import io

        from PIL import Image

        buffer = io.BytesIO()
        Image.new("L", (64, 64), 200).save(buffer, "PNG")
        answer = client.post("/api/sensors/box/image", content=buffer.getvalue())
        assert answer.status_code == 422 and "JPEG" in answer.json()["detail"]

    def test_too_large_is_refused_before_it_is_read(self, client, clock):
        answer = client.post("/api/sensors/box/image", content=b"x" * (box.MAX_IMAGE_BYTES + 1))
        assert answer.status_code == 413

    def test_a_frame_can_only_come_from_the_boxs_own_folder(self, client, session, clock):
        post_frame(client, [Drawn(0.4)])
        frame = session.scalars(select(BoxFrame)).one()
        frame.path = "../zakvaska.db"
        session.commit()
        assert client.get(f"/box/frame/{frame.id}.jpg").status_code == 404
        assert client.get("/box/frame/99999.jpg").status_code == 404


class TestFramesAreThinned:
    def test_all_for_three_days_then_one_an_hour_then_none(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        for _ in range(11):                           # an hour of frames, five minutes apart
            clock.tick(minutes=5)
            post_frame(client, [Drawn(0.3)])
        assert len(session.scalars(select(BoxFrame)).all()) == 12
        files = lambda: sorted(p.name for p in get_settings().box_dir.rglob("*.jpg"))  # noqa: E731
        assert len(files()) == 12

        clock.tick(days=4)
        post_frame(client, [Drawn(0.5)])              # arriving prunes
        frames = session.scalars(select(BoxFrame).order_by(BoxFrame.taken_at)).all()
        assert len(frames) == 2 and len(files()) == 2          # one from that hour, and today's
        # what the lost frames said is kept
        readings = session.scalars(select(RiseReading)).all()
        assert len(readings) == 13
        assert sum(r.frame_id is None for r in readings) == 11

        clock.tick(days=40)
        post_frame(client, [Drawn(0.5)])
        assert len(session.scalars(select(BoxFrame)).all()) == 1
        assert len(session.scalars(select(RiseReading)).all()) == 14


class TestMarkingTheJars:
    def test_the_page_before_anything_has_arrived(self, client, jar):
        page = client.get("/box/setup").text
        assert "No photograph has arrived yet" in page

    def test_the_page_shows_the_frame_and_offers_each_jar(self, client, session, clock, jar):
        post_frame(client, [Drawn(0.4)])
        page = client.get("/box/setup").text
        frame = session.scalars(select(BoxFrame)).one()
        assert f'src="/box/frame/{frame.id}.jpg"' in page
        assert 'name="pick"' in page and "Old Rye" in page and "no box yet" in page
        assert "/static/js/box.js" in page

    def test_a_drawn_box_and_the_level_read_in_it_are_drawn_back(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.4)])
        mark(client, jar, made.rois[0])
        page = client.get("/box/setup").text
        assert f'class="box-roi" data-jar="{jar.id}"' in page
        assert "box-roi-level" in page
        assert any(f"{n}% up" in page for n in (39, 40, 41, 42))      # 0.4, give or take a row or two
        roi = session.scalars(select(JarRoi)).one()
        assert abs(roi.x - made.rois[0][0]) < 1e-6

    def test_moving_a_box_replaces_it(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.4)])
        mark(client, jar, made.rois[0])
        mark(client, jar, (0.1, 0.1, 0.2, 0.5))
        (roi,) = session.scalars(select(JarRoi)).all()
        assert (roi.x, roi.w) == (0.1, 0.2)

    def test_removing_it(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.4)])
        mark(client, jar, made.rois[0])
        client.post("/box/roi/clear", data={"jar_id": jar.id})
        assert session.scalars(select(JarRoi)).all() == []

    @pytest.mark.parametrize("roi", [(0.5, 0.5, 0.7, 0.3), (0.1, 0.1, 0.001, 0.5), (-0.1, 0.1, 0.2, 0.5), (0.1, 0.1, 0.2, 0.01)])
    def test_a_box_that_is_not_in_the_picture_is_refused(self, client, session, clock, jar, roi):
        post_frame(client, [Drawn(0.4)])
        x, y, w, h = roi
        answer = client.post("/box/roi", data={"jar_id": jar.id, "x": x, "y": y, "w": w, "h": h},
                             follow_redirects=False)
        assert "error=" in answer.headers["location"]
        assert session.scalars(select(JarRoi)).all() == []

    def test_the_script_is_served(self, client):
        assert "pointerdown" in client.get("/static/js/box.js").text


class TestProbes:
    def test_they_can_be_named_and_put_on_a_jar(self, client, session, clock, jar):
        client.post("/api/sensors/box", json=reading())
        probe = session.scalars(select(Probe)).first()
        client.post(f"/box/probes/{probe.id}", data={"label": "Old Rye's", "jar_id": str(jar.id)})
        session.expire_all()
        probe = session.get(Probe, probe.id)
        assert (probe.label, probe.jar_id) == ("Old Rye's", jar.id)
        page = client.get("/box/calibrate").text
        assert "Old Rye&#39;s" in page or "Old Rye's" in page
        client.post(f"/box/probes/{probe.id}", data={"label": "Old Rye's", "jar_id": ""})
        session.expire_all()
        assert session.get(Probe, probe.id).jar_id is None

    def test_the_page_shows_what_they_read_now_in_the_readers_unit(self, client, clock):
        client.post("/api/sensors/box", json=reading(air_c=25.0))
        page = client.get("/box/calibrate").text
        assert "75°F" in page and "uncalibrated" in page   # 24.06 °C, in the default display unit


class TestTheIceBath:
    def soak(self, client, clock, value: float, minutes: float = 3, wobble: float = 0.0) -> None:
        for i in range(int(minutes * 2)):
            client.post("/api/sensors/box", json=reading(probes={ROM_A: value + (wobble if i % 2 else -wobble)}))
            clock.tick(seconds=30)
        clock.tick(seconds=-30)

    def test_a_probe_steady_in_ice_can_be_set(self, client, session, clock):
        self.soak(client, clock, 0.4)
        page = client.get("/box/calibrate").text
        assert "steady at freezing" in page and "would set -0.40" in page
        probe = session.scalars(select(Probe)).one()
        answer = client.post(f"/box/calibrate/{probe.id}", follow_redirects=False)
        assert answer.headers["location"] == "/box/calibrate"
        session.expire_all()
        probe = session.get(Probe, probe.id)
        assert probe.offset_c == pytest.approx(-0.4) and probe.calibrated_at == clock.now
        assert probe.corrected(24.4) == pytest.approx(24.0)

    def test_the_offset_is_what_the_probe_said_not_what_the_page_sent(self, client, session, clock):
        self.soak(client, clock, -0.3)
        probe = session.scalars(select(Probe)).one()
        client.post(f"/box/calibrate/{probe.id}", data={"offset": "5"})
        session.expire_all()
        assert session.get(Probe, probe.id).offset_c == pytest.approx(0.3)

    def test_a_probe_in_the_air_is_refused(self, client, session, clock):
        self.soak(client, clock, 23.8)
        probe = session.scalars(select(Probe)).one()
        answer = client.post(f"/box/calibrate/{probe.id}", follow_redirects=False)
        assert "not%20in%20ice" in answer.headers["location"] or "not in ice" in answer.headers["location"]
        session.expire_all()
        assert session.get(Probe, probe.id).calibrated_at is None
        assert "not in ice" in client.get("/box/calibrate").text

    def test_one_still_settling_is_refused(self, client, session, clock):
        self.soak(client, clock, 0.5, wobble=0.4)
        probe = session.scalars(select(Probe)).one()
        client.post(f"/box/calibrate/{probe.id}")
        session.expire_all()
        assert session.get(Probe, probe.id).calibrated_at is None
        assert "settling" in client.get("/box/calibrate").text

    def test_one_just_dropped_in_has_too_few_readings(self, client, session, clock):
        self.soak(client, clock, 0.2, minutes=1)
        probe = session.scalars(select(Probe)).one()
        assert not box.ice_bath(probe, clock.now).ready

    def test_a_probe_gone_quiet_is_refused(self, client, session, clock):
        self.soak(client, clock, 0.2)
        clock.tick(minutes=10)
        probe = session.scalars(select(Probe)).one()
        answer = client.post(f"/box/calibrate/{probe.id}", follow_redirects=False)
        assert "error=" in answer.headers["location"]

    def test_forgetting_puts_it_back_to_nothing(self, client, session, clock):
        self.soak(client, clock, 0.4)
        probe = session.scalars(select(Probe)).one()
        client.post(f"/box/calibrate/{probe.id}")
        client.post(f"/box/calibrate/{probe.id}", data={"clear": "on"})
        session.expire_all()
        probe = session.get(Probe, probe.id)
        assert probe.offset_c == 0.0 and probe.calibrated_at is None

    def test_the_table_refreshes_itself(self, client, clock):
        self.soak(client, clock, 0.4)
        rows = client.get("/box/calibrate/readings").text
        assert 'hx-get="/box/calibrate/readings"' in rows and "every 5s" in rows and "0.40 °C" in rows

    def test_calibrating_later_corrects_what_was_already_written_down(self, client, session, clock, jar):
        client.post("/api/sensors/box", json=reading(probes={ROM_A: 24.4}))
        probe = session.scalars(select(Probe)).one()
        probe.jar_id = jar.id
        session.commit()
        assert box.temperature_series(session, jar, T0 - timedelta(hours=1))[0].celsius == pytest.approx(24.4)
        probe.offset_c = -0.4
        session.commit()
        assert box.temperature_series(session, jar, T0 - timedelta(hours=1))[0].celsius == pytest.approx(24.0)


class TestARiseReadAsAWhole:
    """box._one_rise: what the first week of real photographs did to it."""

    def rise(self, *levels, confidence=0.9, every=20):
        """A photograph every `every` minutes: a real one is every five, and
        a starter takes hours over what these do in a few readings."""
        return box._one_rise([
            RiseReading(jar_id=1, level=v, confidence=confidence, taken_at=T0 + timedelta(minutes=every * i))
            for i, v in enumerate(levels)
        ])

    def test_a_smear_over_the_starter_is_not_what_it_rose_from(self):
        """Old Rye, 23 Dec 2026: the smear read 0.51, the starter was at 0.37."""
        rise = self.rise(*[0.51] * 12, *[0.47] * 6, *[0.42] * 6, *[0.37] * 6, *[0.38] * 6)
        assert min(p.rise_pct for p in rise.points) == 0 and rise.low_since is None
        assert rise.points[0].at >= T0 + timedelta(minutes=20 * 11)   # not known under the smear
        assert rise.points[0].rise_pct == pytest.approx(27, abs=12)

    def test_a_starter_that_falls_back_ends_at_nothing_and_not_under_it(self):
        rise = self.rise(*[0.24] * 6, *[0.35] * 6, *[0.42] * 6, *[0.30] * 6, *[0.23] * 6)
        assert max(p.rise_pct for p in rise.points) == pytest.approx(83, abs=3)
        assert min(p.rise_pct for p in rise.points) == 0

    def test_starter_taken_out_is_not_a_fall(self):
        """Wheat DIY, 25 Dec: 0.40 to 0.09 of the jar, fed at 0.23."""
        rise = self.rise(*[0.23] * 6, *[0.40] * 6, *[0.09] * 4)
        assert rise.low_since is not None and rise.points[-1].rise_pct > 50

    def test_one_bad_photograph_is_not_starter_taken_out(self):
        assert self.rise(*[0.23] * 6, *[0.40] * 6, 0.02).low_since is None
        mended = self.rise(*[0.23] * 6, 0.02, *[0.40] * 6)
        assert mended.low_since is None and min(p.rise_pct for p in mended.points) == 0

    def test_something_in_front_for_a_while_leaves_no_mark(self):
        rise = self.rise(*[0.23] * 6, *[0.40] * 6, *[0.05] * 6, *[0.40] * 6)
        assert rise.low_since is None and rise.points[-1].rise_pct == pytest.approx(74, abs=2)

    def test_a_first_photograph_misread_low_is_not_what_it_rose_from(self):
        rise = self.rise(0.05, *[0.3] * 14, *[0.45] * 6, every=5)
        assert rise.points[-1].rise_pct == pytest.approx(50, abs=1)

    def test_the_jars_empty_place_after_a_feed_is_not_what_it_rose_from(self):
        """Old Rye, 25 Dec 2026: 0.825 was the gap where the jar goes."""
        for away in (1, 2, 5):
            rise = self.rise(*[0.825] * away, *[0.31] * 14, *[0.465] * 6, every=5)
            assert rise.low_since is None and rise.floor == pytest.approx(0.31)
            assert rise.points[-1].rise_pct == pytest.approx(50, abs=1)
        # Starter taken out later on is still seen.
        assert self.rise(0.825, *[0.31] * 14, *[0.1] * 4, every=5).low_since is not None

    def test_nothing_sure_is_nothing(self):
        assert self.rise(0.3, 0.4, confidence=0.1).points == []


class TestTheFedLevelSettles:
    """Right after a feed the jars are still in hand. What is read then is
    not what the starter rose from, whether it reads low or high, and until
    the fed level is known there is no rise at all."""

    def rise(self, *levels, every=5):
        return TestARiseReadAsAWhole().rise(*levels, every=every)

    def shown(self, *levels):
        """The rise as each photograph came in: None while it is settling."""
        found = []
        for upto in range(1, len(levels) + 1):
            rise = self.rise(*levels[:upto])
            found.append(None if rise.settling else round(rise.points[-1].rise_pct))
        return found

    def test_one_low_reading_and_then_the_starter_is_not_213_percent(self):
        """0.1 then 0.313 is exactly 213% when 0.1 is taken as the fed level."""
        rise = self.rise(0.1, 0.313)
        assert rise.settling and rise.points == [] and rise.floor is None

    def test_nor_when_the_next_readings_do_not_agree(self):
        """The old guard wanted the two after the low one within 0.02."""
        assert self.shown(0.1, 0.313, 0.36, 0.33, 0.33, 0.33) == [None, None, None, None, 0, 0]

    def test_nor_when_two_or_three_photographs_in_a_row_are_low(self):
        for low in (2, 3, 6):
            shown = self.shown(*[0.1] * low, *[0.313] * 4, 0.32)
            assert max(v for v in shown if v is not None) <= 3, shown
            assert self.rise(*[0.1] * low, *[0.313] * 4).floor == pytest.approx(0.313)

    def test_a_level_read_too_high_is_not_it_either(self):
        assert self.shown(0.82, 0.31, 0.31, 0.31, 0.32) == [None, None, None, 0, 3]
        assert self.shown(0.82, 0.82, 0.82, 0.31, 0.31, 0.31)[3:] == [None, None, 0]

    def test_it_settles_on_three_photographs_that_agree(self):
        assert self.shown(0.30, 0.31, 0.30, 0.30, 0.33) == [None, None, 0, 0, 10]
        assert not self.rise(0.30, 0.31, 0.30).settling

    def test_one_misread_while_it_stands_does_not_start_it_again(self):
        rise = self.rise(*[0.3] * 4, 0.7, *[0.3] * 4, *[0.45] * 6, every=10)
        assert rise.floor == pytest.approx(0.3) and rise.points[-1].rise_pct == pytest.approx(50, abs=1)

    def test_a_jump_after_the_first_hour_is_the_starters_own_business(self):
        rise = self.rise(*[0.3] * 3, 0.45, 0.6, every=40)
        assert rise.points[-1].rise_pct == pytest.approx(100, abs=1)

    def test_a_restless_reader_is_not_settling_for_ever(self):
        rise = self.rise(*[0.30, 0.34, 0.30, 0.34] * 4, every=5)
        assert not rise.settling and rise.floor == pytest.approx(0.30, abs=0.02)

    # 28 Dec 2026, 05:00 to 05:30 UTC, as the notebook has it. Old Rye was fed
    # at 05:00:05 and photographed at 05:00:42 with its jar on the scale; the
    # next three photographs were left out as moved; at 05:21 the baker marked
    # all three levels on the 05:20 photograph. The page said 213%, 0%, 0%.
    TONIGHT = {
        "Old Rye": ([(5451, "05:00:42", 0.1083), (5455, "05:20:43", 0.5292), (5456, "05:25:42", 0.5333),
                     (5457, "05:30:42", 0.5333)], 0.3386),
        "Rye DIY": ([(5455, "05:20:43", 0.5), (5456, "05:25:42", 0.4833), (5457, "05:30:42", 0.4875)], 0.4025),
        "Wheat DIY": ([(5455, "05:20:43", 0.325), (5456, "05:25:42", 0.3208), (5457, "05:30:42", 0.3125)], 0.2681),
    }

    def tonight(self, name, upto, marked):
        rows, mark_ = self.TONIGHT[name]
        readings = [
            RiseReading(jar_id=1, frame_id=frame, level=level, confidence=1.0,
                        taken_at=datetime.fromisoformat(f"2026-12-28T{at}"))
            for frame, at, level in rows[:upto]
        ]
        return box._one_rise(box._corrected(readings, {5455: mark_} if marked else {}))

    @pytest.mark.parametrize("name", ["Old Rye", "Rye DIY", "Wheat DIY"])
    def test_tonights_readings_as_the_reader_had_them(self, name):
        rows, _ = self.TONIGHT[name]
        for upto in range(1, len(rows) + 1):
            rise = self.tonight(name, upto, marked=False)
            assert rise.settling or max(p.rise_pct for p in rise.points) < 5, (name, upto)
        assert self.tonight(name, 2, marked=False).settling

    @pytest.mark.parametrize("name", ["Old Rye", "Rye DIY", "Wheat DIY"])
    def test_tonights_readings_with_the_bakers_marks(self, name):
        """A marked level is the fed level at once, and the jar's empty place
        before it is not: 0.3386 over 0.1083 was the 213%."""
        rows, mark_ = self.TONIGHT[name]
        first = next(i for i, row in enumerate(rows) if row[0] == 5455) + 1
        for upto in range(first, len(rows) + 1):
            rise = self.tonight(name, upto, marked=True)
            assert not rise.settling and rise.floor == pytest.approx(mark_, abs=0.03)
            assert max(p.rise_pct for p in rise.points) < 5, (name, upto)
        if name == "Old Rye":
            assert self.tonight(name, 1, marked=True).settling

    def test_the_page_says_settling_and_draws_no_fed_line_until_it_is(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=1)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        clock.tick(minutes=1)
        post_frame(client, [Drawn(0.1)], seed=1)        # the jar is not back yet
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.32)], seed=2)
        assert box.settling(session, jar, clock.now) and box.rise_now(session, jar, clock.now) is None
        page = client.get("/box").text
        assert ">settling</strong>" in page and "bx-mark-fed" not in page and "%</strong>" not in page
        assert ">settling</text>" in page and page.count('role="slider"') == 1
        assert "settling</dd>" in client.get("/").text
        for seed in (3, 4):
            clock.tick(minutes=5)
            post_frame(client, [Drawn(0.32)], seed=seed)
        assert not box.settling(session, jar, clock.now)
        assert box.rise_now(session, jar, clock.now).rise_pct < 4
        page = client.get("/box").text
        assert ">settling<" not in page and "bx-mark-fed" in page and ">fed</text>" in page
        assert "bx-mark-foot" not in page                # the jar's foot read as a 0% line

    def test_the_bakers_mark_settles_it_at_once(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=1)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        clock.tick(minutes=1)
        post_frame(client, [Drawn(0.1)], seed=1)
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.45)], seed=2)        # a smear over starter at 0.32
        frame = box.latest_frame(session)
        client.post("/box/level", data={"frame_id": frame.id, "jar_id": jar.id, "level": "0.32"})
        session.expire_all()
        assert not box.settling(session, jar, clock.now)
        assert box.rise_now(session, jar, clock.now).rise_pct == 0
        [mark_] = box.level_marks(session, frame, [jar], clock.now)
        assert mark_.fed == pytest.approx(0.32) and not mark_.settling


class TestJarsAreExpectedToMoveAfterAFeed:
    """A feed is the signal that the jars are in hand. A photograph that does
    not match then is what a feed looks like, and nothing is asked (28 Dec
    2026: three photographs "moved" between the feeds, and "The view has
    moved. Line up the jars" over a box whose jars were on the counter)."""

    def fed_and_moved(self, client, session, clock, jar, after=5):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=1)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        clock.tick(minutes=after)
        post_frame(client, [Drawn(0.3)], seed=1)
        frame = box.latest_frame(session)
        frame.unusual, frame.unusual_by = "moved", "auto"
        session.query(RiseReading).filter(RiseReading.frame_id == frame.id).delete()
        session.commit()
        return frame

    def test_a_view_that_moved_just_after_a_feed_asks_nothing(self, client, session, clock, jar):
        frame = self.fed_and_moved(client, session, clock, jar)
        assert box.handled(session, clock.now) and box.expected(session, frame, clock.now)
        page = client.get("/box").text
        assert "bx-concern" not in page and "The view has moved" not in page
        assert ">settling</strong>" in page          # fed, not read since: no dashes, no rise
        setup = client.get("/box/setup").text
        assert "just fed, so that is expected" in setup
        assert "draw them again" not in setup and "The box is like this now" not in setup

    def test_half_an_hour_on_it_is_a_question_again(self, client, session, clock, jar):
        frame = self.fed_and_moved(client, session, clock, jar, after=31)
        assert not box.handled(session, clock.now) and not box.expected(session, frame, clock.now)
        assert "The view has moved" in client.get("/box").text
        assert "draw them again" in client.get("/box/setup").text
        assert not box.settling(session, jar, clock.now)

    def test_what_the_baker_left_out_and_the_light_off_are_not_the_feed(self, client, session, clock, jar):
        frame = self.fed_and_moved(client, session, clock, jar)
        frame.unusual_by = "baker"
        assert not box.expected(session, frame, clock.now)
        frame.unusual, frame.unusual_by = "dark", "auto"
        assert not box.expected(session, frame, clock.now)

    def test_a_feed_under_way_at_the_station_counts_before_it_is_saved(self, client, session, clock, jar, monkeypatch):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        assert not box.handled(session, clock.now)
        from app.services import station
        monkeypatch.setattr(station, "current", lambda: object())
        assert box.handled(session, clock.now)

    def test_a_jar_the_box_does_not_know_is_not_the_boxs_business(self, client, session, clock, jar):
        post_frame(client, [Drawn(0.3)])
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        assert not box.handled(session, clock.now) and not box.settling(session, jar, clock.now)


class TestALevelPutRight:
    def levels(self, *found, marked=None):
        rows = [
            RiseReading(taken_at=T0 + timedelta(minutes=5 * i), level=v, confidence=1.0, frame_id=i)
            for i, v in enumerate(found)
        ]
        return [round(one.level, 3) for one in box._corrected(rows, marked or {})]

    def test_a_mark_moves_the_readings_round_it_as_much(self):
        assert self.levels(0.3, 0.32, 0.34, 0.36, marked={2: 0.44}) == [0.4, 0.42, 0.44, 0.46]

    def test_but_not_past_where_the_reader_lets_go(self):
        assert self.levels(0.3, 0.3, 0.3, 0.5, 0.5, 0.5, 0.5, marked={1: 0.4}) == [0.4, 0.4, 0.4, 0.5, 0.5, 0.5, 0.5]

    def test_one_misread_does_not_end_it(self):
        found = self.levels(0.3, 0.3, 0.7, 0.3, 0.3, marked={0: 0.4})
        assert found[3:] == [0.4, 0.4] and found[:2] == [0.4, 0.4]

    def test_a_mark_on_a_misread_is_about_it_only(self):
        assert self.levels(0.3, 0.3, 0.7, 0.3, 0.3, marked={2: 0.3}) == [0.3] * 5

    def test_between_two_marks_it_goes_evenly(self):
        assert self.levels(0.3, 0.3, 0.3, marked={0: 0.3, 2: 0.4}) == [0.3, 0.35, 0.4]

    def test_nothing_marked_changes_nothing(self):
        assert self.levels(0.3, 0.9, 0.3, 0.35) == [0.3, 0.9, 0.3, 0.35]

    def test_the_line_is_on_the_photograph_and_dragging_it_moves_the_rise(self, client, session, clock, jar):
        TestTheRiseCurve().a_day(client, session, clock, jar, [0.3, 0.36, 0.45, 0.6])
        page = client.get("/box").text
        frame = box.latest_frame(session)
        assert page.count('role="slider"') == 1 and 'id="bx-fix"' in page
        [mark_] = box.level_marks(session, frame, [jar], clock.now)
        read = session.scalars(select(RiseReading).where(RiseReading.frame_id == frame.id)).one().level
        assert mark_.level == pytest.approx(read) and mark_.fed < mark_.level
        before = box.rise_now(session, jar, clock.now).rise_pct
        answer = client.post(
            "/box/level", data={"frame_id": frame.id, "jar_id": jar.id, "level": "0.5"}, follow_redirects=False
        )
        assert answer.status_code == 303 and answer.headers["location"] == "/box"
        session.expire_all()
        [mark_] = box.level_marks(session, frame, [jar], clock.now)
        assert mark_.level == 0.5 and box.rise_now(session, jar, clock.now).rise_pct != pytest.approx(before)
        # What the reader said is kept as it was, and so is the photograph.
        assert session.scalars(select(RiseReading).where(RiseReading.frame_id == frame.id)).one().level == read
        assert frame.kept
        assert client.post("/box/level", data={"frame_id": frame.id, "jar_id": jar.id, "level": "3"}).status_code == 422


class TestTheRiseCurve:
    def test_a_jar_holding_less_than_it_was_fed_says_so_and_shows_no_rise(self, client, session, clock, jar):
        self.a_day(client, session, clock, jar, [0.4] * 6 + [0.6] * 9 + [0.12] * 4)
        assert box.rise_now(session, jar, clock.now) is None
        page = client.get("/box").text
        assert f"{jar.name} holds less than it was fed" in page and f'href="/jars/{jar.id}"' in page

    def test_a_feed_from_days_ago_is_still_what_it_rose_from(self, client, session, clock, jar):
        self.a_day(client, session, clock, jar, [0.3, 0.3, 0.3])
        clock.tick(days=4)
        for _ in range(3):
            clock.tick(minutes=5)
            post_frame(client, [Drawn(0.6)])
        points = box.rise_series(session, jar, clock.now - timedelta(hours=1))
        assert len(points) == 3 and 85 <= points[-1].rise_pct <= 115

    def a_day(self, client, session, clock, jar, levels: list[float]) -> None:
        """Mark the jar, feed it, three frames five minutes apart at the first
        level while it settles, then a frame an hour at the rest."""
        _, made = post_frame(client, [Drawn(levels[0])])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=1)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        for i, level in enumerate([levels[0]] * 2 + levels):
            clock.tick(minutes=5 if i < 3 else 60)
            post_frame(client, [Drawn(level)], seed=i + 1)
            client.post("/api/sensors/box", json=reading(air_c=25.0 + i * 0.1))

    def test_rise_is_measured_from_the_first_frame_after_the_feed(self, client, session, clock, jar):
        self.a_day(client, session, clock, jar, [0.3, 0.3, 0.36, 0.45, 0.6])
        points = box.rise_series(session, jar, T0 - timedelta(hours=1))
        assert len(points) == 7
        assert abs(points[0].rise_pct) < 4                       # just fed: nothing risen
        assert 85 <= points[-1].rise_pct <= 115                  # doubled
        assert [p.rise_pct for p in points] == sorted(p.rise_pct for p in points)

    def test_a_new_feed_starts_from_nothing_again(self, client, session, clock, jar):
        self.a_day(client, session, clock, jar, [0.3, 0.45, 0.6])
        clock.tick(minutes=1)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        for _ in range(3):
            clock.tick(minutes=5)
            post_frame(client, [Drawn(0.28)])
        clock.tick(hours=1)
        post_frame(client, [Drawn(0.35)])
        points = box.rise_series(session, jar, T0 - timedelta(hours=1))
        assert abs(points[-2].rise_pct) < 4 and 15 <= points[-1].rise_pct <= 35

    def test_frames_from_before_any_feed_have_nothing_to_rise_from(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.5)])
        assert box.rise_series(session, jar, T0 - timedelta(hours=1)) == []

    def test_the_jars_page_draws_it_with_the_temperatures_and_the_feed(self, client, session, clock, jar):
        client.post("/api/sensors/box", json=reading())
        probe = session.scalars(select(Probe)).first()
        probe.jar_id = jar.id
        session.commit()
        self.a_day(client, session, clock, jar, [0.3, 0.36, 0.45, 0.6])
        chart = box_chart.for_jar(session, jar, clock.now, UTC)
        assert chart is not None and chart.rise and chart.air_temp and len(chart.feeds) == 1
        assert 85 <= chart.last_rise <= 115
        page = client.get(f"/jars/{jar.id}").text
        assert "In the box" in page and 'class="bc-rise"' in page and 'class="bc-feed"' in page
        assert 'class="bc-air"' in page

    def test_a_jar_the_box_knows_nothing_about_has_no_chart(self, client, session, jar):
        assert box_chart.for_jar(session, jar, T0, UTC) is None
        assert "In the box" not in client.get(f"/jars/{jar.id}").text


def test_the_box_migration_touches_no_existing_table(tmp_path):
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

    def schema(table: str) -> str:
        with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
            return conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]

    alembic("upgrade", "3d9f5a1c7b62")       # the schema as 1.8.1 left it
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO jar (id, name, origin, state, feed_interval_room_h, feed_interval_fridge_h,"
            " is_control, archived, created_at) VALUES (1, 'Old Rye', 'PURCHASED', 'ACTIVE', 12, 168, 0, 0, '2026-11-01 09:00:00')"
        )
        conn.execute(
            "INSERT INTO feeding (jar_id, fed_at, starter_g, flour_g, water_g, source, created_at)"
            " VALUES (1, '2026-11-30 08:00:00', 30, 100, 100, 'manual', '2026-11-30 08:00:05')"
        )
    before = {t: schema(t) for t in ("jar", "feeding", "ingredient")}
    alembic("upgrade", "b209f59d1f1a")       # the box's own migration, not what came after
    assert {t: schema(t) for t in before} == before
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        assert conn.execute("SELECT count(*) FROM feeding").fetchone()[0] == 1
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"probe", "box_reading", "probe_reading", "box_frame", "jar_roi", "rise_reading"} <= tables
    alembic("downgrade", "3d9f5a1c7b62")
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        assert conn.execute("SELECT count(*) FROM feeding").fetchone()[0] == 1
