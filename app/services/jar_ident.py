"""Which jar is on the counter.

Today a person says, by pressing the jar's button on the feeding station.
The counter node is meant to grow an NFC reader, and then the jar will say
for itself. Everything that needs to know which jar is being fed asks here,
so that change is a second `JarIdentifier` and nothing else.
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.orm import Session

from app.models.jar import Jar
from app.services import jars as jar_service


class JarIdentifier(Protocol):
    def identified(self, session: Session) -> Jar | None:
        """The jar that is known to be on the counter, or None if nobody
        has said: then the page offers `candidates` to choose from."""

    def candidates(self, session: Session) -> list[Jar]:
        """The jars it could be, for a person to pick from."""


class PickByHand:
    """No reader: every live jar is a candidate and none identifies itself."""

    def identified(self, session: Session) -> Jar | None:
        return None

    def candidates(self, session: Session) -> list[Jar]:
        return jar_service.list_jars(session)


_identifier: JarIdentifier = PickByHand()


def identifier() -> JarIdentifier:
    return _identifier


def use(new: JarIdentifier) -> None:
    """Swap in another way of telling jars apart (an NFC reader, a test)."""
    global _identifier
    _identifier = new
