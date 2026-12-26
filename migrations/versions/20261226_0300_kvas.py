"""Kvas: a brew, its steps, what was read off it, and its alert.

New tables, and one plain integer column added to `alert` in place (no
rebuild, no foreign key), as every pointer added since has been.

Revision ID: a7c2e5f9b3d8
Revises: f6b1d4e8a2c7
Create Date: 2026-12-26 03:00:00
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

import app.models.types

revision: str = 'a7c2e5f9b3d8'
down_revision: Union[str, Sequence[str], None] = 'f6b1d4e8a2c7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUS = sa.Enum("PLANNED", "IN_PROGRESS", "DONE", "FAILED", name="bakestatus", native_enum=False, length=16)
BUBBLES = sa.Enum("NONE", "FEW", "SOME", "MANY", "VIGOROUS", name="bubblelevel", native_enum=False, length=16)
When = app.models.types.UtcDateTime


def upgrade() -> None:
    op.create_table(
        "brew",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("style", sa.String(length=16), nullable=False),
        sa.Column("culture", sa.String(length=16), nullable=False),
        sa.Column("sourness", sa.String(length=16), nullable=False),
        sa.Column("jar_id", sa.Integer(), nullable=True),
        sa.Column("litres", sa.Float(), nullable=False),
        sa.Column("strained_l", sa.Float(), nullable=True),
        sa.Column("grist_per_l", sa.Float(), nullable=False),
        sa.Column("sugar_per_l", sa.Float(), nullable=False),
        sa.Column("culture_per_l", sa.Float(), nullable=False),
        sa.Column("temp_c", sa.Float(), nullable=False),
        sa.Column("in_box", sa.Boolean(), nullable=False),
        sa.Column("started_at", When(), nullable=True),
        sa.Column("finished_at", When(), nullable=True),
        sa.Column("status", STATUS, nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("taste", sa.String(length=120), nullable=True),
        sa.Column("fizz", sa.String(length=120), nullable=True),
        sa.Column("next_time", sa.Text(), nullable=True),
        sa.Column("created_at", When(), nullable=False),
    )
    op.create_index("ix_brew_jar_id", "brew", ["jar_id"])
    op.create_table(
        "brew_step",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("brew_id", sa.Integer(), sa.ForeignKey("brew.id", ondelete="CASCADE"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("step_key", sa.String(length=32), nullable=False),
        sa.Column("planned_min", sa.Integer(), nullable=True),
        sa.Column("planned_temp_c", sa.Float(), nullable=True),
        sa.Column("planned_start", When(), nullable=True),
        sa.Column("hands_on", sa.Boolean(), nullable=False),
        sa.Column("must_be_home", sa.Boolean(), nullable=False),
        sa.Column("actual_start", When(), nullable=True),
        sa.Column("actual_end", When(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=True),
    )
    op.create_index("ix_brew_step_brew_id", "brew_step", ["brew_id"])
    op.create_table(
        "brew_check",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("brew_id", sa.Integer(), sa.ForeignKey("brew.id", ondelete="CASCADE"), nullable=False),
        sa.Column("at", When(), nullable=False),
        sa.Column("step_key", sa.String(length=32), nullable=True),
        sa.Column("temp_c", sa.Float(), nullable=True),
        sa.Column("ph", sa.Float(), nullable=True),
        sa.Column("weight_g", sa.Float(), nullable=True),
        sa.Column("bubbles", BUBBLES, nullable=True),
        sa.Column("taste", sa.String(length=16), nullable=True),
        sa.Column("feel", sa.String(length=16), nullable=True),
        sa.Column("mould", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_brew_check_brew_id", "brew_check", ["brew_id"])
    op.create_table(
        "brew_ingredient_use",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("brew_id", sa.Integer(), sa.ForeignKey("brew.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ingredient_id", sa.Integer(), sa.ForeignKey("ingredient.id", ondelete="CASCADE"), nullable=False),
        sa.Column("grams", sa.Float(), nullable=False),
    )
    op.create_index("ix_brew_ingredient_use_brew_id", "brew_ingredient_use", ["brew_id"])
    op.create_index("ix_brew_ingredient_use_ingredient_id", "brew_ingredient_use", ["ingredient_id"])
    op.add_column("alert", sa.Column("brew_step_id", sa.Integer(), nullable=True))
    op.create_index("ix_alert_brew_step_id", "alert", ["brew_step_id"])


def downgrade() -> None:
    op.drop_index("ix_alert_brew_step_id", table_name="alert")
    op.drop_column("alert", "brew_step_id")
    op.drop_table("brew_ingredient_use")
    op.drop_table("brew_check")
    op.drop_table("brew_step")
    op.drop_table("brew")
