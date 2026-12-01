"""The kitchen scale: taking down what it says, and saying the latest.

A counter node reads the scale over BLE and a bridge posts each event here
(`POST /api/sensors/scale`). Nothing in the notebook acts on a reading yet;
it is written down and the newest one is shown.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.base import utcnow
from app.models.scale_event import KINDS, TARE, WEIGHT, ScaleEvent

#: Past this the number is a fault, not a weight: a kitchen scale tops out
#: at a few kilograms.
MAX_GRAMS = 20000.0
MAX_DEVICE_LEN = 64
#: SQLite's integer. A boot counter in milliseconds is nowhere near it.
_MAX_TS = 2**63 - 1


class ScaleError(ValueError):
    """The event is not one this endpoint takes."""


def _is_number(value: Any) -> bool:
    # bool is an int in Python, and `true` is not a weight.
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def record(
    session: Session, payload: Any, *, now: datetime | None = None
) -> ScaleEvent:
    """Check one posted event and write it down. Raises ScaleError."""
    if not isinstance(payload, dict):
        raise ScaleError("The body must be one JSON object.")

    kind = payload.get("type")
    if kind not in KINDS:
        raise ScaleError('"type" must be "weight" or "tare".')

    grams: float | None = None
    stable = True
    if kind == WEIGHT:
        raw = payload.get("g")
        if not _is_number(raw):
            raise ScaleError('A weight needs "g": a number of grams.')
        # Before float(): an integer can be too long to become one.
        if not -MAX_GRAMS <= raw <= MAX_GRAMS:  # false for NaN too
            raise ScaleError(
                f'"g" must be a finite weight within {MAX_GRAMS:.0f} g of zero.'
            )
        grams = float(raw)
        stable = payload.get("stable", True)
        if not isinstance(stable, bool):
            raise ScaleError('"stable" must be true or false.')

    ts = payload.get("ts")
    if ts is not None and (
        not isinstance(ts, int) or isinstance(ts, bool) or not 0 <= ts <= _MAX_TS
    ):
        raise ScaleError('"ts" must be a whole number of milliseconds.')

    device = payload.get("device")
    if device is not None:
        if not isinstance(device, str) or len(device) > MAX_DEVICE_LEN:
            raise ScaleError(
                f'"device" must be text of at most {MAX_DEVICE_LEN} characters.'
            )
        device = device.strip() or None

    event = ScaleEvent(
        kind=kind,
        grams=grams,
        stable=stable,
        device=device,
        device_ts_ms=ts,
        received_at=now or utcnow(),
    )
    session.add(event)
    session.commit()
    return event


def _newest(session: Session, kind: str) -> ScaleEvent | None:
    return session.scalars(
        select(ScaleEvent)
        .where(ScaleEvent.kind == kind)
        .order_by(ScaleEvent.received_at.desc(), ScaleEvent.id.desc())
        .limit(1)
    ).first()


def latest_weight(session: Session) -> ScaleEvent | None:
    """The newest weight the scale reported, or None before the first."""
    return _newest(session, WEIGHT)


def latest_tare(session: Session) -> ScaleEvent | None:
    return _newest(session, TARE)


def latest_json(session: Session, now: datetime) -> dict[str, Any]:
    """What `GET /api/sensors/scale/latest` answers."""
    weight = latest_weight(session)
    tare = latest_tare(session)
    return {
        "latest": weight
        and {
            "g": weight.grams,
            "stable": weight.stable,
            "received_at": weight.received_at.isoformat(),
            "age_s": max(0.0, round((now - weight.received_at).total_seconds(), 1)),
        },
        "last_tare_at": tare.received_at.isoformat() if tare else None,
    }
