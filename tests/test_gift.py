"""Gift loaf stickers: the link, what fits, and the tags never written to."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from urllib.parse import unquote

import pytest

from app.models.base import utcnow
from app.models.enums import JarOrigin, JarState
from app.models.ingredient import Ingredient
from app.services import bakes as bake_service
from app.services import gift, jar_ident
from app.services import jars as jar_service
from tests.test_bake_routes import seed_recipe

SITE = Path(__file__).resolve().parent.parent / "site" / "loaf" / "index.html"
BLANK = "04a1b2c3d4e5f6"


@pytest.fixture(autouse=True)
def _fresh():
    from app.services import ledbar, scale_live

    jar_ident.reader.reset()
    gift.writer.reset()
    yield
    jar_ident.reader.reset()
    gift.writer.reset()
    scale_live.hub.reset()
    ledbar.feed.reset()


def parse(link: str) -> dict:
    """What the page reads out of a link: the same steps as its script."""
    fragment = link.split("#", 1)[1]
    fields = dict(part.split("=", 1) for part in fragment.split("&"))
    flours = [
        (unquote(name), int(pct))
        for name, pct in (f.split("~") for f in fields["f"].split("."))
    ] if fields.get("f") else []
    return {"v": fields["v"], "d": fields.get("d"), "n": unquote(fields["n"]), "f": flours}


class TestTheLink:
    def test_everything_travels_after_the_hash(self):
        link = gift.loaf_link("Borodinsky", date(2026, 12, 5), [("Whole rye", 85), ("Bread flour", 15)])
        assert link.startswith(gift.PAGE + "#")
        assert parse(link) == {"v": "1", "d": "2026-12-05", "n": "Borodinsky",
                               "f": [("Whole rye", 85), ("Bread flour", 15)]}

    def test_separators_in_a_name_cannot_split_it(self):
        link = gift.loaf_link("Rye & co. ~ #2", None, [("T.65 ~ wheat", 100)])
        got = parse(link)
        assert got["n"] == "Rye & co. ~ #2" and got["f"] == [("T.65 ~ wheat", 100)]
        assert link.count("#") == 1

    def test_unicode_names(self):
        assert parse(gift.loaf_link("Бородинский", None, [("Ржаная", 100)]))["n"] == "Бородинский"

    def test_it_always_fits_an_ntag215_short_record(self):
        flours = [(f"Heritage flour number {i}", 10) for i in range(12)]
        link = gift.loaf_link("A very long loaf name " * 10, date(2026, 1, 1), flours)
        assert len(link.encode()) - len("https://") <= gift.MAX_AFTER_SCHEME
        got = parse(link)
        assert got["d"] == "2026-01-01" and got["n"]
        # The smallest shares are the ones left off.
        assert got["f"] == flours[: len(got["f"])]

    def test_nothing_personal_goes_in_it(self, session):
        jar = jar_service.create_jar(session, name="Scott's jar", origin=JarOrigin.HOMEMADE)
        recipe = seed_recipe(session)
        bake = bake_service.start_bake(session, recipe.latest_version, jar_id=jar.id)
        bake_service.finish_bake(session, bake, utcnow())
        session.commit()
        link = gift.link_for(bake)
        assert "Scott" not in link and "jar" not in link.lower()
        assert parse(link)["f"] == [("Whole rye flour", 100)]

    def test_the_sticker_line_carries_the_links_byte_sum(self):
        line = gift.sticker_line(BLANK, "https://x.io/#n=a")
        assert line == f"sticker {BLANK} https://x.io/#n=a {sum(b'https://x.io/#n=a') & 0xFF:02x}"

    def test_the_page_reads_the_same_format(self):
        page = SITE.read_text()
        assert 'params.get("n")' in page and 'split(".")' in page and 'split("~")' in page
        assert "<script src" not in page and "http" not in page.split("<script>")[1].split("</script>")[0].replace("https://github", "")


class TestWriting:
    @pytest.fixture
    def bake(self, session):
        recipe = seed_recipe(session)
        bake = bake_service.start_bake(session, recipe.latest_version)
        bake_service.finish_bake(session, bake, utcnow())
        session.commit()
        return bake

    def on_reader(self, session, uid):
        jar_ident.reader.arrived(session, uid)

    def test_waits_for_a_blank_sticker_then_sends_one_line(self, session, bake):
        gift.writer.start(bake)
        assert gift.writer.take_lines() == []
        self.on_reader(session, BLANK)
        [line] = gift.writer.take_lines()
        assert line.startswith(f"sticker {BLANK} https://")
        assert gift.writer.take_lines() == []  # once
        gift.writer.result({"type": "sticker", "uid": BLANK, "ok": True})
        assert gift.writer.job(bake.id).state == gift.DONE

    def test_a_jars_tag_is_never_written(self, session, bake):
        jar_service.create_jar(session, name="Control", origin=JarOrigin.HOMEMADE,
                               state=JarState.ACTIVE, nfc_uid=BLANK)
        session.commit()
        gift.writer.start(bake)
        self.on_reader(session, BLANK)
        assert gift.writer.take_lines() == []
        assert "Control" in gift.writer.blocker()

    def test_a_supplys_tag_is_never_written(self, session, bake):
        session.add(Ingredient(name="Bread flour", nfc_uid=BLANK))
        session.commit()
        gift.writer.start(bake)
        self.on_reader(session, BLANK)
        assert gift.writer.take_lines() == []
        assert "Bread flour" in gift.writer.blocker()

    def test_a_fob_is_never_written(self, session, bake):
        gift.writer.start(bake)
        self.on_reader(session, "deadbeef")  # four bytes: a MIFARE Classic
        assert gift.writer.take_lines() == []
        with pytest.raises(gift.Refused):
            gift.Writer.check(jar_ident.OnReader("deadbeef"))

    def test_two_blank_tags_at_once_are_not_guessed_between(self, session, bake):
        gift.writer.start(bake)
        self.on_reader(session, BLANK)
        self.on_reader(session, "04ffffffffffff")
        assert gift.writer.take_lines() == []

    def test_the_nodes_refusal_is_said_in_words(self, session, bake):
        gift.writer.start(bake)
        self.on_reader(session, BLANK)
        gift.writer.take_lines()
        gift.writer.result({"type": "sticker", "uid": BLANK, "ok": False, "why": "not_ntag215"})
        job = gift.writer.job(bake.id)
        assert job.state == gift.FAILED and "NTAG215" in job.why

    def test_no_sticker_in_time(self, session, bake):
        clock = [0.0]
        writer = gift.Writer(clock=lambda: clock[0])
        writer.start(bake)
        clock[0] += gift.WAIT_S + 1
        assert writer.take_lines() == []
        assert writer.job(bake.id).state == gift.FAILED

    def test_the_bake_page_offers_it_and_the_node_gets_it(self, client, session, bake):
        from app.services import node_lines

        page = client.get(f"/bakes/{bake.id}").text
        assert "Write gift sticker" in page and "Borodinsky" in page
        panel = client.post(f"/bakes/{bake.id}/sticker", headers={"HX-Request": "true"}).text
        assert "Hold a blank sticker" in panel
        self.on_reader(session, BLANK)
        commands = client.post("/api/sensors/scale/live", json={"state": "scanning"}).json()["commands"]
        assert any(c.startswith(f"sticker {BLANK} ") for c in commands)
        node_lines.take_live(session, {"line": {"type": "sticker", "uid": BLANK, "ok": True, "bytes": 96}})
        assert "Written and checked" in client.get(f"/bakes/{bake.id}/sticker").text
