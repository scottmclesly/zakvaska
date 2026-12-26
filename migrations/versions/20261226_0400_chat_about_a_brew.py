"""An assistant conversation can be about a kvas brew

Revision ID: b8d3f6a0c4e9
Revises: a7c2e5f9b3d8
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b8d3f6a0c4e9"
down_revision = "a7c2e5f9b3d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assistant_chat", sa.Column("brew_id", sa.Integer(), nullable=True))
    op.create_index("ix_assistant_chat_brew_id", "assistant_chat", ["brew_id"])


def downgrade() -> None:
    op.drop_index("ix_assistant_chat_brew_id", table_name="assistant_chat")
    op.drop_column("assistant_chat", "brew_id")
