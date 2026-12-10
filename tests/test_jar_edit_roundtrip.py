"""A jar's edit page, saved untouched, changes nothing.

The form is read here the way a browser reads it: each field's value, the
option a select has selected, the radio and checkbox that are checked. Then
it is sent back as it stands. A field the page renders with the wrong thing
chosen shows up as a column that moved.

It was the feeds-a-day select once: it never showed a jar's own 1 a day as
chosen, so saving the page to rename a jar or change its lid quietly put it
back on the app's 2 a day, and its feeds into the night.
"""

from __future__ import annotations

from html.parser import HTMLParser

import pytest

from app.models import Jar
from app.models.enums import JarOrigin, JarState
from app.services import jars as jar_service

#: Everything a person sets on the edit page.
EDITED = (
    "name",
    "origin",
    "state",
    "culture_name",
    "flour_type",
    "cap_color",
    "feeds_per_day",
    "feed_interval_room_h",
    "feed_interval_fridge_h",
    "parent_jar_id",
    "is_control",
    "notes",
)


class _Form(HTMLParser):
    """The fields of the one form posting to `action`, as a browser would
    submit them."""

    def __init__(self, action: str) -> None:
        super().__init__(convert_charrefs=True)
        self.action = action
        self.inside = False
        self.fields: list[tuple[str, str]] = []
        self._select: str | None = None
        self._first_option: str | None = None
        self._chosen = False
        self._textarea: str | None = None
        self._text = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("action") == self.action
            return
        if not self.inside:
            return
        if tag == "input":
            kind = a.get("type", "text")
            if not a.get("name") or kind in ("submit", "button"):
                return
            if kind in ("radio", "checkbox") and "checked" not in a:
                return
            self.fields.append((a["name"], a.get("value", "on" if kind == "checkbox" else "")))
        elif tag == "select":
            self._select, self._first_option, self._chosen = a["name"], None, False
        elif tag == "option" and self._select is not None:
            value = a.get("value", "")
            if self._first_option is None:
                self._first_option = value
            if "selected" in a and not self._chosen:
                self.fields.append((self._select, value))
                self._chosen = True
        elif tag == "textarea":
            self._textarea, self._text = a["name"], ""

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "select" and self._select is not None:
            # With nothing marked selected, a browser sends the first option.
            if not self._chosen:
                self.fields.append((self._select, self._first_option or ""))
            self._select = None
        elif tag == "textarea" and self._textarea is not None:
            # A browser drops the one newline straight after <textarea>.
            self.fields.append((self._textarea, self._text.removeprefix("\n")))
            self._textarea = None

    def handle_data(self, data):
        if self._textarea is not None:
            self._text += data


def _form_as_rendered(client, jar_id: int) -> list[tuple[str, str]]:
    """Each field once: this form has no field that repeats a name."""
    page = client.get(f"/jars/{jar_id}/edit")
    assert page.status_code == 200
    form = _Form(f"/jars/{jar_id}/edit")
    form.feed(page.text)
    assert form.fields, "no edit form found"
    names = [name for name, _ in form.fields]
    assert len(names) == len(set(names)), names
    return form.fields


def _stored(session, jar_id: int) -> dict:
    session.expire_all()
    jar = session.get(Jar, jar_id)
    return {column: getattr(jar, column) for column in EDITED}


@pytest.fixture
def jars(session):
    """A plain jar on the app's own rhythm, and one with every field set
    away from its default, split from the first."""
    mother = jar_service.create_jar(
        session, name="Rye DIY", origin=JarOrigin.HOMEMADE, flour_type="whole rye"
    )
    session.flush()
    child = jar_service.create_jar(
        session,
        name="Old Rye",
        origin=JarOrigin.PURCHASED,
        state=JarState.FRIDGE,
        culture_name="Soviet rye",
        flour_type="whole rye",
        cap_color="#2f6b3a",
        feeds_per_day=1,
        feed_interval_room_h=10,
        feed_interval_fridge_h=120,
        parent_jar_id=mother.id,
        is_control=True,
        notes="Amazon bought.\nSecond line & <angle>",
    )
    session.commit()
    return mother.id, child.id


@pytest.mark.parametrize("which", [0, 1], ids=["defaults", "everything-set"])
def test_saving_the_edit_page_untouched_changes_nothing(client, session, jars, which):
    jar_id = jars[which]
    before = _stored(session, jar_id)

    response = client.post(
        f"/jars/{jar_id}/edit", data=dict(_form_as_rendered(client, jar_id)), follow_redirects=False
    )
    assert response.status_code == 303, response.text

    assert _stored(session, jar_id) == before


@pytest.mark.parametrize("per_day", [1, 2, None])
def test_the_edit_page_shows_the_jars_own_feeds_a_day(client, session, jars, per_day):
    jar = session.get(Jar, jars[0])
    jar.feeds_per_day = per_day
    session.commit()

    sent = dict(_form_as_rendered(client, jar.id))

    assert sent["feeds_per_day"] == ("" if per_day is None else str(per_day))


def test_renaming_a_jar_on_one_a_day_keeps_it_on_one_a_day(client, session, jars):
    """What happened: a jar on 1 a day, saved for its name, went to 2."""
    jar_id = jars[1]
    fields = [
        (name, "Old Rye (Soviet)" if name == "name" else value)
        for name, value in _form_as_rendered(client, jar_id)
    ]
    client.post(f"/jars/{jar_id}/edit", data=dict(fields), follow_redirects=False)

    after = _stored(session, jar_id)
    assert after["name"] == "Old Rye (Soviet)"
    assert after["feeds_per_day"] == 1
    assert after["parent_jar_id"] == jars[0]
