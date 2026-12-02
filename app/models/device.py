"""A phone that has been paired with this notebook, and the tokens that pair.

The notebook has no login. A phone is let in through the network listener
(`app/lan.py`) because it holds a cookie that was handed to it once, by a
person standing at the notebook who showed it a QR code. Only the SHA-256
of the cookie is kept (`Device.cookie_sha256`), and only the SHA-256 of a
pairing token (`PairToken.token_sha256`), so a copy of the database is not
a way in. Neither table goes into an export: a pairing is this machine's,
not the notebook's. See `app/services/devices.py`.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column
from app.models.types import UtcDateTime

NAME_MAX = 40


class Device(Base):
    __tablename__ = "device"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: What its owner called it: "Scott's iPhone".
    name: Mapped[str] = mapped_column(String(NAME_MAX), nullable=False)
    #: SHA-256 of the cookie, in hex. Null once revoked: nothing matches it.
    cookie_sha256: Mapped[str | None] = mapped_column(String(64), index=True, unique=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at: Mapped[datetime] = created_at_column()


class PairToken(Base):
    """One showing of the pairing QR code: good once, for five minutes."""

    __tablename__ = "pair_token"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True, unique=True)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at: Mapped[datetime] = created_at_column()
