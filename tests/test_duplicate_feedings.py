"""One submission is one feeding, and the copies already saved can be merged.

Feedings were saved twice in a real notebook (the same jar, moment and
amounts, a second or four apart). Three things answer that and all three are
held here: the Fed-it form's idempotency key, the finder and page that show
what looks saved twice, and the merge that folds a group into its first row.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.alert import Alert
from app.models.enums import PhotoOwner
from app.models.feeding import Feeding
from app.services import duplicates
from app.services import jars as jar_service
from app.services import measures
from app.services import photos as photo_service
from tests.test_jars_routes import create_jar
from tests.test_photos_service import make_image

FED_AT = datetime(2026, 3, 14, 8, 0, tzinfo=UTC)
SAVED_AT = datetime(2026, 3, 14, 8, 1, tzinfo=UTC)

FEED = {
    "starter_g": "20 g",
    "flour_g": "40 g",
    "water_g": "40 g",
    "fed_at": "2026-03-14T08:00",
}


def feedings(session) -> list[Feeding]:
    session.expire_all()
    return list(session.scalars(select(Feeding).order_by(Feeding.id)))


def key_in(html: str) -> str:
    found = re.search(r'name="idempotency_key" value="([^"]+)"', html)
    assert found, "the form carries no idempotency key"
    return found.group(1)


def post_feed(client, jar_id, *, photo=False, **fields):
    files = (
        {"photo": ("jar.jpg", make_image(), "image/jpeg")}
        if photo
        # Still multipart, as the browser sends it with no file chosen.
        else {"photo": ("", b"", "application/octet-stream")}
    )
    return client.post(
        f"/jars/{jar_id}/feed",
        data={**FEED, **fields},
        files=files,
        follow_redirects=False,
    )


def save(session, jar_id, *, saved=SAVED_AT, fed_at=FED_AT, **fields) -> Feeding:
    """A feeding row as it sits in a notebook, saved at a chosen moment."""
    values = {
        "starter_g": 20.0, "flour_g": 40.0, "water_g": 40.0,
        "flour_type": "whole rye", **fields,
    }
    feeding = Feeding(jar_id=jar_id, fed_at=fed_at, created_at=saved, **values)
    session.add(feeding)
    session.commit()
    return feeding


def ids_of(groups) -> list[tuple[int, ...]]:
    return [group.ids for group in groups]


# --- The key ----------------------------------------------------------------


class TestTheKeyOnTheForm:
    def test_the_form_carries_a_fresh_key_each_time(self, client):
        jar_id = create_jar(client, "Rye")

        first = key_in(client.get(f"/jars/{jar_id}/feed").text)
        second = key_in(client.get(f"/jars/{jar_id}/feed").text)

        assert first != second
        assert 16 <= len(first) <= 64

    def test_the_same_form_twice_is_one_feeding(self, client, session):
        jar_id = create_jar(client, "Rye")
        key = key_in(client.get(f"/jars/{jar_id}/feed").text)

        first = post_feed(client, jar_id, photo=True, idempotency_key=key)
        second = post_feed(client, jar_id, photo=True, idempotency_key=key)

        assert first.status_code == second.status_code == 303
        assert first.headers["location"] == second.headers["location"] == f"/jars/{jar_id}"
        (only,) = feedings(session)
        assert only.idempotency_key == key
        assert len(photo_service.list_for(session, PhotoOwner.FEEDING, only.id)) == 1

    def test_the_repeat_moves_nothing_a_second_time(self, client, session):
        """No second schedule move and no second round of alerts."""
        jar_id = create_jar(client, "Rye")
        post_feed(client, jar_id, fed_at="2026-03-13T08:00")
        key = key_in(client.get(f"/jars/{jar_id}/feed").text)
        late = {"fed_at": "2026-03-13T23:30", "schedule_choice": "shift"}

        post_feed(client, jar_id, idempotency_key=key, **late)
        anchor = jar_service.get_jar(session, jar_id).schedule_anchor_utc
        assert anchor is not None, "the late feed should have moved the schedule"
        alerts = session.scalars(select(Alert.id)).all()

        post_feed(client, jar_id, idempotency_key=key, **late)

        session.expire_all()
        assert len(feedings(session)) == 2
        assert jar_service.get_jar(session, jar_id).schedule_anchor_utc == anchor
        assert session.scalars(select(Alert.id)).all() == alerts

    def test_without_a_key_it_works_as_it_always_did(self, client, session):
        jar_id = create_jar(client, "Rye")

        first = post_feed(client, jar_id)
        second = post_feed(client, jar_id)

        assert first.status_code == second.status_code == 303
        saved = feedings(session)
        assert len(saved) == 2
        assert [f.idempotency_key for f in saved] == [None, None]

    def test_a_plain_urlencoded_post_without_a_key(self, client, session):
        jar_id = create_jar(client, "Rye")

        response = client.post(
            f"/jars/{jar_id}/feed", data=FEED, follow_redirects=False
        )

        assert response.status_code == 303
        assert len(feedings(session)) == 1

    def test_a_validation_error_hands_the_same_key_back(self, client, session):
        jar_id = create_jar(client, "Rye")
        key = key_in(client.get(f"/jars/{jar_id}/feed").text)

        bad = post_feed(client, jar_id, idempotency_key=key, starter_g="lots")

        assert bad.status_code == 400
        assert key_in(bad.text) == key
        assert feedings(session) == []
        # And the corrected form then saves, once.
        assert post_feed(client, jar_id, idempotency_key=key).status_code == 303
        assert post_feed(client, jar_id, idempotency_key=key).status_code == 303
        assert len(feedings(session)) == 1

    def test_an_error_page_from_a_keyless_form_gets_a_key(self, client):
        jar_id = create_jar(client, "Rye")

        bad = post_feed(client, jar_id, starter_g="lots")

        assert bad.status_code == 400
        assert key_in(bad.text)

    def test_a_spent_key_with_different_amounts_is_a_new_feeding(self, client, session):
        """Back to the old form, new numbers: that feed must not vanish."""
        jar_id = create_jar(client, "Rye")
        key = key_in(client.get(f"/jars/{jar_id}/feed").text)
        post_feed(client, jar_id, idempotency_key=key)

        again = post_feed(
            client, jar_id, idempotency_key=key,
            starter_g="10 g", fed_at="2026-03-14T20:00",
        )

        assert again.status_code == 303
        first, second = feedings(session)
        assert (first.idempotency_key, second.idempotency_key) == (key, None)
        assert second.starter_g == 10

    def test_two_arriving_together_are_still_one(self, client, session, monkeypatch):
        """The race: both look, neither finds it, the index refuses one.

        Staged by letting the other request's row land between this one's
        look and its write.
        """
        jar_id = create_jar(client, "Rye")
        key = key_in(client.get(f"/jars/{jar_id}/feed").text)
        real = jar_service.log_feeding
        raced = []

        def beaten_to_it(db, jar, **fields):
            if not raced:
                raced.append(True)
                with db.begin_nested():
                    real(db, jar, **fields)
                # What the loser of the race sees: the row is there, and its
                # own insert trips the unique index.
                try:
                    with db.begin_nested():
                        real(db, jar, **fields)
                except IntegrityError:
                    db.commit()
                    raise
            return real(db, jar, **fields)

        monkeypatch.setattr(jar_service, "log_feeding", beaten_to_it)

        response = post_feed(client, jar_id, photo=True, idempotency_key=key)

        assert raced
        assert response.status_code == 303
        assert response.headers["location"] == f"/jars/{jar_id}"
        (only,) = feedings(session)
        # The loser attaches nothing: the photo belongs to the winner's request.
        assert photo_service.list_for(session, PhotoOwner.FEEDING, only.id) == []

    def test_the_unique_index_is_what_stops_a_second_row(self, client, session):
        jar_id = create_jar(client, "Rye")
        save(session, jar_id, idempotency_key="k")

        with pytest.raises(IntegrityError):
            save(session, jar_id, idempotency_key="k")
        session.rollback()


# --- One tap, one submission (the browser's half) ---------------------------


class TestSubmitOnce:
    def test_the_script_holds_a_form_that_is_being_sent(self, client):
        script = client.get("/static/js/app.js").text

        assert 'addEventListener("submit"' in script
        assert "data-sending" in script
        # A cancelled submission is left alone, and so is a second one stopped.
        assert "event.defaultPrevented" in script
        assert "event.preventDefault()" in script
        assert "button.disabled = true" in script
        # Coming back to a page kept in memory frees its form again.
        assert '"pageshow"' in script

    def test_buttons_are_not_disabled_inside_the_submit_event(self, client):
        """A button disabled there is left out of what the form sends."""
        script = client.get("/static/js/app.js").text
        hook = script[script.index("One tap, one submission"):]
        hook = hook[: hook.index("Is it a good moment to refresh")]

        assert hook.index("setTimeout") < hook.index("button.disabled = true")

    def test_the_feed_page_loads_the_script_and_posts_a_form(self, client):
        jar_id = create_jar(client, "Rye")
        page = client.get(f"/jars/{jar_id}/feed").text

        assert "/static/js/app.js" in page
        assert re.search(r'<form[^>]*id="feed-form"[^>]*method="post"', page)
        assert 'type="submit">Log the feeding' in page


# --- Finding them -----------------------------------------------------------


class TestFinding:
    def test_nothing_in_an_empty_notebook(self, session):
        assert duplicates.find_groups(session) == []

    def test_a_pair(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=4))

        (group,) = duplicates.find_groups(session)

        assert group.ids == (a.id, b.id)
        assert group.keep.id == a.id
        assert [f.id for f in group.extras] == [b.id]
        assert group.jar.id == jar_id

    def test_three_times_is_one_group_of_three(self, client, session):
        jar_id = create_jar(client, "Rye")
        rows = [
            save(session, jar_id, saved=SAVED_AT + timedelta(seconds=n))
            for n in (0, 1, 3)
        ]

        assert ids_of(duplicates.find_groups(session)) == [tuple(r.id for r in rows)]

    def test_the_earliest_saved_leads_whatever_its_id(self, client, session):
        jar_id = create_jar(client, "Rye")
        later = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=30))
        earlier = save(session, jar_id, saved=SAVED_AT)

        (group,) = duplicates.find_groups(session)

        assert group.ids == (earlier.id, later.id)

    @pytest.mark.parametrize(
        "different",
        [
            {"starter_g": 21.0},
            {"flour_g": 41.0},
            {"water_g": 39.5},
            {"flour_type": "white rye"},
            {"flour_type": None},
            {"fed_at": FED_AT + timedelta(minutes=1)},
        ],
    )
    def test_a_feeding_that_differs_is_not_a_duplicate(self, client, session, different):
        jar_id = create_jar(client, "Rye")
        save(session, jar_id)
        save(session, jar_id, saved=SAVED_AT + timedelta(seconds=2), **different)

        assert duplicates.find_groups(session) == []

    def test_the_same_feed_in_two_jars_is_two_feeds(self, client, session):
        save(session, create_jar(client, "Rye"))
        save(session, create_jar(client, "Control"), saved=SAVED_AT + timedelta(seconds=2))

        assert duplicates.find_groups(session) == []

    def test_two_minutes_apart_is_the_edge(self, client, session):
        jar_id = create_jar(client, "Rye")
        save(session, jar_id)
        save(session, jar_id, saved=SAVED_AT + timedelta(minutes=2))

        assert len(duplicates.find_groups(session)) == 1

    def test_saved_further_apart_than_that_is_not_one(self, client, session):
        jar_id = create_jar(client, "Rye")
        save(session, jar_id)
        save(session, jar_id, saved=SAVED_AT + timedelta(minutes=2, seconds=1))

        assert duplicates.find_groups(session) == []

    def test_the_window_is_counted_from_the_first_of_a_group(self, client, session):
        """Three in a chain, 90 s apart: the third is outside the first's window."""
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=90))
        save(session, jar_id, saved=SAVED_AT + timedelta(seconds=180))

        assert ids_of(duplicates.find_groups(session)) == [(a.id, b.id)]

    def test_two_separate_groups(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=1))
        evening = FED_AT + timedelta(hours=12)
        c = save(session, jar_id, fed_at=evening, saved=evening)
        d = save(session, jar_id, fed_at=evening, saved=evening + timedelta(seconds=4))

        # Newest feed first.
        assert ids_of(duplicates.find_groups(session)) == [(c.id, d.id), (a.id, b.id)]

    def test_narrowed_to_one_jar(self, client, session):
        rye, control = create_jar(client, "Rye"), create_jar(client, "Control")
        save(session, rye)
        save(session, rye, saved=SAVED_AT + timedelta(seconds=1))

        assert len(duplicates.find_groups(session, jar_id=rye)) == 1
        assert duplicates.find_groups(session, jar_id=control) == []

    def test_group_for_wants_the_whole_group_and_nothing_else(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=1))
        c = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=2))
        other = save(session, jar_id, fed_at=FED_AT + timedelta(hours=12))

        assert duplicates.group_for(session, [c.id, a.id, b.id]).ids == (a.id, b.id, c.id)
        assert duplicates.group_for(session, [a.id, b.id]) is None
        assert duplicates.group_for(session, [a.id, other.id]) is None
        assert duplicates.group_for(session, [a.id]) is None
        assert duplicates.group_for(session, [a.id, a.id]) is None


# --- The page ---------------------------------------------------------------


class TestThePage:
    def test_it_is_not_taken_for_a_jar(self, client):
        response = client.get("/jars/duplicates")

        assert response.status_code == 200
        assert "Possible duplicate feedings" in response.text

    def test_empty(self, client):
        create_jar(client, "Rye")

        body = client.get("/jars/duplicates").text

        assert "Nothing looks saved twice." in body
        assert "/jars/duplicates/merge" not in body

    def test_a_group_is_shown_with_both_rows(self, client, session):
        jar_id = create_jar(client, "Homemade rye")
        a = save(session, jar_id, notes="smelled sharp")
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=4))
        photo_service.attach(
            session, owner_type=PhotoOwner.FEEDING, owner_id=b.id, data=make_image()
        )
        session.commit()

        body = client.get("/jars/duplicates").text

        assert "Homemade rye" in body
        assert "20 g" in body and "40 g" in body
        assert "whole rye" in body
        # 08:00 UTC on 14 March is 04:00 in New York, and saved a minute on.
        assert "04:00" in body
        assert "04:01:00" in body and "04:01:04" in body
        assert "smelled sharp" in body and "no notes" in body
        assert "1 photo" in body and "no photo" in body
        assert f'name="ids" value="{a.id},{b.id}"' in body
        assert 'action="/jars/duplicates/merge"' in body
        assert "return confirm(" in body
        assert "Nothing looks saved twice." not in body

    def test_weights_follow_the_unit_on_display(self, client, session):
        jar_id = create_jar(client, "Rye")
        save(session, jar_id, starter_g=28.35, flour_g=56.7, water_g=56.7)
        save(session, jar_id, starter_g=28.35, flour_g=56.7, water_g=56.7,
             saved=SAVED_AT + timedelta(seconds=1))
        client.post("/settings/units", data={"weight_unit": measures.US_WEIGHT})

        body = client.get("/jars/duplicates").text

        assert "1 oz" in body

    def test_the_jar_page_links_to_it_only_when_there_is_something(self, client, session):
        rye, control = create_jar(client, "Rye"), create_jar(client, "Control")
        save(session, rye)
        assert "/jars/duplicates" not in client.get(f"/jars/{rye}").text

        save(session, rye, saved=SAVED_AT + timedelta(seconds=1))

        assert "/jars/duplicates" in client.get(f"/jars/{rye}").text
        assert "/jars/duplicates" not in client.get(f"/jars/{control}").text


# --- Merging ----------------------------------------------------------------


def merge(client, *ids):
    return client.post(
        "/jars/duplicates/merge",
        data={"ids": ",".join(str(i) for i in ids)},
        follow_redirects=False,
    )


class TestMerging:
    def test_it_keeps_the_earliest_and_goes_back_to_the_page(self, client, session):
        jar_id = create_jar(client, "Rye")
        later = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=4))
        earlier = save(session, jar_id, saved=SAVED_AT)
        keep_id, gone_id = earlier.id, later.id

        response = merge(client, gone_id, keep_id)

        assert response.status_code == 303
        assert response.headers["location"] == "/jars/duplicates"
        assert [f.id for f in feedings(session)] == [keep_id]
        assert "Nothing looks saved twice." in client.get("/jars/duplicates").text

    def test_photos_move_to_the_one_that_is_kept(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=1))
        c = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=2))
        shots = [
            photo_service.attach(
                session, owner_type=PhotoOwner.FEEDING, owner_id=owner.id,
                data=make_image(),
            ).id
            for owner in (a, b, c, c)
        ]
        session.commit()
        a_id, b_id, c_id = a.id, b.id, c.id

        assert merge(client, a_id, b_id, c_id).status_code == 303

        session.expire_all()
        kept = photo_service.list_for(session, PhotoOwner.FEEDING, a_id)
        assert sorted(p.id for p in kept) == sorted(shots)
        assert photo_service.list_for(session, PhotoOwner.FEEDING, b_id) == []
        assert photo_service.list_for(session, PhotoOwner.FEEDING, c_id) == []
        # The files are still there to be served.
        assert all(client.get(p.thumb_url).status_code == 200 for p in kept)
        # And they show on the jar's timeline, under the feeding that stayed.
        assert kept[0].thumb_url in client.get(f"/jars/{jar_id}").text

    def test_notes_carry_over_when_the_kept_one_has_none(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=1), notes="very lively")

        merge(client, a.id, b.id)

        (kept,) = feedings(session)
        assert kept.notes == "very lively"

    def test_the_kept_ones_own_notes_stay(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id, notes="very lively")
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=1), notes="very lively")

        merge(client, a.id, b.id)

        (kept,) = feedings(session)
        assert kept.notes == "very lively"

    def test_a_different_note_is_added_rather_than_lost(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id, notes="very lively")
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=1), notes="used the warm tap")

        merge(client, a.id, b.id)

        (kept,) = feedings(session)
        assert kept.notes == "very lively\nused the warm tap"

    def test_a_temperature_only_the_copy_has_carries_over(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id, water_temp_c=30.0)
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=1),
                 water_temp_c=28.0, ambient_temp_c=22.0)

        merge(client, a.id, b.id)

        (kept,) = feedings(session)
        assert (kept.water_temp_c, kept.ambient_temp_c) == (30.0, 22.0)

    def test_two_feedings_that_are_not_duplicates_are_refused(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)
        b = save(session, jar_id, fed_at=FED_AT + timedelta(hours=12))

        assert merge(client, a.id, b.id).status_code == 400
        assert len(feedings(session)) == 2

    def test_part_of_a_group_is_refused(self, client, session):
        jar_id = create_jar(client, "Rye")
        rows = [
            save(session, jar_id, saved=SAVED_AT + timedelta(seconds=n)) for n in range(3)
        ]

        assert merge(client, rows[0].id, rows[1].id).status_code == 400
        assert len(feedings(session)) == 3

    def test_a_group_with_a_stranger_added_is_refused(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=1))
        stranger = save(session, jar_id, fed_at=FED_AT + timedelta(hours=12))

        assert merge(client, a.id, b.id, stranger.id).status_code == 400
        assert len(feedings(session)) == 3

    @pytest.mark.parametrize("ids", ["", "7", "abc", "1,x", "5,5"])
    def test_nonsense_is_refused(self, client, session, ids):
        jar_id = create_jar(client, "Rye")
        save(session, jar_id)

        response = client.post("/jars/duplicates/merge", data={"ids": ids})

        assert response.status_code == 400
        assert len(feedings(session)) == 1

    def test_a_feeding_that_is_not_there_is_a_404(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)

        assert merge(client, a.id, a.id + 999).status_code == 404
        assert len(feedings(session)) == 1

    def test_merging_twice_does_no_more(self, client, session):
        jar_id = create_jar(client, "Rye")
        a = save(session, jar_id)
        b = save(session, jar_id, saved=SAVED_AT + timedelta(seconds=1))
        ids = (a.id, b.id)

        assert merge(client, *ids).status_code == 303
        assert merge(client, *ids).status_code == 404
        assert len(feedings(session)) == 1
