"""Sample tubes: the reader against drawn tubes, a sample going in and
coming out, whose dough it is, and the alert that comes from the rise and
not from the clock. Frames are drawn (tests/synth_tubes.py), but for the
first photograph of real tubes."""

from __future__ import annotations

import shutil
from pathlib import Path
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import select

from app.config import get_settings
from app.models import BoxTube, TubeLabel, TubeReading, TubeSample
from app.models.alert import Alert
from app.models.enums import AlertKind, IngredientRole
from app.models.recipe import Recipe, RecipeIngredient, RecipeStage, RecipeVersion
from app.services import alerts as alert_service
from app.services import bakeplan, bakes, box, box_live, followalong, tube_vision, tubes
from app.services.bakeplan import PlanInputs
from tests import synth_tubes as drawn

TZ = __import__("zoneinfo").ZoneInfo("America/New_York")
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh_box():
    box_live.live.reset()
    shutil.rmtree(get_settings().box_dir, ignore_errors=True)
    yield
    shutil.rmtree(get_settings().box_dir, ignore_errors=True)


def marks() -> tube_vision.Marks:
    return tube_vision.read(drawn.frame(None), drawn.ROI).marks


# --- the first real tubes ---------------------------------------------------------

#: The first photograph of real tubes (2026-12-29): two, empty, standing
#: between the jars, their rings drawn with a marker pen and so thin and
#: half clear. Each box is the lit part of a tube, a dozen pixels wide.
REAL = Path(__file__).parent / "fixtures" / "box-tubes-empty.jpg"
REAL_TUBES = {
    "left": ((149 / 640, 120 / 480, 14 / 640, 188 / 480), (140, 164)),
    "right": ((370 / 640, 147 / 480, 16 / 640, 159 / 480), (366, 388)),
}


@pytest.mark.parametrize("which", ["left", "right"])
class TestRealTubes:
    def test_marker_rings_are_seen_on_an_empty_tube(self, which):
        roi, _ = REAL_TUBES[which]
        seen = tube_vision.read(Image.open(REAL), roi)
        assert seen.state == tube_vision.EMPTY
        assert 0.35 < seen.marks.zero - seen.marks.full < 0.55

    @pytest.mark.parametrize("px", [-8, -4, 4, 8])
    def test_a_box_a_few_pixels_off_still_finds_them(self, which, px):
        roi, _ = REAL_TUBES[which]
        seen = tube_vision.find(Image.open(REAL), (roi[0] + px / 640, *roi[1:]))
        assert seen.state == tube_vision.EMPTY and seen.marks is not None

    @pytest.mark.parametrize("level", [-0.3, 0.0, 0.5, 0.9, 1.3])
    def test_dough_painted_in_reads_where_it_stands(self, which, level):
        roi, (left, right) = REAL_TUBES[which]
        image = Image.open(REAL).convert("RGB")
        marks = tube_vision.read(image, roi).marks
        top, height = roi[1] * 480, roi[3] * 480
        zero, full = top + marks.zero * height, top + marks.full * height
        ImageDraw.Draw(image).rectangle((left, zero - level * (zero - full), right, 312), fill=(90, 85, 70))
        seen = tube_vision.find(image, roi, marks)
        assert seen.state == tube_vision.SAMPLE
        assert seen.level == pytest.approx(level, abs=0.05)

    def test_known_bands_are_not_unlearnt_for_other_stripes(self, which):
        roi, (left, right) = REAL_TUBES[which]
        image = Image.open(REAL).convert("RGB")
        marks = tube_vision.read(image, roi).marks
        top, height = roi[1] * 480, roi[3] * 480
        zero, full = top + marks.zero * height, top + marks.full * height
        # The upper band rubbed off, and a printed line half way up.
        draw = ImageDraw.Draw(image)
        draw.rectangle((left, full - 12, right, full + 2), fill=(254, 254, 254))
        draw.rectangle((left, (zero + full) / 2, right, (zero + full) / 2 + 3), fill=(60, 60, 60))
        seen = tube_vision.read(image, roi, marks)
        assert seen.marks is None

    def test_dough_does_not_teach_the_marks(self, which):
        # It is read by the bands over it, and those are only a guess.
        roi, (left, right) = REAL_TUBES[which]
        image = Image.open(REAL).convert("RGB")
        ImageDraw.Draw(image).rectangle((left, 268, right, 312), fill=(90, 85, 70))
        seen = tube_vision.read(image, roi)
        # Rings this faint over dough may not be made out at all.
        assert seen.state in (tube_vision.SAMPLE, tube_vision.UNMARKED)
        assert seen.marks is None or seen.guessed


# --- the first real dough ----------------------------------------------------------

#: 2026-12-30, 19:39: one tube, in the right-hand place, levain to its lower
#: ring; the left-hand place bare. Its box had just been drawn again, over
#: the filled tube, so no rings were known. And 18:19 the same evening: both
#: tubes in, their dough near the upper ring. Boxes and rings as the notebook
#: had them; the camera stood 4 px (0.0083) above where they were drawn.
FILLED = Path(__file__).parent / "fixtures" / "box-tube-filled-2026-12-30.jpg"
RISEN = Path(__file__).parent / "fixtures" / "box-tubes-risen-2026-12-30.jpg"
CAMERA = -0.0083
PLACE_1 = (0.2844, 0.3333 + CAMERA, 0.01875, 0.3333)
MARKS_1 = tube_vision.Marks(0.6458, 0.1583, 0.0667)
PLACE_2_REDRAWN = (0.6218, 0.2954 + CAMERA, 0.0426, 0.4128)
PLACE_2_BEFORE = (0.6266, 0.3042 + CAMERA, 0.0219, 0.375)
MARKS_2_BEFORE = tube_vision.Marks(0.65, 0.25, 0.0667)
#: Tube 1's rings, as a share of the frame: all that was known of spacing.
SPACING = (MARKS_1.zero - MARKS_1.full) * PLACE_1[3]


class TestRealDough:
    def test_a_filled_tube_in_a_box_just_drawn_is_read(self):
        seen = tube_vision.find(Image.open(FILLED), PLACE_2_REDRAWN)
        assert seen.state == tube_vision.SAMPLE and seen.guessed
        assert seen.level == pytest.approx(0.0, abs=0.05)
        assert seen.marks.full < seen.marks.zero

    def test_as_it_was_through_the_rings_learnt_empty(self):
        image = Image.open(FILLED)
        known = tube_vision.find(image, PLACE_2_BEFORE, MARKS_2_BEFORE)
        guess = tube_vision.find(image, PLACE_2_REDRAWN, spacing=SPACING / PLACE_2_REDRAWN[3])
        assert guess.level == pytest.approx(known.level, abs=0.05)

    def test_the_place_with_no_tube_in_it_is_a_tube_gone(self):
        assert tube_vision.find(Image.open(FILLED), PLACE_1, MARKS_1).state == tube_vision.ABSENT

    def test_risen_dough_is_read_by_another_tubes_spacing(self):
        image = Image.open(RISEN)
        known = tube_vision.find(image, PLACE_2_BEFORE, MARKS_2_BEFORE)
        guess = tube_vision.find(image, PLACE_2_REDRAWN, spacing=SPACING / PLACE_2_REDRAWN[3])
        assert known.level > 0.8
        assert guess.state == tube_vision.SAMPLE and guess.level == pytest.approx(known.level, abs=0.08)

    @pytest.mark.parametrize("dy", [-0.0167, -0.0083, 0.0, 0.0083, 0.0167])
    def test_no_rings_are_learnt_off_it_with_the_box_a_little_off(self, dy):
        # The dark over the light pad, cut by the top of the box, once passed
        # for an upper ring and the real upper ring for the lower.
        image = Image.open(FILLED)
        guess = tube_vision.find(image, PLACE_2_REDRAWN)
        x, y, w, h = PLACE_2_REDRAWN
        seen = tube_vision.find(image, (x, y + dy, w, h), guess.marks, sure=False)
        assert seen.state == tube_vision.SAMPLE and seen.marks is None
        assert seen.level == pytest.approx(0.0, abs=0.06)
        fresh = tube_vision.find(image, (x, y + dy, w, h))
        assert fresh.state == tube_vision.SAMPLE and fresh.guessed and fresh.level == pytest.approx(0.0, abs=0.06)

    def test_the_guessed_rings_read_the_next_photograph_the_same(self):
        image = Image.open(FILLED)
        guess = tube_vision.find(image, PLACE_2_REDRAWN)
        again = tube_vision.find(image, PLACE_2_REDRAWN, guess.marks, sure=False)
        assert again.state == tube_vision.SAMPLE and not again.guessed
        assert again.level == pytest.approx(guess.level, abs=0.03)


# --- the reader -----------------------------------------------------------------


class TestTheReader:
    def test_an_empty_banded_tube_gives_up_its_marks(self):
        seen = tube_vision.read(drawn.frame(None), drawn.ROI)
        assert seen.state == tube_vision.EMPTY
        height = drawn.FLOOR - 120
        assert seen.marks.zero == pytest.approx((drawn.ZERO - 120) / height, abs=0.02)
        assert seen.marks.full == pytest.approx((drawn.FULL - 120) / height, abs=0.02)

    @pytest.mark.parametrize("level", [0.0, 0.2, 0.5, 0.8])
    def test_the_dough_is_read_between_the_bands(self, level):
        seen = tube_vision.read(drawn.frame(level), drawn.ROI, marks())
        assert seen.state == tube_vision.SAMPLE
        assert seen.level == pytest.approx(level, abs=0.06)

    def test_filled_short_reads_under_zero(self):
        seen = tube_vision.read(drawn.frame(-0.3), drawn.ROI, marks())
        assert seen.state == tube_vision.SAMPLE and seen.level == pytest.approx(-0.3, abs=0.06)

    def test_behind_the_upper_band_it_is_at_the_band(self):
        seen = tube_vision.read(drawn.frame(1.03), drawn.ROI, marks())
        assert seen.state == tube_vision.SAMPLE and seen.level == 1.0

    def test_past_the_upper_band_it_reads_on(self):
        seen = tube_vision.read(drawn.frame(1.4), drawn.ROI, marks())
        assert seen.state == tube_vision.SAMPLE and seen.level == pytest.approx(1.4, abs=0.08)

    @pytest.mark.parametrize("dy", [-8, 6])
    def test_a_tube_put_back_higher_or_lower_reads_the_same(self, dy):
        seen = tube_vision.read(drawn.frame(0.5, dy=dy), drawn.ROI, marks())
        assert seen.level == pytest.approx(0.5, abs=0.07)

    def test_the_bare_gap_is_a_tube_gone(self):
        assert tube_vision.read(drawn.frame(tube=False), drawn.ROI, marks()).state == tube_vision.ABSENT

    def test_a_tube_with_no_bands_is_not_guessed_at(self):
        assert tube_vision.read(drawn.frame(0.5, bands=False), drawn.ROI).state == tube_vision.UNMARKED
        # Clear and unbanded, it is nothing the camera can see.
        assert tube_vision.read(drawn.frame(None, bands=False), drawn.ROI).state == tube_vision.ABSENT

    def test_dough_at_the_fill_line_gives_a_guess_at_the_bands(self):
        seen = tube_vision.read(drawn.frame(0.0), drawn.ROI)
        assert seen.state == tube_vision.SAMPLE and seen.guessed
        assert seen.level == pytest.approx(0.0, abs=0.05)
        assert seen.marks.zero == pytest.approx(marks().zero, abs=0.03)
        assert seen.marks.full == pytest.approx(marks().full, abs=0.02)

    @pytest.mark.parametrize("level", [-0.2, 0.3, 0.6])
    def test_with_the_spacing_known_risen_dough_is_read_too(self, level):
        spacing = marks().zero - marks().full
        seen = tube_vision.read(drawn.frame(level), drawn.ROI, spacing=spacing)
        assert seen.guessed and seen.level == pytest.approx(level, abs=0.07)

    def test_a_guess_gives_way_to_the_empty_tubes_own_bands(self):
        off = tube_vision.Marks(marks().zero + 0.12, marks().full, 0.03)
        seen = tube_vision.read(drawn.frame(None), drawn.ROI, off, sure=False)
        assert seen.state == tube_vision.EMPTY and seen.marks.zero == pytest.approx(marks().zero, abs=0.01)
        assert tube_vision.read(drawn.frame(None), drawn.ROI, off).marks is None

    def test_the_light_off_says_nothing(self):
        assert tube_vision.read(drawn.frame(0.5, lit=False), drawn.ROI, marks()) is None

    def test_rise_is_volume_over_what_went_in(self):
        assert tube_vision.rise_percent(0.5, 0.0) == 50.0
        assert tube_vision.rise_percent(1.0, 0.0) == 100.0
        # Filled a tenth short and risen to the fill line: it has still grown.
        assert tube_vision.rise_percent(0.0, -0.1) == pytest.approx(11.1, abs=0.1)


# --- in and out of the box ---------------------------------------------------------


def a_tube(session) -> BoxTube:
    return tubes.set_place(session, None, *drawn.ROI, T0)


def photograph(session, at: datetime, *args, **kwargs):
    return box.store_frame(session, drawn.jpeg(*args, **kwargs), at)


def samples(session) -> list[TubeSample]:
    return list(session.scalars(select(TubeSample).order_by(TubeSample.placed_at)))


class TestInAndOut:
    def test_the_bands_are_learnt_from_the_empty_tube(self, session):
        tube = a_tube(session)
        assert tube.name == "Tube 1" and tube.zero is None
        photograph(session, T0, None)
        assert tube.zero is not None and tube.full < tube.zero
        assert samples(session) == []

    def test_dough_in_the_tube_opens_a_sample(self, session):
        a_tube(session)
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.0)
        (sample,) = samples(session)
        assert sample.is_open and sample.placed_at == T0 + timedelta(minutes=5)
        assert sample.stage_log_id is None

    def test_one_photograph_without_it_does_not_end_it(self, session):
        a_tube(session)
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.1)
        photograph(session, T0 + timedelta(minutes=10), tube=False)
        assert samples(session)[0].is_open
        photograph(session, T0 + timedelta(minutes=15), 0.2)
        assert samples(session)[0].is_open

    def test_two_running_do(self, session):
        a_tube(session)
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.1)
        photograph(session, T0 + timedelta(minutes=10), tube=False)
        photograph(session, T0 + timedelta(minutes=15), tube=False)
        (sample,) = samples(session)
        assert sample.removed_at == T0 + timedelta(minutes=10)

    def test_a_washed_tube_put_back_starts_a_new_sample(self, session):
        a_tube(session)
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.3)
        photograph(session, T0 + timedelta(minutes=10), None)
        photograph(session, T0 + timedelta(minutes=15), None)
        photograph(session, T0 + timedelta(minutes=20), 0.0)
        first, second = samples(session)
        assert not first.is_open and second.is_open

    def test_an_unbanded_tube_is_read_for_nothing(self, session):
        a_tube(session)
        photograph(session, T0, 0.4, bands=False)
        assert samples(session) == []
        assert [r.state for r in session.scalars(select(TubeReading))] == [tube_vision.UNMARKED]

    def test_a_tube_standing_as_it_stood_is_written_down_once(self, session):
        a_tube(session)
        for n in range(4):
            photograph(session, T0 + timedelta(minutes=5 * n), None)
        assert len(session.scalars(select(TubeReading)).all()) == 1

    def test_its_rise_is_against_where_it_started(self, session):
        a_tube(session)
        photograph(session, T0, None)
        for n, level in enumerate([-0.3, -0.3, -0.2, 0.2, 0.45]):
            photograph(session, T0 + timedelta(minutes=5 * (n + 1)), level)
        found = tubes.points(session, samples(session)[0])
        assert found[0].pct == pytest.approx(0, abs=4)
        assert found[-1].pct == pytest.approx(107, abs=12)   # 1.45 volumes over 0.7

    def test_moving_a_tubes_box_right_away_forgets_its_bands(self, session):
        tube = a_tube(session)
        photograph(session, T0, None)
        x, y, w, h = drawn.ROI
        tubes.set_place(session, tube, x, y - 0.02, w, h, T0)
        assert tube.zero is not None   # read again at once, off the newest photograph
        tubes.set_place(session, tube, 0.05, 0.1, 0.03, 0.3, T0)
        assert tube.zero is None

    def test_a_jar_is_not_drawn_as_a_tube(self, session):
        with pytest.raises(tubes.TubeError):
            tubes.set_place(session, None, 0.1, 0.1, 0.4, 0.5, T0)


# --- a box drawn over a tube with dough in it ---------------------------------------


def later(n: int) -> datetime:
    return T0 + timedelta(minutes=5 * n)


class TestABoxDrawnOverAFilledTube:
    def redraw(self, session, tube, dy=-0.03, more=0.05):
        x, y, w, h = drawn.ROI
        return tubes.set_place(session, tube, x, y + dy, w, h + more, T0, box.latest_frame(session))

    def test_a_new_box_reads_the_dough_at_once(self, session):
        photograph(session, T0, 0.0)
        tube = a_tube(session)
        (sample,) = samples(session)
        assert sample.is_open and tube.zero is not None and tube.marks_at is None
        (reading,) = session.scalars(select(TubeReading)).all()
        assert reading.state == tube_vision.SAMPLE and reading.level == pytest.approx(0.0, abs=0.05)

    def test_and_goes_on_reading_it_as_it_rises(self, session):
        photograph(session, T0, 0.0)
        a_tube(session)
        for n, level in enumerate((0.1, 0.4, 0.8), start=1):
            photograph(session, later(n), level)
        (sample,) = samples(session)
        assert tubes.points(session, sample)[-1].pct == pytest.approx(80, abs=8)

    def test_the_empty_tube_then_teaches_its_real_bands(self, session):
        photograph(session, T0, 0.0)
        tube = a_tube(session)
        photograph(session, later(1), None)
        assert tube.marks_at == later(1)
        assert tube.zero == pytest.approx(marks().zero, abs=0.01)

    def test_redrawing_keeps_the_sample_its_name_and_what_it_read(self, session):
        tube = a_tube(session)
        photograph(session, T0, None)
        for n, level in enumerate((0.0, 0.2, 0.4), start=1):
            photograph(session, later(n), level)
        tubes.name_sample(session, tube, "Market levain")
        before = tubes.points(session, samples(session)[0])
        self.redraw(session, tube)
        (sample,) = samples(session)
        assert sample.is_open and sample.label == "Market levain" and sample.placed_at == later(1)
        after = tubes.points(session, sample)
        assert len(after) == len(before)
        assert after[-1].pct == pytest.approx(before[-1].pct, abs=5)
        assert tube.zero is not None and tube.marks_at is None

    def test_and_it_still_alerts_when_it_has_doubled(self, session):
        tube = a_tube(session)
        photograph(session, T0, None)
        photograph(session, later(1), 0.0)
        photograph(session, later(2), 0.5)
        tubes.name_sample(session, tube, "Market levain")
        self.redraw(session, tube)
        photograph(session, later(3), 1.1)
        photograph(session, later(4), 1.15)
        result = alert_service.reconcile(session, later(4))
        (alert,) = [a for a in result.fired if a.tube_sample_id]
        assert alert.due_at == later(4)
        assert tubes.said_alone(session, samples(session)[0], alert.due_at) == "Market levain — the sample has doubled"

    def test_a_sample_first_seen_on_the_photograph_redrawn_on_stays(self, session):
        tube = a_tube(session)
        photograph(session, T0, None)
        photograph(session, later(1), 0.0)
        self.redraw(session, tube)
        (sample,) = samples(session)
        assert sample.is_open and sample.placed_at == later(1)

    def test_reading_again_since_a_time_leaves_the_sample_alone(self, session):
        tube = a_tube(session)
        photograph(session, T0, None)
        for n, level in enumerate((0.0, 0.2, 0.4), start=1):
            photograph(session, later(n), level)
        tubes.name_sample(session, tube, "Market levain")
        session.commit()
        assert tubes.reread_since(session, tube, later(1)) == 3
        (sample,) = samples(session)
        assert sample.label == "Market levain" and sample.placed_at == later(1)
        assert [round(p.pct, -1) for p in tubes.points(session, sample)] == [0, 20, 40]


class TestTheJarsBoxesDrawnAgain:
    """After a feed the jars stand a little off, the photograph is left out,
    and the baker draws a jar's box on it: it is the normal one from then."""

    def a_jar(self, session):
        from app.models import Jar
        from app.models.enums import JarOrigin

        jar = Jar(name="Rye", origin=JarOrigin.HOMEMADE)
        session.add(jar)
        session.commit()
        return jar

    def left_out(self, session):
        tube = a_tube(session)
        photograph(session, T0, None)
        photograph(session, later(1), 0.0)
        frame, _ = photograph(session, later(2), 0.2)
        frame.unusual, frame.unusual_by = "moved", "auto"
        for reading in session.scalars(select(TubeReading).where(TubeReading.frame_id == frame.id)):
            session.delete(reading)
        session.commit()
        return tube, frame

    def test_the_tubes_are_read_off_it_too(self, session):
        tube, frame = self.left_out(session)
        box.set_roi(session, self.a_jar(session), 0.2, 0.2, 0.2, 0.5, later(2))
        assert frame.unusual is None
        (reading,) = session.scalars(select(TubeReading).where(TubeReading.frame_id == frame.id)).all()
        assert reading.state == tube_vision.SAMPLE and reading.level == pytest.approx(0.2, abs=0.06)
        assert len(samples(session)) == 1

    def test_and_when_the_baker_says_it_was_normal(self, session):
        tube, frame = self.left_out(session)
        box.set_unusual(session, frame, False)
        assert session.scalars(select(TubeReading).where(TubeReading.frame_id == frame.id)).all()

    def test_a_tubes_box_goes_with_the_camera_to_the_new_photograph(self, session):
        tube = a_tube(session)
        jar = self.a_jar(session)
        photograph(session, T0, None)
        box.set_roi(session, jar, 0.2, 0.2, 0.2, 0.5, T0)
        frame, _ = photograph(session, later(1), None)
        frame.track_json = '{"camera": [0.0, -0.0167], "score": 4.0, "busy": 0.0}'
        session.commit()
        y = tube.y
        box.set_roi(session, jar, 0.2, 0.2, 0.2, 0.5, later(1))
        assert tube.y == pytest.approx(y - 0.0167, abs=0.0002) and tube.frame_id == frame.id

    def test_not_when_the_cameras_place_is_not_known(self, session):
        tube = a_tube(session)
        jar = self.a_jar(session)
        photograph(session, T0, None)
        box.set_roi(session, jar, 0.2, 0.2, 0.2, 0.5, T0)
        frame, _ = photograph(session, later(1), None)
        frame.track_json = '{"camera": [0.0, -0.0167], "score": 40.0, "busy": null}'
        session.commit()
        y = tube.y
        box.set_roi(session, jar, 0.2, 0.2, 0.2, 0.5, later(1))
        assert tube.y == y


# --- one place, the other, and both --------------------------------------------------


def two_places(session) -> tuple[BoxTube, BoxTube]:
    return tuple(tubes.set_place(session, None, *roi, T0) for roi in drawn.ROIS)


def both(session, at: datetime, *args, **kwargs):
    return box.store_frame(session, drawn.pair_jpeg(*args, **kwargs), at)


def drawn_on_the_page(session, at: datetime) -> list[tubes.OnPhoto]:
    return tubes.on_photo(session, box.latest_frame(session), at)


class TestWhichPlaceHoldsATube:
    def learnt(self, session):
        both(session, T0, "empty", "empty")
        return two_places(session)

    def test_both_empty_both_drawn(self, session):
        first, second = self.learnt(session)
        assert [m.tube.id for m in drawn_on_the_page(session, T0)] == [first.id, second.id]

    def test_a_tube_in_the_first_place_only(self, session):
        first, _ = self.learnt(session)
        both(session, later(1), 0.3, None)
        (mark,) = drawn_on_the_page(session, later(1))
        assert mark.tube.id == first.id and mark.state == "sample"
        assert [s.tube_id for s in samples(session)] == [first.id]

    def test_a_tube_in_the_second_place_only(self, session):
        _, second = self.learnt(session)
        both(session, later(1), None, 0.3)
        (mark,) = drawn_on_the_page(session, later(1))
        assert mark.tube.id == second.id and mark.state == "sample"
        assert mark.full_y < mark.level_y < mark.zero_y
        assert [s.tube_id for s in samples(session)] == [second.id]

    def test_a_tube_in_each(self, session):
        first, second = self.learnt(session)
        both(session, later(1), 0.1, 0.6)
        one, two = drawn_on_the_page(session, later(1))
        assert (one.tube.id, two.tube.id) == (first.id, second.id)
        assert one.level_y > two.level_y   # the second has risen further up the photograph
        assert len(samples(session)) == 2

    def test_the_places_never_seen_empty_read_the_same(self, session):
        # Boxes drawn with the dough already in: no bands learnt anywhere.
        both(session, T0, None, 0.0)
        first, second = two_places(session)
        (mark,) = drawn_on_the_page(session, T0)
        assert mark.tube.id == second.id and mark.state == "sample"
        both(session, later(1), 0.0, 0.3)
        one, two = drawn_on_the_page(session, later(1))
        assert one.state == two.state == "sample"
        assert tubes.points(session, tubes.open_sample(session, second.id))[-1].pct == pytest.approx(30, abs=6)

    def test_tonights_case_one_tube_and_its_box_drawn_again(self, client, session):
        first, second = self.learnt(session)
        both(session, later(1), 0.0, 0.0)
        both(session, later(2), None, 0.0)
        both(session, later(3), None, 0.1)
        tubes.name_sample(session, second, "Market levain")
        x, y, w, h = drawn.ROIS[1]
        tubes.set_place(session, second, x - 0.004, y - 0.02, w + 0.008, h + 0.03, T0, box.latest_frame(session))
        both(session, later(4), None, 0.2)
        (mark,) = drawn_on_the_page(session, later(4))
        assert mark.tube.id == second.id and mark.label == "Market levain"
        assert mark.rise.now_pct == pytest.approx(20, abs=5)
        page = client.get("/box")
        assert "Market levain" in page.text and "Tube 1" not in page.text

    def test_a_tube_that_cannot_be_read_still_has_its_card(self, client, session):
        both(session, T0, None, 0.4, bands=False)
        _, second = two_places(session)
        (mark,) = drawn_on_the_page(session, T0)
        assert mark.tube.id == second.id and mark.state == "unmarked" and mark.zero_y is None
        page = client.get("/box")
        assert "no bands" in page.text and "Tube 2" in page.text and "Tube 1" not in page.text
        assert "bx-tube-full" not in page.text


# --- whose it is, and when it is done ------------------------------------------------


def a_bake(session, *, start=T0, stages=()):
    recipe = Recipe(name="Country loaf")
    session.add(recipe)
    session.flush()
    version = RecipeVersion(recipe_id=recipe.id, version=1, batch_flour_g=500.0)
    session.add(version)
    session.flush()
    session.add(RecipeIngredient(
        version_id=version.id, seq=0, name="bread flour", role=IngredientRole.FLOUR, baker_pct=100.0,
    ))
    for seq, (name, minutes, rise) in enumerate(stages):
        session.add(RecipeStage(version_id=version.id, seq=seq, name=name, duration_min=minutes, rise_pct=rise))
    session.commit()
    session.refresh(version)
    if stages:
        bake = bakes.start_bake(session, version)
    else:
        made, _, _ = bakeplan.build(
            session, version=version, jar=None,
            inputs=PlanInputs(total_flour_g=500.0, start_at=start), now=start, tz=TZ,
        )
        bake = followalong.start_from_plan(session, version=version, plan=made, now=start)
    session.commit()
    return bake


def step(bake, key=None, name=None):
    return next(log for log in bake.stage_logs if (key and log.step_key == key) or (name and log.name == name))


def rise_alerts(session) -> list[Alert]:
    return list(session.scalars(select(Alert).where(Alert.kind == AlertKind.RISE_READY)))


class TestWhichStepsWait:
    def test_no_tube_no_target(self, session):
        bake = a_bake(session)
        assert all(log.rise_pct is None for log in bake.stage_logs)

    def test_with_a_tube_the_levain_waits_for_the_settings_rise(self, session):
        a_tube(session)
        bake = a_bake(session)
        assert step(bake, key="levain_rise").rise_pct == 100
        assert [log.step_key for log in bake.stage_logs if log.rise_pct] == ["levain_rise"]

    def test_a_recipes_own_figure_wins_and_needs_no_tube(self, session):
        bake = a_bake(session, stages=[("Mix", 10, None), ("Bulk ferment", 240, 60), ("Final proof", 60, 90)])
        assert step(bake, name="Bulk ferment").rise_pct == 60
        assert step(bake, name="Final proof").rise_pct == 90
        assert step(bake, name="Mix").rise_pct is None

    def test_a_bulk_with_a_tube_and_no_figure_takes_the_setting(self, session):
        a_tube(session)
        bake = a_bake(session, stages=[("Mix", 10, None), ("Bulk ferment", 240, None)])
        assert step(bake, name="Bulk ferment").rise_pct == 50


class TestWhoseItIs:
    def bulk(self, session):
        a_tube(session)
        bake = a_bake(session, stages=[("Mix", 10, None), ("Bulk ferment", 240, 50), ("Shape", 10, None)])
        log = step(bake, name="Bulk ferment")
        bakes.start_stage(session, bake, log, T0)
        session.commit()
        photograph(session, T0, None)
        return bake, log

    def test_the_step_that_was_waiting_gets_it(self, session):
        bake, log = self.bulk(session)
        assert tubes.for_bake(session, bake, T0, TZ).ask is log
        photograph(session, T0 + timedelta(minutes=5), 0.0)
        (sample,) = samples(session)
        assert (sample.stage_log_id, sample.bake_id, sample.linked_by) == (log.id, bake.id, "auto")
        assert tubes.for_bake(session, bake, T0 + timedelta(minutes=6), TZ).ask is None

    def test_a_step_started_after_the_sample_went_in_still_gets_it(self, session):
        a_tube(session)
        bake = a_bake(session, stages=[("Bulk ferment", 240, 50)])
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.0)
        assert samples(session)[0].stage_log_id is None
        bakes.start_stage(session, bake, bake.stage_logs[0], T0 + timedelta(minutes=8))
        session.commit()
        photograph(session, T0 + timedelta(minutes=10), 0.0)
        assert samples(session)[0].stage_log_id == bake.stage_logs[0].id

    def test_a_sample_from_hours_before_is_not_taken(self, session):
        a_tube(session)
        bake = a_bake(session, stages=[("Bulk ferment", 240, 50)])
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.0)
        later = T0 + timedelta(hours=3)
        bakes.start_stage(session, bake, bake.stage_logs[0], later)
        session.commit()
        photograph(session, later + timedelta(minutes=5), 0.6)
        assert samples(session)[0].stage_log_id is None
        view = tubes.for_bake(session, bake, later + timedelta(minutes=6), TZ)
        assert [s.id for s, _ in view.loose] == [samples(session)[0].id]

    def test_the_baker_can_say(self, client, session):
        a_tube(session)
        bake = a_bake(session, stages=[("Bulk ferment", 240, 50)])
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.0)
        bakes.start_stage(session, bake, bake.stage_logs[0], T0 + timedelta(hours=3))
        session.commit()
        sample = samples(session)[0]
        page = client.get(f"/bakes/{bake.id}")
        assert "is this dough" in page.text and "Take a sample" in page.text
        answer = client.post(
            f"/bakes/{bake.id}/stages/{bake.stage_logs[0].id}/sample", data={"sample_id": sample.id},
            follow_redirects=False,
        )
        assert answer.status_code == 303
        session.expire_all()
        assert samples(session)[0].linked_by == "baker"

    def test_a_later_step_reads_the_same_tube(self, session):
        a_tube(session)
        bake = a_bake(session, stages=[("Bulk ferment", 240, 50), ("Final proof", 60, 90)])
        bulk, proof = bake.stage_logs
        bakes.start_stage(session, bake, bulk, T0)
        session.commit()
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.0)
        bakes.end_stage(session, bake, bulk, T0 + timedelta(hours=2))
        bakes.start_stage(session, bake, proof, T0 + timedelta(hours=2))
        session.commit()
        assert tubes.sample_for(session, proof).stage_log_id == bulk.id


class TestDoneByTheRise:
    def running(self, session, levels, *, every=5):
        a_tube(session)
        bake = a_bake(session, stages=[("Mix", 10, None), ("Bulk ferment", 240, 50), ("Shape", 10, None)])
        log = step(bake, name="Bulk ferment")
        bakes.start_stage(session, bake, log, T0)
        session.commit()
        photograph(session, T0, None)
        at = T0
        for level in levels:
            at += timedelta(minutes=every)
            photograph(session, at, level)
        return bake, log, at

    def test_not_before_it_gets_there(self, session):
        bake, log, at = self.running(session, [0.0, 0.1, 0.3, 0.45])
        assert tubes.ready_moments(session, log) == ()
        alert_service.reconcile(session, at)
        assert rise_alerts(session) == []

    def test_one_photograph_over_is_not_enough(self, session):
        _, log, _ = self.running(session, [0.0, 0.2, 0.4, 0.56])
        assert tubes.ready_moments(session, log) == ()

    def test_the_second_one_over_is_the_moment(self, session):
        bake, log, at = self.running(session, [0.0, 0.2, 0.4, 0.56, 0.6])
        assert tubes.ready_moments(session, log) == (at,)
        result = alert_service.reconcile(session, at + timedelta(minutes=1))
        session.commit()
        (alert,) = rise_alerts(session)
        assert alert in result.fired and alert.stage_log_id == log.id
        said = alert_service.headline(alert)
        assert "Bulk ferment" in said and "risen" in said and "Shape now" in said

    def test_it_rings_once_however_long_it_stands(self, session):
        _, log, at = self.running(session, [0.0, 0.3, 0.56, 0.6, 0.7, 0.8])
        alert_service.reconcile(session, at)
        alert_service.reconcile(session, at + timedelta(minutes=1))
        session.commit()
        assert len(rise_alerts(session)) == 1

    def test_a_sample_that_stops_short_says_so(self, session):
        _, log, at = self.running(session, [0.0, 0.2, 0.35, 0.36, 0.22, 0.2])
        (moment,) = tubes.ready_moments(session, log)
        assert moment == at
        alert_service.reconcile(session, at)
        session.commit()
        assert "stopped rising" in alert_service.headline(rise_alerts(session)[0])

    def test_finishing_the_step_ends_it(self, session):
        bake, log, at = self.running(session, [0.0, 0.3, 0.56, 0.6])
        bakes.end_stage(session, bake, log, at)
        session.commit()
        assert tubes.ready_moments(session, log) == ()

    def test_the_bake_page_draws_it(self, client, session):
        bake, log, at = self.running(session, [0.0, 0.2, 0.4, 0.56, 0.6])
        view = tubes.for_bake(session, bake, at, TZ)
        (card,) = view.cards
        assert card.state == "ready" and card.chart is not None and card.rise.target == 50
        page = client.get(f"/bakes/{bake.id}")
        assert page.status_code == 200
        assert "Sample tube" in page.text and "tr-chart" in page.text


class TestASampleThatIsNobodys:
    """No bake, no step, nothing set up: dough in a tube is the asking."""

    def standing(self, session, levels, *, every=5):
        tube = a_tube(session)
        photograph(session, T0, None)
        at = T0
        for level in levels:
            at += timedelta(minutes=every)
            photograph(session, at, level)
        return tube, at

    def test_it_alerts_when_it_has_doubled(self, session):
        tube, at = self.standing(session, [0.0, 0.3, 0.7, 0.97, 1.0])
        result = alert_service.reconcile(session, at + timedelta(minutes=1))
        session.commit()
        (alert,) = rise_alerts(session)
        (sample,) = samples(session)
        assert alert in result.fired and alert.tube_sample_id == sample.id and alert.stage_log_id is None
        assert alert_service.headline(alert) == "Tube 1 — the sample has doubled"
        assert alert.url == "/box"

    def test_a_named_sample_alerts_by_its_name_until_it_is_out(self, client, session):
        tube, at = self.standing(session, [0.0, 0.5, 1.0, 1.0])
        page = client.get("/box/setup")
        assert "/box/tube/sample" in page.text
        assert client.post(
            "/box/tube/sample", data={"tube_id": str(tube.id), "label": "Wheat levain"}, follow_redirects=False,
        ).status_code == 303
        session.expire_all()
        alert_service.reconcile(session, at)
        session.commit()
        assert alert_service.headline(rise_alerts(session)[0]) == "Wheat levain — the sample has doubled"
        assert "Wheat levain" in client.get("/box").text
        photograph(session, at + timedelta(minutes=5), None)
        photograph(session, at + timedelta(minutes=10), None)
        photograph(session, at + timedelta(minutes=15), 0.0)
        assert [s.label for s in samples(session)] == ["Wheat levain", None]
        alert_service.reconcile(session, at + timedelta(minutes=16))
        session.commit()
        assert "Wheat levain" not in client.get("/box").text

    def test_not_before(self, session):
        _, at = self.standing(session, [0.0, 0.3, 0.7, 0.9])
        alert_service.reconcile(session, at)
        assert rise_alerts(session) == []

    def test_once_however_long_it_stands(self, session):
        _, at = self.standing(session, [0.0, 0.5, 1.0, 1.0, 1.0])
        for minute in range(3):
            alert_service.reconcile(session, at + timedelta(minutes=minute))
        session.commit()
        assert len(rise_alerts(session)) == 1

    def test_one_that_stops_short_says_so(self, session):
        _, at = self.standing(session, [0.0, 0.3, 0.6, 0.62, 0.45, 0.44])
        alert_service.reconcile(session, at)
        session.commit()
        assert "stopped rising" in alert_service.headline(rise_alerts(session)[0])

    def test_it_reaches_the_phone(self, session, monkeypatch):
        from zoneinfo import ZoneInfo

        from app.services import push

        _, at = self.standing(session, [0.0, 0.5, 1.0, 1.0])
        alert_service.reconcile(session, at)
        session.commit()
        message = push.message_for(rise_alerts(session)[0], temp_unit="F", tz=ZoneInfo("America/New_York"))
        assert message.title == "Tube 1 — the sample has doubled" and message.priority == "high"

    def test_the_banner_shows_it_and_takes_an_answer(self, client, session):
        _, at = self.standing(session, [0.0, 0.5, 1.0, 1.0])
        alert_service.reconcile(session, at)
        session.commit()
        page = client.get("/")
        assert "the sample has doubled" in page.text and "/jars/None" not in page.text
        (alert,) = rise_alerts(session)
        assert client.post(f"/alerts/{alert.id}/ack", data={"next": "/"}, follow_redirects=False).status_code == 303

    def test_taking_it_out_ends_the_alert(self, session):
        _, at = self.standing(session, [0.0, 0.5, 1.0, 1.0])
        alert_service.reconcile(session, at)
        photograph(session, at + timedelta(minutes=5), None)
        photograph(session, at + timedelta(minutes=10), None)
        alert_service.reconcile(session, at + timedelta(minutes=11))
        session.commit()
        assert rise_alerts(session)[0].is_acknowledged

    def test_a_bakes_sample_is_left_to_its_step(self, session):
        a_tube(session)
        bake = a_bake(session, stages=[("Mix", 10, None), ("Bulk ferment", 240, 50), ("Shape", 10, None)])
        log = step(bake, name="Bulk ferment")
        bakes.start_stage(session, bake, log, T0)
        session.commit()
        photograph(session, T0, None)
        at = T0
        for level in (0.0, 0.5, 1.0, 1.0):
            at += timedelta(minutes=5)
            photograph(session, at, level)
        alert_service.reconcile(session, at)
        session.commit()
        assert [a.tube_sample_id for a in rise_alerts(session)] == [None]


class TestANudgedTube:
    def test_out_of_sight_and_back_is_the_same_sample(self, session):
        a_tube(session)
        photograph(session, T0, None)
        for i, level in enumerate((0.0, 0.2, 0.4)):
            photograph(session, T0 + timedelta(minutes=5 * (i + 1)), level)
        photograph(session, T0 + timedelta(minutes=20), tube=False)
        photograph(session, T0 + timedelta(minutes=25), tube=False)
        assert not samples(session)[0].is_open
        photograph(session, T0 + timedelta(minutes=30), 0.5)
        (sample,) = samples(session)
        assert sample.is_open and sample.placed_at == T0 + timedelta(minutes=5)
        assert tubes.points(session, sample)[-1].pct == pytest.approx(50, abs=6)

    def test_seen_empty_in_between_it_is_a_new_one(self, session):
        a_tube(session)
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.4)
        photograph(session, T0 + timedelta(minutes=10), None)
        photograph(session, T0 + timedelta(minutes=15), None)
        photograph(session, T0 + timedelta(minutes=20), 0.4)
        assert len(samples(session)) == 2

    def test_standing_lower_it_is_a_new_one(self, session):
        a_tube(session)
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.6)
        photograph(session, T0 + timedelta(minutes=10), tube=False)
        photograph(session, T0 + timedelta(minutes=15), tube=False)
        photograph(session, T0 + timedelta(minutes=20), 0.0)
        assert len(samples(session)) == 2


class TestARefilledTube:
    """Emptied and filled again between photographs: the camera never saw
    it empty twice running, only dough that stands far lower than it did."""

    def risen(self, session, levels=(0.0, 0.2, 0.44, 0.44)):
        tube = a_tube(session)
        photograph(session, T0, None)
        at = T0
        for level in levels:
            at += timedelta(minutes=5)
            photograph(session, at, level)
        return tube, at

    def test_one_photograph_without_it_then_far_lower_is_new_dough(self, session):
        # 2026-12-30: out at 14:09, no photograph kept at 14:14, back at 14:19.
        tube, at = self.risen(session)
        tubes.name_sample(session, tube, "Wheat levain")
        photograph(session, at + timedelta(minutes=5), tube=False)
        assert samples(session)[0].is_open
        photograph(session, at + timedelta(minutes=15), -0.04)
        old, new = samples(session)
        assert old.removed_at == at + timedelta(minutes=5) and old.label == "Wheat levain"
        assert new.is_open and new.placed_at == at + timedelta(minutes=15) and new.label is None
        assert tubes.points(session, new)[0].pct == pytest.approx(0, abs=1)
        assert len(tubes.points(session, old)) == 4

    def test_no_photograph_for_a_while_then_far_lower_is_new_dough(self, session):
        _, at = self.risen(session)
        photograph(session, at + timedelta(minutes=10), 0.0)
        old, new = samples(session)
        assert old.removed_at == new.placed_at == at + timedelta(minutes=10)

    def test_dough_that_falls_from_one_photograph_to_the_next_is_the_same(self, session):
        _, at = self.risen(session, (0.0, 0.5, 0.9, 0.9))
        photograph(session, at + timedelta(minutes=5), 0.5)
        (sample,) = samples(session)
        assert sample.is_open

    def test_a_little_lower_after_a_gap_is_the_same(self, session):
        _, at = self.risen(session)
        photograph(session, at + timedelta(minutes=5), tube=False)
        photograph(session, at + timedelta(minutes=15), 0.34)
        (sample,) = samples(session)
        assert sample.is_open

    def test_the_old_doughs_alert_does_not_follow_the_new(self, session):
        tube, at = self.risen(session, (0.0, 0.5, 1.0, 1.0))
        alert_service.reconcile(session, at)
        session.commit()
        photograph(session, at + timedelta(minutes=5), tube=False)
        photograph(session, at + timedelta(minutes=15), 0.0)
        photograph(session, at + timedelta(minutes=20), 0.0)
        alert_service.reconcile(session, at + timedelta(minutes=21))
        session.commit()
        (alert,) = rise_alerts(session)
        assert alert.is_acknowledged and alert.tube_sample_id == samples(session)[0].id
        # The new dough has its own alert to give.
        at += timedelta(minutes=20)
        for level in (0.6, 1.0, 1.0):
            at += timedelta(minutes=5)
            photograph(session, at, level)
        alert_service.reconcile(session, at)
        session.commit()
        assert [a.tube_sample_id for a in rise_alerts(session) if not a.is_acknowledged] == [samples(session)[1].id]


class TestWhatItsNameAsks:
    """Nobody's sample, named: a dough is done sooner than a levain."""

    def named(self, session, label, levels):
        tube = a_tube(session)
        photograph(session, T0, None)
        at = T0
        for i, level in enumerate(levels):
            at += timedelta(minutes=5)
            photograph(session, at, level)
            if i == 0 and label:
                tubes.name_sample(session, tube, label)
        alert_service.reconcile(session, at)
        session.commit()
        return rise_alerts(session)

    def test_a_dough_alerts_at_half(self, session):
        (alert,) = self.named(session, "Rye dough", [0.0, 0.3, 0.5, 0.52])
        assert alert_service.headline(alert) == "Rye dough — the sample has risen 50%"

    def test_a_dough_not_before_half(self, session):
        assert self.named(session, "Rye dough", [0.0, 0.3, 0.4, 0.45]) == []

    @pytest.mark.parametrize("label", ["Wheat levain", "Rye starter", "Kate's", None])
    def test_a_levain_or_an_unnamed_one_waits_to_double(self, session, label):
        assert self.named(session, label, [0.0, 0.3, 0.6, 0.7]) == []

    def test_a_levain_alerts_doubled(self, session):
        (alert,) = self.named(session, "Wheat levain", [0.0, 0.5, 1.0, 1.0])
        assert alert_service.headline(alert) == "Wheat levain — the sample has doubled"

    def test_the_figures_are_the_settings(self, session):
        from app.services import settings_store

        settings_store.set_setting(session, "sample_bulk_pct", "75")
        session.commit()
        assert self.named(session, "Wheat dough", [0.0, 0.3, 0.5, 0.6]) == []
        sample = samples(session)[0]
        assert tubes.target_of(session, sample) == 75

    def test_the_box_page_counts_towards_it(self, client, session):
        self.named(session, "Rye dough", [0.0, 0.2, 0.3])
        (shown,) = tubes.on_photo(session, box.latest_frame(session), T0 + timedelta(minutes=15))
        assert shown.rise.target == 50


class TestTheClockStandsBack:
    def planned(self, session):
        a_tube(session)
        bake = a_bake(session)
        levain = step(bake, key="levain_rise")
        for log in bake.stage_logs:
            if log.seq < levain.seq:
                bakes.start_stage(session, bake, log, log.planned_start)
                bakes.end_stage(session, bake, log, log.planned_end)
        bakes.start_stage(session, bake, levain, levain.planned_start)
        session.commit()
        return bake, levain

    def end_alerts(self, session, log):
        return list(session.scalars(select(Alert).where(
            Alert.stage_log_id == log.id, Alert.kind == AlertKind.STAGE_DUE, Alert.due_at == log.planned_end,
        )))

    def test_with_no_sample_the_clock_still_rings(self, session):
        _, levain = self.planned(session)
        alert_service.reconcile(session, levain.planned_start + timedelta(minutes=10))
        assert len(self.end_alerts(session, levain)) == 1

    def test_while_a_sample_is_read_the_end_is_not_the_clocks(self, session):
        _, levain = self.planned(session)
        at = levain.planned_start
        photograph(session, at, None)
        for n in range(1, 4):
            photograph(session, at + timedelta(minutes=5 * n), 0.05 * n)
        now = at + timedelta(minutes=16)
        assert tubes.watching(session, levain, now)
        alert_service.reconcile(session, now)
        assert self.end_alerts(session, levain) == []

    def test_a_sample_gone_quiet_gives_the_end_back_to_the_clock(self, session):
        _, levain = self.planned(session)
        at = levain.planned_start
        photograph(session, at, None)
        photograph(session, at + timedelta(minutes=5), 0.0)
        alert_service.reconcile(session, at + timedelta(minutes=6))
        assert self.end_alerts(session, levain) == []
        alert_service.reconcile(session, at + timedelta(hours=1))
        assert len(self.end_alerts(session, levain)) == 1


# --- the pages ----------------------------------------------------------------------


class TestThePages:
    def test_a_tube_is_drawn_on_the_set_up_page(self, client, session):
        photograph(session, T0, None)
        x, y, w, h = drawn.ROI
        answer = client.post(
            "/box/tube", data={"tube_id": "new", "x": x, "y": y, "w": w, "h": h}, follow_redirects=False,
        )
        assert answer.status_code == 303
        (tube,) = tubes.tubes(session)
        assert tube.zero is not None   # read at once off the newest photograph
        page = client.get("/box/setup")
        assert "Tube 1" in page.text and "empty, both bands seen" in page.text

    def test_the_box_page_draws_an_empty_tube(self, client, session):
        a_tube(session)
        photograph(session, T0, None)
        page = client.get("/box")
        assert page.status_code == 200
        assert "bx-tube-full" in page.text and "Tube 1" in page.text and ">empty<" in page.text

    def test_and_a_sample_with_its_rise(self, client, session):
        a_tube(session)
        photograph(session, T0, None)
        for i, level in enumerate((0.0, 0.2, 0.5)):
            photograph(session, T0 + timedelta(minutes=5 * (i + 1)), level)
        (mark,) = tubes.on_photo(session, box.latest_frame(session), T0 + timedelta(minutes=16))
        assert mark.state == "sample" and mark.full_y < mark.level_y < mark.zero_y
        assert mark.rise.now_pct == pytest.approx(50, abs=6)
        page = client.get("/box")
        assert "bx-tube-tile" in page.text and f"{round(mark.rise.now_pct)}%" in page.text

    def test_and_taken_away_without_losing_what_it_read(self, client, session):
        tube = a_tube(session)
        photograph(session, T0, None)
        client.post("/box/tube/clear", data={"tube_id": str(tube.id)})
        session.expire_all()
        assert tubes.tubes(session) == []
        assert session.scalars(select(TubeReading)).all()

    def test_a_recipe_stage_keeps_its_sample_rise(self, client, session):
        answer = client.post("/recipes/new", data={
            "name": "Tube loaf",
            "ingredient_name": ["bread flour"], "ingredient_role": ["flour"], "ingredient_pct": ["100"],
            "ingredient_amount": [""], "ingredient_notes": [""],
            "stage_name": ["Bulk ferment", "Bake"], "stage_duration": ["240", "45"],
            "stage_temp": ["", ""], "stage_notes": ["", ""], "stage_rise": ["60", ""],
        }, follow_redirects=False)
        assert answer.status_code == 303
        stages = list(session.scalars(select(RecipeStage).order_by(RecipeStage.seq)))
        assert [s.rise_pct for s in stages] == [60, None]
        page = client.get(answer.headers["location"])
        assert "until a sample has risen 60%" in page.text

    def test_the_settings_take_the_two_rises(self, client, session):
        from app.services import settings_store

        client.post("/settings/reminders", data={"sample_bulk_pct": "75", "sample_levain_pct": "0"})
        assert settings_store.sample_bulk_pct(session) == 75
        assert settings_store.sample_levain_pct(session) == 0


class TestTheLinesAreWhereTheTubeIs:
    """1.46.0. A tube put back a little off is read by its upper band, and
    the page draws its lines there: on the real rings, not on the marks."""

    @pytest.mark.parametrize("dy", [-8, 6, 10])
    def test_a_tube_standing_off_its_marks(self, session, dy):
        a_tube(session)
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.3, dy=dy)
        (mark,) = tubes.on_photo(session, box.latest_frame(session), T0 + timedelta(minutes=6))
        assert mark.full_y == pytest.approx(drawn.FULL + dy, abs=2.5)
        assert mark.zero_y == pytest.approx(drawn.ZERO + dy, abs=2.5)
        assert mark.level_y == pytest.approx(drawn.ZERO + dy - 0.3 * (drawn.ZERO - drawn.FULL), abs=2.5)

    def test_a_reading_from_before_keeps_the_marks(self, session):
        a_tube(session)
        photograph(session, T0, None)
        photograph(session, T0 + timedelta(minutes=5), 0.3)
        for reading in session.scalars(select(TubeReading)):
            reading.zero_y = reading.full_y = None
        session.commit()
        (mark,) = tubes.on_photo(session, box.latest_frame(session), T0 + timedelta(minutes=6))
        assert mark.zero_y == pytest.approx(drawn.ZERO, abs=2.5) and mark.full_y == pytest.approx(drawn.FULL, abs=2.5)


class TestTheLevelPutRight:
    """1.46.0. The tube's line dragged to the dough's top, as a jar's is."""

    def rising(self, session, levels=(0.0, 0.0, 0.1, 0.2)):
        tube = a_tube(session)
        photograph(session, T0, None)
        for i, level in enumerate(levels):
            photograph(session, T0 + timedelta(minutes=5 * (i + 1)), level)
        return tube

    def test_the_line_can_be_dragged(self, session):
        self.rising(session)
        (mark,) = tubes.on_photo(session, box.latest_frame(session), T0 + timedelta(minutes=21))
        assert mark.can_mark and mark.level == pytest.approx(0.2, abs=0.05)
        assert mark.low < 0 < 1 < mark.high

    def test_a_mark_moves_the_level_and_the_ones_round_it(self, session):
        tube = self.rising(session)
        (sample,) = samples(session)
        before = tubes.points(session, sample)[-1].pct
        frame = box.latest_frame(session)
        tubes.mark_level(session, frame, tube, 0.5, T0 + timedelta(minutes=21))
        found = tubes.levels(session, sample)
        assert found[-1].level == pytest.approx(0.5) and found[-1].marked
        assert found[0].level == pytest.approx(0.3, abs=0.05)   # moved by as much
        # Off the same way from the start, so the rise is as it was read.
        assert tubes.points(session, sample)[-1].pct == pytest.approx(before * 1.0 / 1.3, abs=3)
        (mark,) = tubes.on_photo(session, frame, T0 + timedelta(minutes=21))
        assert mark.level == pytest.approx(0.5)
        assert mark.level_y == pytest.approx(mark.zero_y - 0.5 * (mark.zero_y - mark.full_y), abs=0.2)
        # The reader's own word is kept.
        assert session.scalars(select(TubeReading).where(TubeReading.frame_id == frame.id)).one().level < 0.3

    def test_the_rise_follows_a_mark(self, session):
        """The reader took a smear for the top from the third photograph on:
        a mark there puts the rise back."""
        tube = self.rising(session, (0.0, 0.0, 0.6, 0.6))
        (sample,) = samples(session)
        assert tubes.points(session, sample)[-1].pct > 50
        tubes.mark_level(session, box.latest_frame(session), tube, 0.05, T0 + timedelta(minutes=21))
        pcts = [p.pct for p in tubes.points(session, sample)]
        assert pcts[-1] == pytest.approx(5, abs=3) and pcts[-2] == pytest.approx(5, abs=3)
        assert pcts[0] == pytest.approx(0, abs=3)   # before the jump: not its business

    def test_the_alert_follows_a_mark(self, session):
        tube = self.rising(session, (0.0, 0.0, 0.5, 0.55))
        (sample,) = samples(session)
        assert tubes.rise_of(session, sample, 100, T0 + timedelta(minutes=21)).ready_at is None
        frame = box.latest_frame(session)
        tubes.mark_level(session, frame, tube, 1.1, T0 + timedelta(minutes=21))
        rise = tubes.rise_of(session, sample, 100, T0 + timedelta(minutes=21))
        assert rise.ready_at == frame.taken_at and rise.ready_by == "target"

    def test_marked_again_it_is_one_mark(self, session):
        tube = self.rising(session)
        frame = box.latest_frame(session)
        tubes.mark_level(session, frame, tube, 0.5, T0)
        tubes.mark_level(session, frame, tube, 0.4, T0)
        assert session.scalars(select(TubeLabel)).one().level == 0.4

    def test_a_mark_keeps_the_sample_and_its_name(self, session):
        tube = self.rising(session)
        tubes.name_sample(session, tube, "Market levain")
        tubes.mark_level(session, box.latest_frame(session), tube, 0.5, T0)
        (sample,) = samples(session)
        assert sample.is_open and sample.label == "Market levain"

    def test_only_a_tube_read_with_dough_in_it(self, session):
        tube = a_tube(session)
        photograph(session, T0, None)
        with pytest.raises(tubes.TubeError):
            tubes.mark_level(session, box.latest_frame(session), tube, 0.5, T0)
        photograph(session, T0 + timedelta(minutes=5), 0.2)
        with pytest.raises(tubes.TubeError):
            tubes.mark_level(session, box.latest_frame(session), tube, 9.0, T0)

    def test_the_page_draws_it_to_drag_and_saves_it(self, client, session):
        tube = self.rising(session)
        frame = box.latest_frame(session)
        page = client.get("/box")
        assert f'data-tube="{tube.id}"' in page.text and 'name="tube_id"' in page.text
        answer = client.post(
            "/box/tube/level", data={"frame_id": frame.id, "tube_id": str(tube.id), "jar_id": "", "level": "0.45"},
            follow_redirects=False,
        )
        assert answer.status_code == 303 and answer.headers["location"] == "/box"
        session.expire_all()
        assert session.scalars(select(TubeLabel)).one().level == 0.45
        assert client.post(
            "/box/tube/level", data={"frame_id": frame.id, "tube_id": "99", "level": "0.45"},
        ).status_code == 404
