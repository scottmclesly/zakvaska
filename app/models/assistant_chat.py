"""Conversations with the assistant panel (Settings → AI assistant → Use in
Zakvaska).

One conversation per bake, and one general one for everything else, each
kept until "New conversation" archives it. Never deleted: what the
assistant was told and what it did is part of the notebook.

Two records of the same talk are kept, because they serve two readers:

- `AssistantMessage` rows are what the panel shows: what the baker asked,
  what the assistant answered, each thing it wrote (with its Undo) and any
  error, in order.
- `AssistantChat.wire_json` is the conversation as the provider wants it
  sent back, in that provider's own format, word for word: tool calls,
  tool results and whatever else the provider returned. Some providers
  check that earlier turns come back unchanged, so this is appended to and
  never rewritten. It belongs to one provider and model
  (`wire_provider`, `wire_model`); after a change of either the next turn
  starts it again from the shown messages.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, created_at_column, utcnow
from app.models.types import UtcDateTime

#: What a shown message is.
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
#: A write the assistant made, shown as one line with its Undo.
ROLE_ACTION = "action"
#: Something went wrong (a bad key, no network); shown, never sent back.
ROLE_ERROR = "error"
#: A line the assistant wrote by itself when an alert fired (nudges).
ROLE_NUDGE = "nudge"


class AssistantChat(Base):
    __tablename__ = "assistant_chat"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The bake it is about, or None for the general conversation. A plain
    # integer, like every new pointer at a table the migrations never
    # rebuild (see CLAUDE.md).
    bake_id: Mapped[int | None] = mapped_column(Integer, index=True)
    # Or the kvas brew, or the cheese, it is about; only ever one of them.
    brew_id: Mapped[int | None] = mapped_column(Integer, index=True)
    cheese_id: Mapped[int | None] = mapped_column(Integer, index=True)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=utcnow
    )
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    wire_provider: Mapped[str | None] = mapped_column(String(24))
    wire_model: Mapped[str | None] = mapped_column(String(120))
    wire_json: Mapped[str | None] = mapped_column(Text)
    # A reply being worked on: the panel polls until this clears.
    busy_since: Mapped[datetime | None] = mapped_column(UtcDateTime)

    messages: Mapped[list[AssistantMessage]] = relationship(
        back_populates="chat",
        order_by="AssistantMessage.id",
        cascade="all, delete-orphan",
    )


class AssistantMessage(Base):
    __tablename__ = "assistant_message"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(
        ForeignKey("assistant_chat.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = created_at_column()
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # For an action: the tool, what it was given, what it answered, and how
    # to take it back (services/assistant/undo.py). JSON.
    action_json: Mapped[str | None] = mapped_column(Text)
    undone_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    chat: Mapped[AssistantChat] = relationship(back_populates="messages")
