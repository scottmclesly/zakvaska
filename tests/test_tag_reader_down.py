"""A tag request never ends in silence (1.25.2).

On 2026-12-22 the counter node's reader stopped answering. The jar's tag
"stopped reading"; the tag was removed from the jar to give it again; and
"Give this tag to Wheat DIY" then sat greyed under a spinning cursor for
good, because it waits for a tag and none could come. Nothing said so where
it was looked for. These hold the app's half of that: removal, giving
again, and a reader that stops answering, each ending in words.
docs/feed-flow.md, rows C15 and T1 to T8.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.models import Jar
from app.models.enums import JarOrigin
from app.services import jar_ident, node_lines, station
from app.services import jars as jar_service
from tests import fake_node
from tests.fake_node import FakeNode
from tests.test_station_routes import EMPTY, Counter, _fresh_station, counter, jar  # noqa: F401

TAG = "04aa11bb22cc33"
OTHER = "0bc9c475"
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def down(monkeypatch):
    """The node says its reader is not answering."""
    monkeypatch.setattr(node_lines.registry, "reader_down", lambda: True)


def tag_on_reader(client, uid: str = TAG) -> None:
    assert client.post("/api/sensors/tag", json={"uid": uid}).status_code == 200


def give(client, jar, **data):  # noqa: F811
    return client.post(f"/jars/{jar.id}/station/tag", data=data, follow_redirects=False)


class TestAReaderThatStopsAnswering:
    def test_the_nodes_word_reaches_every_page_that_waits_for_a_tag(self, client, session, monkeypatch, jar):  # noqa: F811
        """T1: `nfc absent` from the node, and home, the picker's state and
        the jar's tag section all say the reader is not answering."""
        fake_node.setup(monkeypatch)
        board = FakeNode()
        fake_node.pair(session, board)
        board.post(client, '{"type":"nfc","state":"ready","fw":"1.6","ts":1}')
        assert "reader-down" not in client.get("/").text
        board.post(client, '{"type":"tag","uid":"%s","ts":2}' % TAG)
        assert client.get("/api/station/state").json()["tag"]["uid"] == TAG

        board.post(client, '{"type":"nfc","state":"absent","err":4,"sda":1,"scl":1,"probe":2,"tap":2,"ts":3}')

        state = client.get("/api/station/state").json()
        assert state["reader_down"] is True
        assert state["tag"] is None and state["tags"] == []  # the tag it held is not believed any more
        home = client.get("/").text
        assert 'id="reader-down"' in home and "tag reader is not answering" in home
        # and it clears by itself when the reader answers again
        board.post(client, '{"type":"nfc","state":"ready","fw":"1.6","ts":4}')
        assert client.get("/api/station/state").json()["reader_down"] is False
        assert "reader-down" not in client.get("/").text

    def test_t2_giving_a_tag_with_the_reader_down_says_so_and_changes_nothing(self, client, session, jar, down):  # noqa: F811
        answer = give(client, jar, back="edit")
        assert answer.status_code == 303
        assert answer.headers["location"] == f"/jars/{jar.id}/edit?tag=down#tag-error"
        page = client.get(f"/jars/{jar.id}/edit?tag=down").text
        assert 'role="alert" id="tag-error"' in page
        assert "tag reader is not answering" in page and "Unplug the counter node" in page
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid is None

    def test_t2_the_new_tag_page_says_so_too(self, client, jar, down):  # noqa: F811
        answer = client.post("/station/tag", data={"kind": "jar", "target": jar.id}, follow_redirects=False)
        assert answer.status_code == 303 and answer.headers["location"] == "/station/tag?tag=down"
        assert "tag reader is not answering" in client.get("/station/tag?tag=down").text

    def test_c15_a_jar_on_the_scale_is_told_why_no_tag_reads(self, client, session, counter, jar, down):  # noqa: F811
        """C15: with the reader down, "no tag was read" would be true and
        useless. The line says the reader is not answering and to pick by hand."""
        counter.scale.put(EMPTY + 333.0)
        counter.run(station.NO_TAG_S + 2.0)
        waiting = client.get("/api/station/state").json()["waiting"]
        assert waiting["reason"] == "reader_down"
        assert "not answering" in waiting["text"] and "by hand" in waiting["text"]
        assert station.current() is None

    def test_c14_with_the_reader_answering_it_is_still_no_tag(self, client, session, counter, jar):  # noqa: F811
        counter.scale.put(EMPTY + 333.0)
        counter.run(station.NO_TAG_S + 2.0)
        assert client.get("/api/station/state").json()["waiting"]["reason"] == "no_tag"

    def test_a_tag_last_heard_long_ago_is_not_given(self, client, session, jar, monkeypatch):  # noqa: F811
        """T3: the node went quiet with a tag on it. Twelve seconds on, that
        tag is not on the reader as far as anyone can say, and is not given."""
        clock = [100.0]
        monkeypatch.setattr(jar_ident.reader, "_clock", lambda: clock[0])
        tag_on_reader(client)
        clock[0] += jar_ident.TAG_STALE_S + 1
        answer = give(client, jar)
        assert answer.headers["location"].endswith("?tag=none#tag-error")
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid is None


class TestRemovingATagAndGivingItAgain:
    def test_t4_removed_then_given_again_from_the_reader(self, client, session, jar):  # noqa: F811
        tag_on_reader(client)
        assert give(client, jar).headers["location"] == f"/jars/{jar.id}/station"
        give(client, jar, remove="on")
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid is None
        # the reader still holds it, now as a tag that marks nothing
        assert client.get("/api/station/state").json()["tag"] == {
            "uid": TAG, "kind": None, "jar_id": None, "jar": None, "ingredient_id": None, "ingredient": None,
        }
        assert give(client, jar).headers["location"] == f"/jars/{jar.id}/station"
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid == TAG
        assert client.get("/api/station/state").json()["tag"]["jar"] == jar.name

    def test_t5_removed_with_the_reader_down_it_can_be_put_back_without_it(self, client, session, jar, down):  # noqa: F811
        """What happened on 2026-12-23, and the way out there was not."""
        jar.nfc_uid = TAG
        session.commit()
        assert "Put back the tag" not in client.get(f"/jars/{jar.id}/edit").text
        give(client, jar, remove="on", back="edit")
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid is None

        page = client.get(f"/jars/{jar.id}/edit").text
        assert f"Put back the tag it had ({TAG})" in page
        answer = give(client, jar, restore="on", back="edit")
        assert answer.headers["location"] == f"/jars/{jar.id}/edit"
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid == TAG
        assert "Put back the tag" not in client.get(f"/jars/{jar.id}/edit").text

    def test_t6_a_removed_tag_given_to_another_jar_is_not_put_back(self, client, session, jar):  # noqa: F811
        other = jar_service.create_jar(session, name="Rye DIY", origin=JarOrigin.HOMEMADE)
        jar.nfc_uid = TAG
        session.commit()
        give(client, jar, remove="on")
        tag_on_reader(client)
        give(client, other)
        assert "Put back the tag" not in client.get(f"/jars/{jar.id}/station").text
        answer = give(client, jar, restore="on")
        assert answer.headers["location"] == f"/jars/{jar.id}/station?tag=taken#tag-error"
        assert "given to something else" in client.get(f"/jars/{jar.id}/station?tag=taken").text
        session.expire_all()
        assert session.get(Jar, other.id).nfc_uid == TAG and session.get(Jar, jar.id).nfc_uid is None

    def test_t6_nothing_removed_nothing_to_put_back(self, client, session, jar):  # noqa: F811
        answer = give(client, jar, restore="on")
        assert answer.headers["location"].endswith("?tag=gone#tag-error")
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid is None

    def test_t4_another_jars_tag_moves_and_the_first_jar_can_have_a_new_one(self, client, session, jar):  # noqa: F811
        other = jar_service.create_jar(session, name="Rye DIY", origin=JarOrigin.HOMEMADE)
        other.nfc_uid = OTHER
        jar.nfc_uid = TAG
        session.commit()
        tag_on_reader(client, OTHER)
        give(client, jar)
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid == OTHER and session.get(Jar, other.id).nfc_uid is None
        # the tag the jar had before is free again, and is nobody's
        assert jar_ident.jar_with_tag(session, TAG) is None


class TestThePageNeverWaitsWithoutSayingWhy:
    """T7 and T8 are the browser's: held here by what the page is sent."""

    def test_t7_a_button_that_waits_is_not_drawn_busy(self):
        css = (ROOT / "app/static/css/app.css").read_text()
        assert ".btn:disabled { opacity: 0.55; cursor: not-allowed; }" in css
        assert "form[data-sending] .btn:disabled { cursor: progress; }" in css

    def test_t7_every_tag_form_says_how_long_its_answer_may_take(self, client, session, jar):  # noqa: F811
        jar.nfc_uid = TAG
        session.commit()
        for url in (f"/jars/{jar.id}/edit", f"/jars/{jar.id}/station"):
            page = client.get(url).text
            forms = page.count(f'action="/jars/{jar.id}/station/tag"')
            assert forms == 2 and page.count('data-answer-within="10"') == forms
        js = (ROOT / "app/static/js/app.js").read_text()
        assert "data-answer-within" in js and "Zakvaska did not answer" in js

    def test_t8_the_page_says_when_it_has_lost_touch_or_the_reader_is_down(self, client):
        js = (ROOT / "app/static/js/station.js").read_text()
        assert "lost touch with Zakvaska" in js and "lostTouch || !tag || mine" in js
        assert "data-reader-note" in client.get("/station").text


class TestTheLogKeepsItWithoutShoutingIt:
    def test_an_absent_reader_is_logged_once_not_every_minute(self, client, session, monkeypatch, caplog):
        fake_node.setup(monkeypatch)
        board = FakeNode()
        fake_node.pair(session, board)
        line = '{"type":"nfc","state":"absent","up_s":%d,"lost":%d,"err":4,"sda":1,"scl":1,"probe":2,"tap":2,"cuts":%d,"ts":%d}'
        with caplog.at_level("INFO", logger="zakvaska.nodes"):
            for i in range(5):
                board.post(client, line % (60 * i, 6 * i, i, i))
        records = [r for r in caplog.records if r.name == "zakvaska.nodes"]
        assert len(records) == 1 and records[0].levelname == "WARNING"
        said = records[0].getMessage()
        assert "reader's address 2" in said and "tap tag addresses answering 2" in said and "power cuts 0" in said
