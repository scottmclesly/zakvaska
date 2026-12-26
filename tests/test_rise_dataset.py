"""The rise training set: frames kept whole while collecting, the boxes each
frame was read with, labels, what to label next, and the zip."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import timedelta

from sqlalchemy import select

from app.config import get_settings
from app.models import BoxFrame, Jar, RiseLabel
from app.models.enums import JarOrigin
from app.services import jars as jar_service
from app.services import rise_dataset
from tests.synth_jars import Jar as Drawn
from tests.test_box import T0, clock, jar, mark, post_frame  # noqa: F401 - fixtures
from tests.test_box import _fresh_box  # noqa: F401 - autouse fixture


def collect(client, on: bool = True) -> None:
    answer = client.post("/box/dataset/collect", data={"on": "1"} if on else {}, follow_redirects=False)
    assert answer.status_code == 303


def feed(session, jar: Jar, at) -> None:
    jar_service.log_feeding(session, jar, fed_at=at, starter_g=30.0, flour_g=100.0, water_g=100.0)
    session.commit()


def frames(session) -> list[BoxFrame]:
    session.expire_all()
    return session.scalars(select(BoxFrame).order_by(BoxFrame.taken_at)).all()


class TestCollecting:
    def test_off_by_default_and_frames_thin_as_before(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        assert rise_dataset.collecting(session) is False
        for _ in range(11):
            clock.tick(minutes=5)
            post_frame(client, [Drawn(0.3)])
        clock.tick(days=4)
        post_frame(client, [Drawn(0.3)])
        assert len(frames(session)) == 2

    def test_while_collecting_every_frame_is_kept_whole(self, client, session, clock, jar):
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        collect(client)
        for _ in range(11):
            clock.tick(minutes=5)
            post_frame(client, [Drawn(0.3)])
        clock.tick(days=40)
        post_frame(client, [Drawn(0.3)])
        kept = frames(session)
        assert len(kept) == 13 and all(f.kept for f in kept)
        assert len(list(get_settings().box_dir.rglob("*.jpg"))) == 13

    def test_switching_on_keeps_what_is_still_on_disk_with_the_boxes_it_was_read_with(
        self, client, session, clock, jar,
    ):
        post_frame(client, [Drawn(0.3)])                      # before any box was drawn
        clock.tick(minutes=5)
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.3)])                      # stamped as it arrived
        collect(client)
        first, second, third = frames(session)
        assert first.kept and second.kept and third.kept
        assert rise_dataset.frame_rois(first) == {}           # no box yet then
        assert jar.id in rise_dataset.frame_rois(third)

    def test_a_box_redrawn_later_does_not_move_an_old_frame(self, client, session, clock, jar):
        collect(client)
        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.3)])
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.3)])                      # the newest is read again; [1] is not
        before = rise_dataset.frame_rois(frames(session)[1])[jar.id]
        x, y, w, h = made.rois[0]
        mark(client, jar, (x + 0.01, y, w, h))
        assert rise_dataset.frame_rois(frames(session)[1])[jar.id] == before

    def test_stopping_keeps_what_was_kept(self, client, session, clock, jar):
        collect(client)
        post_frame(client, [Drawn(0.3)])
        collect(client, on=False)
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.3)])
        assert [f.kept for f in frames(session)] == [True, False]

    def test_the_box_page_shows_the_set(self, client, session, clock, jar):
        assert "Start collecting" in client.get("/box/label").text
        collect(client)
        page = client.get("/box/label").text
        assert "Collecting." in page and "Stop collecting" in page


def a_rise(client, session, clock, jar, levels):
    """Collecting, a jar marked and fed, then a frame every ten minutes."""
    collect(client)
    _, made = post_frame(client, [Drawn(levels[0])])
    mark(client, jar, made.rois[0])
    clock.tick(minutes=1)
    feed(session, jar, clock.now)
    for i, level in enumerate(levels):
        clock.tick(minutes=10)
        post_frame(client, [Drawn(level)], seed=i + 1)


class TestLabels:
    def test_a_label_is_saved_and_replaced(self, client, session, clock, jar):
        a_rise(client, session, clock, jar, [0.3, 0.32])
        frame = frames(session)[1]
        for level in ("0.31", "0.33"):
            answer = client.post("/box/label", data={"frame_id": frame.id, "jar_id": jar.id, "level": level},
                                 follow_redirects=False)
            assert answer.status_code == 303 and "saved=" in answer.headers["location"]
        (row,) = session.scalars(select(RiseLabel)).all()
        assert row.level == 0.33 and row.source == "baker"

    def test_cant_tell_is_a_label_with_no_level(self, client, session, clock, jar):
        a_rise(client, session, clock, jar, [0.3])
        frame = frames(session)[1]
        client.post("/box/label", data={"frame_id": frame.id, "jar_id": jar.id, "unreadable": "1"})
        (row,) = session.scalars(select(RiseLabel)).all()
        assert row.level is None

    def test_a_level_off_the_jar_or_a_jar_not_on_the_frame_is_refused(self, client, session, clock, jar):
        a_rise(client, session, clock, jar, [0.3])
        frame = frames(session)[1]
        assert client.post("/box/label", data={"frame_id": frame.id, "jar_id": jar.id, "level": "1.5"}).status_code == 422
        assert client.post("/box/label", data={"frame_id": frame.id, "jar_id": jar.id + 99, "level": "0.5"}).status_code == 422
        assert session.scalars(select(RiseLabel)).all() == []


class TestWhatToLabelNext:
    def test_right_after_the_feed_first_then_each_half_hour(self, client, session, clock, jar):
        a_rise(client, session, clock, jar, [0.3, 0.31, 0.33, 0.36, 0.4, 0.45, 0.5])
        seen = []
        for _ in range(3):
            item = rise_dataset.next_item(session)
            seen.append(item.bucket)
            rise_dataset.label(session, item.frame, item.jar_id, 0.4, clock.now)
        assert seen == [0, 1, 2]

    def test_the_page_offers_the_next_and_skip_passes_over_it(self, client, session, clock, jar):
        a_rise(client, session, clock, jar, [0.3, 0.31, 0.4, 0.5])
        page = client.get("/box/label")
        assert page.status_code == 200 and "Click where the top of the starter is" in page.text
        first = rise_dataset.next_item(session)
        skipped = client.get(f"/box/label?skip={first.frame.id}-{first.jar_id}").text
        assert f"/box/frame/{first.frame.id}/jar/{first.jar_id}.jpg" not in skipped

    def test_nothing_left(self, client, session, clock, jar):
        page = client.get("/box/label")
        assert page.status_code == 200 and "Nothing left to mark" in page.text

    def test_the_crop_is_served(self, client, session, clock, jar):
        a_rise(client, session, clock, jar, [0.3])
        frame = frames(session)[1]
        answer = client.get(f"/box/frame/{frame.id}/jar/{jar.id}.jpg")
        assert answer.status_code == 200 and answer.headers["content-type"] == "image/jpeg"
        assert client.get(f"/box/frame/{frame.id}/jar/{jar.id + 9}.jpg").status_code == 404


class TestProgress:
    def test_a_rise_counts_once_six_half_hours_are_marked_and_the_reader_is_scored(
        self, client, session, clock, jar,
    ):
        levels = [0.3 + 0.03 * i for i in range(20)]
        a_rise(client, session, clock, jar, levels)
        for _ in range(5):
            item = rise_dataset.next_item(session)
            rise_dataset.label(session, item.frame, item.jar_id, rise_dataset.reading_for(
                session, item.frame.id, item.jar_id).level, clock.now)
        assert rise_dataset.progress(session).jars[0].rises == 0
        item = rise_dataset.next_item(session)
        rise_dataset.label(session, item.frame, item.jar_id, 0.95, clock.now)   # the reader was far off here
        p = rise_dataset.progress(session).jars[0]
        assert p.rises == 1 and p.labelled == 6 and p.rule_checked == 6
        assert p.rule_score == round(100 * 5 / 6)


class TestTheExport:
    def test_labelled_frames_with_crops_and_the_readers_own_reading(self, client, session, clock, jar):
        other = jar_service.create_jar(session, name="Wheat DIY", origin=JarOrigin.HOMEMADE)
        session.commit()
        collect(client)
        _, made = post_frame(client, [Drawn(0.3), Drawn(0.5)])
        mark(client, jar, made.rois[0])
        mark(client, other, made.rois[1])
        clock.tick(minutes=1)
        feed(session, jar, clock.now)
        clock.tick(minutes=10)
        post_frame(client, [Drawn(0.32), Drawn(0.5)])
        frame = frames(session)[-1]
        rise_dataset.label(session, frame, jar.id, 0.33, clock.now)

        answer = client.get("/box/dataset.zip")
        assert answer.status_code == 200 and answer.headers["content-type"] == "application/zip"
        archive = zipfile.ZipFile(io.BytesIO(answer.content))
        names = set(archive.namelist())
        assert {"README.txt", "labels.csv", "feeds.csv", "manifest.json",
                f"frames/{frame.id}.jpg", f"crops/{frame.id}_{jar.id}.jpg"} <= names
        rows = list(csv.DictReader(io.StringIO(archive.read("labels.csv").decode())))
        assert len(rows) == 1
        row = rows[0]
        assert row["jar_name"] == "Old Rye" and float(row["label_level"]) == 0.33
        assert abs(float(row["rule_level"]) - 0.32) <= 0.02
        assert float(row["minutes_since_feed"]) == 10.0

        everything = zipfile.ZipFile(io.BytesIO(client.get("/box/dataset.zip?unlabelled=1").content))
        rows = list(csv.DictReader(io.StringIO(everything.read("labels.csv").decode())))
        assert len(rows) == 4                                  # two frames, two jars
        assert sum(1 for r in rows if r["label_level"]) == 1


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

    alembic("upgrade", "b6d2f8a4c1e7")
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        conn.execute("INSERT INTO box_frame (taken_at, path, width, height) VALUES ('2026-12-12 23:00:00', 'a.jpg', 640, 480)")
    alembic("upgrade", "c8e1a5f3d9b4")
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        assert conn.execute("SELECT kept, rois_json FROM box_frame").fetchone() == (0, None)
        assert conn.execute("SELECT count(*) FROM rise_label").fetchone()[0] == 0
    alembic("downgrade", "b6d2f8a4c1e7")
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        assert conn.execute("SELECT count(*) FROM box_frame").fetchone()[0] == 1


_ = (T0, timedelta)
