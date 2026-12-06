"""A bake's photo, published for the page its gift stickers open.

One row per photo that has been published: which bake and photo it was, and
the unguessable name it went up under (`<name>.jpg` beside the loaf page).
A sticker written again for the same photo reuses the name, so it is
uploaded once. The rows are what a later "take it down" would work from.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow
from app.models.types import UtcDateTime


class GiftPhoto(Base):
    __tablename__ = "gift_photo"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bake_id: Mapped[int] = mapped_column(ForeignKey("bake.id"), nullable=False, index=True)
    photo_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    # Letters, digits, "-" and "_", as secrets.token_urlsafe makes them.
    name: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    published_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, default=utcnow)
