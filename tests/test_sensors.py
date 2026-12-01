"""The kitchen scale's ingest: POST /api/sensors/scale and what reads it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import ScaleEvent
from app.models.base import utcnow
from app.services import measures
from app.services import scale as scale_service

URL = "/api/sensors/scale"


class TestPosting:
    def test_a_weight_is_written_down(self, client, session):
        before = utcnow()
        response = client.post(
            URL,
            json={
                "type": "weight", "g": 518.0, "stable": True,
                "ts": 123456, "device": "counter-1",
            },
        )

        assert response.status_code == 201
        event = session.scalars(select(ScaleEvent)).one()
        assert response.json() == {"ok": True, "id": event.id}
        assert event.kind == "weight"
        assert event.grams == 518.0
        assert event.stable is True
        assert event.device == "counter-1"
        assert event.device_ts_ms == 123456
        # The server's clock, in UTC: the node's `ts` is not a time of day.
        assert event.received_at.tzinfo is not None
        assert before <= event.received_at <= utcnow()

    def test_stable_defaults_to_true_and_the_rest_is_optional(self, client, session):
        assert client.post(URL, json={"type": "weight", "g": 12}).status_code == 201

        event = session.scalars(select(ScaleEvent)).one()
        assert (event.grams, event.stable) == (12.0, True)
        assert event.device is None and event.device_ts_ms is None

    def test_an_unsettled_and_a_negative_weight_are_both_real(self, client, session):
        response = client.post(
            URL, json={"type": "weight", "g": -42.5, "stable": False}
        )

        assert response.status_code == 201
        event = session.scalars(select(ScaleEvent)).one()
        assert (event.grams, event.stable) == (-42.5, False)

    def test_a_tare_is_written_down(self, client, session):
        response = client.post(URL, json={"type": "tare", "ts": 99})

        assert response.status_code == 201
        event = session.scalars(select(ScaleEvent)).one()
        assert response.json() == {"ok": True, "id": event.id}
        assert event.kind == "tare"
        assert event.grams is None
        assert event.device_ts_ms == 99


class TestRefusing:
    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"type": "temperature", "c": 21},
            {"g": 100},
            {"type": "weight"},
            {"type": "weight", "g": None},
            {"type": "weight", "g": "518"},
            {"type": "weight", "g": True},
            {"type": "weight", "g": 20000.5},
            {"type": "weight", "g": -20001},
            {"type": "weight", "g": 10**400},
            {"type": "weight", "g": 5, "stable": "yes"},
            {"type": "weight", "g": 5, "ts": "soon"},
            {"type": "weight", "g": 5, "ts": 1.5},
            {"type": "weight", "g": 5, "ts": -1},
            {"type": "tare", "device": "x" * 65},
            {"type": "tare", "device": 7},
            [],
            "weight",
        ],
    )
    def test_what_is_not_an_event_is_a_422(self, client, session, body):
        assert client.post(URL, json=body).status_code == 422
        assert session.scalars(select(ScaleEvent)).all() == []

    @pytest.mark.parametrize("g", ["NaN", "Infinity", "-Infinity"])
    def test_a_weight_that_is_not_finite_is_a_422(self, client, session, g):
        response = client.post(
            URL,
            content='{"type": "weight", "g": %s}' % g,
            headers={"content-type": "application/json"},
        )

        assert response.status_code == 422
        assert session.scalars(select(ScaleEvent)).all() == []

    def test_a_body_that_is_not_json_is_a_422(self, client):
        response = client.post(
            URL, content="{nope", headers={"content-type": "application/json"}
        )

        assert response.status_code == 422

    def test_the_limit_itself_is_allowed(self, client):
        assert client.post(URL, json={"type": "weight", "g": 20000}).status_code == 201


class TestLatest:
    def test_nothing_yet(self, client):
        response = client.get(f"{URL}/latest")

        assert response.status_code == 200
        assert response.json() == {"latest": None, "last_tare_at": None}

    def test_a_tare_alone_is_not_a_reading(self, client):
        client.post(URL, json={"type": "tare"})

        body = client.get(f"{URL}/latest").json()
        assert body["latest"] is None
        assert body["last_tare_at"] is not None

    def test_the_newest_weight_and_the_newest_tare(self, client, session):
        start = utcnow() - timedelta(minutes=10)
        for minutes, payload in enumerate(
            [
                {"type": "weight", "g": 100},
                {"type": "tare"},
                {"type": "weight", "g": 518.0, "stable": False},
                {"type": "tare"},
            ]
        ):
            scale_service.record(
                session, payload, now=start + timedelta(minutes=minutes)
            )

        body = client.get(f"{URL}/latest").json()

        latest = body["latest"]
        assert latest["g"] == 518.0
        assert latest["stable"] is False
        received = datetime.fromisoformat(latest["received_at"])
        assert received == start + timedelta(minutes=2)
        assert received.utcoffset() == timedelta(0)
        assert 8 * 60 <= latest["age_s"] < 8 * 60 + 30
        assert datetime.fromisoformat(body["last_tare_at"]) == start + timedelta(
            minutes=3
        )

    def test_the_time_is_stored_in_utc(self, session):
        local = datetime(2026, 3, 15, 8, 0, tzinfo=timezone_minus_four())
        event = scale_service.record(session, {"type": "tare"}, now=local)
        session.expire_all()

        again = session.get(ScaleEvent, event.id)
        assert again.received_at == datetime(2026, 3, 15, 12, 0, tzinfo=UTC)
        assert again.received_at.utcoffset() == timedelta(0)


def timezone_minus_four():
    from datetime import timezone

    return timezone(timedelta(hours=-4))


class TestHomeLine:
    def test_no_line_before_the_first_reading(self, client):
        assert "Scale:" not in client.get("/").text

    def test_a_tare_alone_draws_no_line(self, client):
        client.post(URL, json={"type": "tare"})

        assert "Scale:" not in client.get("/").text

    def test_the_line_appears_with_a_reading(self, client, session):
        scale_service.record(
            session,
            {"type": "weight", "g": 518.0},
            now=utcnow() - timedelta(minutes=2, seconds=5),
        )

        page = client.get("/").text

        assert 'id="scale-latest"' in page
        assert "Scale: 518 g · 2m ago" in page

    def test_the_line_follows_the_weight_setting(self, client, session):
        client.post(URL, json={"type": "weight", "g": 453.6})
        assert "Scale: 453.6 g" in client.get("/").text
        client.post(
            "/settings/units",
            data={"weight_unit": measures.US_WEIGHT, "temp_unit": "F"},
        )

        assert "Scale: 1 lb" in client.get("/").text
