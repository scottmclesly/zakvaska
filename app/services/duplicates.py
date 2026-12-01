"""Feedings that look as if one submission was saved more than once.

A double tap on "Log the feeding" used to write the feed down twice: the same
jar, the same moment, the same amounts, saved a second or two apart. The form
now sends a key that stops that (`Feeding.idempotency_key`), but the rows
already in a notebook are still there, and nothing here removes them on its
own. This module only *finds* them, and merges a group when the baker says to.

What counts as a suspected duplicate is deliberately narrow, because a real
second feeding must never be mistaken for one: the same jar, the same
`fed_at`, the same starter, flour and water weights and the same flour type,
and saved within `WINDOW` of the earliest of them. Two feeds that honestly
happened at the same minute with the same amounts would have to be logged
within two minutes of each other as well to land here, and even then they are
only offered for review.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from app.models.enums import PhotoOwner
from app.models.feeding import Feeding
from app.models.jar import Jar
from app.models.photo import Photo

#: How far apart two copies of one submission can have been saved. Every row
#: of a group is within this of the group's earliest row.
WINDOW = timedelta(minutes=2)


@dataclass(frozen=True)
class DuplicateGroup:
    """One feeding saved two or more times. Earliest-saved first."""

    jar: Jar
    feedings: tuple[Feeding, ...]

    @property
    def keep(self) -> Feeding:
        """The one a merge keeps: the first to be saved."""
        return self.feedings[0]

    @property
    def extras(self) -> tuple[Feeding, ...]:
        return self.feedings[1:]

    @property
    def ids(self) -> tuple[int, ...]:
        return tuple(feeding.id for feeding in self.feedings)

    @property
    def ids_field(self) -> str:
        """The ids as the merge form posts them."""
        return ",".join(str(i) for i in self.ids)


def _same(feeding: Feeding) -> tuple:
    return (
        feeding.jar_id,
        feeding.fed_at,
        feeding.starter_g,
        feeding.flour_g,
        feeding.water_g,
        feeding.flour_type,
    )


def find_groups(session: Session, *, jar_id: int | None = None) -> list[DuplicateGroup]:
    """Every suspected duplicate group, newest feeding first.

    `jar_id` narrows it to one jar, for the quiet link on that jar's page.
    """
    # Only rows that share jar, moment and amounts with another row are
    # fetched at all; the flour type and the saving window are settled below.
    twin = (
        select(
            Feeding.jar_id.label("jar_id"),
            Feeding.fed_at.label("fed_at"),
            Feeding.starter_g.label("starter_g"),
            Feeding.flour_g.label("flour_g"),
            Feeding.water_g.label("water_g"),
        )
        .group_by(
            Feeding.jar_id,
            Feeding.fed_at,
            Feeding.starter_g,
            Feeding.flour_g,
            Feeding.water_g,
        )
        .having(func.count() > 1)
    )
    if jar_id is not None:
        twin = twin.where(Feeding.jar_id == jar_id)
    twin = twin.subquery()

    rows = session.scalars(
        select(Feeding)
        .join(
            twin,
            and_(
                Feeding.jar_id == twin.c.jar_id,
                Feeding.fed_at == twin.c.fed_at,
                Feeding.starter_g == twin.c.starter_g,
                Feeding.flour_g == twin.c.flour_g,
                Feeding.water_g == twin.c.water_g,
            ),
        )
        .order_by(Feeding.created_at, Feeding.id)
    ).all()

    alike: dict[tuple, list[Feeding]] = {}
    for feeding in rows:
        alike.setdefault(_same(feeding), []).append(feeding)

    runs: list[list[Feeding]] = []
    for same in alike.values():
        run: list[Feeding] = []
        for feeding in same:  # already in the order they were saved
            if run and feeding.created_at - run[0].created_at > WINDOW:
                runs.append(run)
                run = []
            run.append(feeding)
        runs.append(run)

    groups = [
        DuplicateGroup(jar=run[0].jar, feedings=tuple(run))
        for run in runs
        if len(run) > 1
    ]
    groups.sort(key=lambda g: (g.keep.fed_at, g.keep.id), reverse=True)
    return groups


def group_for(session: Session, ids: list[int]) -> DuplicateGroup | None:
    """The group made of exactly these feedings, if they are one.

    This is what stands between the merge and an arbitrary feeding: ids that
    are not, together, a whole group by `find_groups`' own reckoning get
    nothing back, so nothing is removed.
    """
    wanted = set(ids)
    if len(wanted) < 2:
        return None
    for group in find_groups(session):
        if set(group.ids) == wanted:
            return group
    return None


def merge(session: Session, group: DuplicateGroup) -> Feeding:
    """Fold a group into its earliest-saved feeding and return that one.

    The later copies' photos move onto it, and so does anything they recorded
    that it did not: a note it lacks (or a different note, added under its
    own), a temperature, a scale log. Then the copies go. This is the one
    place a feeding row is removed, and only ever a copy of one that stays.
    """
    keep = group.keep
    for extra in group.extras:
        session.execute(
            update(Photo)
            .where(
                Photo.owner_type == PhotoOwner.FEEDING,
                Photo.owner_id == extra.id,
            )
            .values(owner_id=keep.id)
        )
        note = (extra.notes or "").strip()
        if note:
            mine = (keep.notes or "").strip()
            if not mine:
                keep.notes = note
            elif note not in mine:
                keep.notes = f"{mine}\n{note}"
        for field in ("water_temp_c", "ambient_temp_c", "scale_log"):
            if getattr(keep, field) is None and getattr(extra, field) is not None:
                setattr(keep, field, getattr(extra, field))
        session.delete(extra)
    session.flush()
    return keep
