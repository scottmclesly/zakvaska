"""A node that has been paired with this notebook: the counter node first.

One row per board, known by its Wi-Fi address (`mac`). A bridge is paired
too and has a row of its own, of kind `bridge`: it has no Wi-Fi address, so
its `mac` is `bridge:` and its name (`services/bridges.py`), which no
address can ever be. Pairing is a token
the app makes up and sends the board once, over USB; only the token's
SHA-256 is kept here, so the notebook cannot say the token back and a copy
of the database is not a way onto the node's endpoints. A row with no hash
is a node that was known once and has to be connected again.

What a node is doing right now (when it was last heard, its route, an update
on offer) is not here: that is live state, in `services/node_lines.py`.
See `docs/node-protocol.md`.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column
from app.models.types import UtcDateTime

COUNTER_NODE = "counter-node"
#: The proofing box's node: readings and photographs, no commands.
BOX_NODE = "box-node"
#: The nodes Connect will pair with.
NODE_KINDS = (COUNTER_NODE, BOX_NODE)
#: A serial bridge's row, and what its `mac` starts with. With the prefix a
#: name has ten characters of the column's seventeen.
BRIDGE = "bridge"
BRIDGE_KEY = "bridge:"

#: Columns that never leave this machine in an export, as `SECRET_SETTINGS`
#: is for the settings table.
SECRET_COLUMNS = frozenset({"token_sha256"})


class Node(Base):
    __tablename__ = "node"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: What the board says it is: "counter-node", "box-node". Or "bridge".
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    #: The Wi-Fi station address, lower case with colons. The node's identity.
    #: For a bridge, "bridge:" and its name.
    mac: Mapped[str] = mapped_column(String(17), nullable=False, unique=True)
    #: SHA-256 of the token, in hex. Never exported; null is "not paired".
    token_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    #: The firmware it last said it runs, and the chip it is ("esp32s3").
    fw: Mapped[str | None] = mapped_column(String(32))
    chip: Mapped[str | None] = mapped_column(String(16))
    #: Where it was last heard from on the network.
    last_ip: Mapped[str | None] = mapped_column(String(45))
    #: The address of this app that it was given to post to.
    server_url: Mapped[str | None] = mapped_column(String(120))
    paired_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at: Mapped[datetime] = created_at_column()

    @property
    def paired(self) -> bool:
        return bool(self.token_sha256)
