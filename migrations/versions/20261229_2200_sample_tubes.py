"""Sample tubes in the proofing box, and the rise a step waits for

Revision ID: b9d5f2a7e4c1
Revises: a8c4e1f6d3b7
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b9d5f2a7e4c1"
down_revision = "a8c4e1f6d3b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "box_tube",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("x", sa.Float(), nullable=False),
        sa.Column("y", sa.Float(), nullable=False),
        sa.Column("w", sa.Float(), nullable=False),
        sa.Column("h", sa.Float(), nullable=False),
        sa.Column("frame_id", sa.Integer(), nullable=True),
        sa.Column("zero", sa.Float(), nullable=True),
        sa.Column("full", sa.Float(), nullable=True),
        sa.Column("thick", sa.Float(), nullable=True),
        sa.Column("marks_at", sa.DateTime(), nullable=True),
        sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_box_tube"),
    )
    op.create_table(
        "tube_reading",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tube_id", sa.Integer(), nullable=False),
        sa.Column("frame_id", sa.Integer(), nullable=True),
        sa.Column("taken_at", sa.DateTime(), nullable=False),
        sa.Column("state", sa.String(length=12), nullable=False),
        sa.Column("level", sa.Float(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("id", name="pk_tube_reading"),
    )
    op.create_index("ix_tube_reading_tube_id", "tube_reading", ["tube_id"])
    op.create_index("ix_tube_reading_taken_at", "tube_reading", ["taken_at"])
    op.create_table(
        "tube_sample",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tube_id", sa.Integer(), nullable=False),
        sa.Column("placed_at", sa.DateTime(), nullable=False),
        sa.Column("removed_at", sa.DateTime(), nullable=True),
        sa.Column("bake_id", sa.Integer(), nullable=True),
        sa.Column("stage_log_id", sa.Integer(), nullable=True),
        sa.Column("linked_by", sa.String(length=16), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_tube_sample"),
    )
    op.create_index("ix_tube_sample_tube_id", "tube_sample", ["tube_id"])
    op.create_index("ix_tube_sample_placed_at", "tube_sample", ["placed_at"])
    op.create_index("ix_tube_sample_bake_id", "tube_sample", ["bake_id"])
    op.create_index("ix_tube_sample_stage_log_id", "tube_sample", ["stage_log_id"])
    op.add_column("recipe_stage", sa.Column("rise_pct", sa.Integer(), nullable=True))
    op.add_column("bake_stage_log", sa.Column("rise_pct", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("bake_stage_log", "rise_pct")
    op.drop_column("recipe_stage", "rise_pct")
    op.drop_table("tube_sample")
    op.drop_table("tube_reading")
    op.drop_table("box_tube")
