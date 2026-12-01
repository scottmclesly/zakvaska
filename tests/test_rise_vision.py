"""The rise reader, marked against drawn jars whose levels are known."""

from __future__ import annotations

import pytest

from app.services import rise_vision
from tests.synth_jars import Jar, frame

#: How close a reading has to be, as a share of the jar's height. On a jar
#: 150 mm tall inside, two percent is 3 mm.
CLOSE = 0.02


def read(jar: Jar, **kwargs) -> rise_vision.Level | None:
    made = frame([jar], **kwargs)
    return rise_vision.read_level(made.image, made.rois[0])


class TestACleanJar:
    @pytest.mark.parametrize("level", [0.12, 0.2, 0.33, 0.5, 0.67, 0.8, 0.92])
    def test_the_level_is_found(self, level):
        got = read(Jar(level))
        assert got is not None and abs(got.level - level) <= CLOSE
        assert got.confidence > 0.6 and got.band is None

    def test_an_empty_jar_reads_zero(self):
        got = read(Jar(0.0))
        assert got is not None and got.level <= 0.01

    def test_a_jar_full_to_the_rim_reads_full(self):
        got = read(Jar(1.0))
        assert got is not None and got.level >= 0.98

    def test_the_light_being_off_reads_nothing(self):
        assert read(Jar(0.5), lit=False) is None

    def test_a_box_off_the_edge_of_the_picture_reads_nothing(self):
        made = frame([Jar(0.5)])
        assert rise_vision.read_level(made.image, (0.99, 0.2, 0.0005, 0.5)) is None

    def test_it_does_not_depend_on_the_frames_size(self):
        for size in ((640, 480), (1600, 1200), (2592, 1944)):
            got = read(Jar(0.44), size=size)
            assert abs(got.level - 0.44) <= CLOSE, size

    def test_each_jar_in_a_frame_of_three_is_read_on_its_own(self):
        made = frame([Jar(0.25), Jar(0.6), Jar(0.4)])
        levels = [rise_vision.read_level(made.image, roi).level for roi in made.rois]
        assert [abs(a - b) <= CLOSE for a, b in zip(levels, (0.25, 0.6, 0.4), strict=True)] == [True] * 3


class TestSmearedWalls:
    @pytest.mark.parametrize("level", [0.2, 0.4, 0.6])
    @pytest.mark.parametrize("smear", [0.4, 0.8, 1.0])
    @pytest.mark.parametrize("seed", [1, 2, 3])
    def test_residue_on_the_glass_is_not_starter(self, level, smear, seed):
        got = read(Jar(level, smear=smear), seed=seed)
        assert got is not None and abs(got.level - level) <= 0.03, got

    def test_a_smeared_jar_is_read_with_less_confidence_than_a_clean_one(self):
        clean = read(Jar(0.4))
        dirty = read(Jar(0.4, smear=1.0, condensation=0.8))
        assert dirty.confidence <= clean.confidence


class TestCondensation:
    @pytest.mark.parametrize("level", [0.2, 0.45, 0.7])
    @pytest.mark.parametrize("fog", [0.4, 0.8, 1.0])
    @pytest.mark.parametrize("seed", [1, 2])
    def test_fog_and_beads_above_the_starter_do_not_move_the_level(self, level, fog, seed):
        got = read(Jar(level, condensation=fog), seed=seed)
        assert got is not None and abs(got.level - level) <= 0.03, got

    def test_all_three_troubles_at_once(self):
        for seed in range(1, 6):
            got = read(Jar(0.38, band=0.3, smear=0.8, condensation=0.8), seed=seed)
            assert got is not None and abs(got.level - 0.38) <= 0.035, (seed, got)


class TestTheFeedingBand:
    def test_a_band_above_the_starter_is_seen_and_is_not_starter(self):
        got = read(Jar(0.3, band=0.55))
        assert abs(got.level - 0.3) <= CLOSE
        assert got.band is not None and abs(got.band - 0.55) <= 0.03

    def test_a_band_the_starter_has_risen_past_is_simply_hidden(self):
        got = read(Jar(0.7, band=0.3))
        assert abs(got.level - 0.7) <= CLOSE

    def test_a_band_sitting_on_the_starter_does_not_add_its_thickness(self):
        """Just after a feed the band is at the level. Read naively, the
        baseline comes out a band's thickness too high and every rise after
        it too small."""
        for level in (0.25, 0.4, 0.55):
            # the band's lower edge is on the starter
            got = read(Jar(level, band=level + 0.015))
            assert got is not None and abs(got.level - level) <= 0.025, (level, got)
            assert got.band is not None

    def test_a_starter_climbing_out_over_its_band_reads_without_a_step(self):
        """The band is put at the starter's top, so the first hours of a rise
        are spent inside it and then just over it. The reading through that
        stretch has to follow the starter. While the edge is behind the
        band nothing can see it, so the most it may be out is half a band;
        read at the band's lower edge instead, it was a whole one."""
        levels = [0.30 + 0.005 * i for i in range(13)]  # 0.30 .. 0.36, band 0.285 .. 0.315
        got = [read(Jar(level, band=0.30)).level for level in levels]
        assert all(abs(g - level) <= 0.025 for g, level in zip(got, levels)), got
        assert max(b - a for a, b in zip(got, got[1:])) <= 0.04, got

    def test_a_band_just_clear_of_the_starter(self):
        got = read(Jar(0.4, band=0.47))
        assert abs(got.level - 0.4) <= 0.025


class TestBubbles:
    def test_holes_in_the_starter_do_not_cut_the_column_short(self):
        for seed in range(1, 8):
            got = read(Jar(0.6, bubbles=60), seed=seed)
            assert abs(got.level - 0.6) <= CLOSE, seed


class TestARise:
    def test_a_starter_doubling_reads_as_about_a_hundred_percent(self):
        baseline = read(Jar(0.3, band=0.315)).level
        peak = read(Jar(0.6, band=0.315, smear=0.3)).level
        rise = rise_vision.rise_percent(peak, baseline)
        assert 88 <= rise <= 112

    def test_the_curve_goes_up_and_comes_down(self):
        levels = [0.3, 0.33, 0.4, 0.5, 0.6, 0.64, 0.6, 0.52]
        baseline = read(Jar(levels[0])).level
        seen = [rise_vision.rise_percent(read(Jar(lv, smear=0.5 if i > 5 else 0.0), seed=i + 1).level, baseline)
                for i, lv in enumerate(levels)]
        assert seen == sorted(seen[:6]) + seen[6:]            # up for six frames
        assert seen[6] < seen[5] and seen[7] < seen[6]        # then falling
        assert abs(seen[5] - (0.64 / 0.3 - 1) * 100) <= 12

    def test_no_baseline_no_percentage(self):
        assert rise_vision.rise_percent(0.5, 0.0) is None
        assert rise_vision.rise_percent(0.3, 0.3) == 0.0
