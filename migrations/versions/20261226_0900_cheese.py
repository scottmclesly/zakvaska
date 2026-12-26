"""Cheese and kefir: a batch, its steps, what was read off it, its alert and
its conversation with the assistant.

New tables, and one plain integer column added in place to `alert` and to
`assistant_chat` (no rebuild, no foreign key), as kvas had.

Revision ID: d1e7b4c9a2f6
Revises: d1f5b8c2e6a4
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import app.models.types

revision = "d1e7b4c9a2f6"
down_revision = "d1f5b8c2e6a4"
branch_labels = None
depends_on = None

STATUS = sa.Enum("PLANNED", "IN_PROGRESS", "DONE", "FAILED", name="bakestatus", native_enum=False, length=16)
When = app.models.types.UtcDateTime


def _of_cheese() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cheese_id", sa.Integer(), sa.ForeignKey("cheese.id", ondelete="CASCADE"), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "cheese",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("culture", sa.String(length=16), nullable=False),
        sa.Column("litres", sa.Float(), nullable=False),
        sa.Column("culture_per_l", sa.Float(), nullable=False),
        sa.Column("vessel_l", sa.Float(), nullable=True),
        sa.Column("temp_c", sa.Float(), nullable=False),
        sa.Column("in_box", sa.Boolean(), nullable=False),
        sa.Column("set_h", sa.Float(), nullable=True),
        sa.Column("drain_h", sa.Float(), nullable=True),
        sa.Column("press_h", sa.Float(), nullable=True),
        sa.Column("warm_c", sa.Float(), nullable=True),
        sa.Column("pressed", sa.Boolean(), nullable=False),
        sa.Column("salt_pct", sa.Float(), nullable=False),
        sa.Column("flavour", sa.String(length=120), nullable=True),
        sa.Column("curd_g", sa.Float(), nullable=True),
        sa.Column("whey_l", sa.Float(), nullable=True),
        sa.Column("started_at", When(), nullable=True),
        sa.Column("finished_at", When(), nullable=True),
        sa.Column("status", STATUS, nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("taste", sa.String(length=120), nullable=True),
        sa.Column("texture", sa.String(length=120), nullable=True),
        sa.Column("next_time", sa.Text(), nullable=True),
        sa.Column("created_at", When(), nullable=False),
    )
    op.create_table(
        "cheese_step",
        *_of_cheese(),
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
    op.create_index("ix_cheese_step_cheese_id", "cheese_step", ["cheese_id"])
    op.create_table(
        "cheese_check",
        *_of_cheese(),
        sa.Column("at", When(), nullable=False),
        sa.Column("step_key", sa.String(length=32), nullable=True),
        sa.Column("temp_c", sa.Float(), nullable=True),
        sa.Column("ph", sa.Float(), nullable=True),
        sa.Column("look", sa.String(length=16), nullable=True),
        sa.Column("taste", sa.String(length=16), nullable=True),
        sa.Column("spoiled", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_cheese_check_cheese_id", "cheese_check", ["cheese_id"])
    op.create_table(
        "cheese_ingredient_use",
        *_of_cheese(),
        sa.Column("ingredient_id", sa.Integer(), sa.ForeignKey("ingredient.id", ondelete="CASCADE"), nullable=False),
        sa.Column("grams", sa.Float(), nullable=False),
    )
    op.create_index("ix_cheese_ingredient_use_cheese_id", "cheese_ingredient_use", ["cheese_id"])
    op.create_index("ix_cheese_ingredient_use_ingredient_id", "cheese_ingredient_use", ["ingredient_id"])
    op.add_column("alert", sa.Column("cheese_step_id", sa.Integer(), nullable=True))
    op.create_index("ix_alert_cheese_step_id", "alert", ["cheese_step_id"])
    op.add_column("assistant_chat", sa.Column("cheese_id", sa.Integer(), nullable=True))
    op.create_index("ix_assistant_chat_cheese_id", "assistant_chat", ["cheese_id"])


def downgrade() -> None:
    op.drop_index("ix_assistant_chat_cheese_id", table_name="assistant_chat")
    op.drop_column("assistant_chat", "cheese_id")
    op.drop_index("ix_alert_cheese_step_id", table_name="alert")
    op.drop_column("alert", "cheese_step_id")
    op.drop_table("cheese_ingredient_use")
    op.drop_table("cheese_check")
    op.drop_table("cheese_step")
    op.drop_table("cheese")
