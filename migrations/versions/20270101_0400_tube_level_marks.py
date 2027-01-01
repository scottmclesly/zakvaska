"""A tube's level, put right by the baker, and where its bands stood on each photograph

Revision ID: e3a8c5d1b7f4
Revises: d2f7b4c9a6e3
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e3a8c5d1b7f4"
down_revision = "d2f7b4c9a6e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tube_reading", sa.Column("zero_y", sa.Float(), nullable=True))
    op.add_column("tube_reading", sa.Column("full_y", sa.Float(), nullable=True))
    op.create_table(
        "tube_label",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("frame_id", sa.Integer(), nullable=False),
        sa.Column("tube_id", sa.Integer(), nullable=False),
        sa.Column("level", sa.Float(), nullable=False),
        sa.Column("labelled_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("frame_id", "tube_id", name="uq_tube_label_frame_tube"),
    )
    op.create_index("ix_tube_label_frame_id", "tube_label", ["frame_id"])
    op.create_index("ix_tube_label_tube_id", "tube_label", ["tube_id"])


def downgrade() -> None:
    op.drop_index("ix_tube_label_tube_id", table_name="tube_label")
    op.drop_index("ix_tube_label_frame_id", table_name="tube_label")
    op.drop_table("tube_label")
    op.drop_column("tube_reading", "full_y")
    op.drop_column("tube_reading", "zero_y")
