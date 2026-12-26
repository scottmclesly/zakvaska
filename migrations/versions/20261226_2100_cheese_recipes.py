"""The cheeses of the recipe book, and what sets the milk.

Two new tables, and columns added in place to `cheese` (no rebuild, no
foreign key). A batch already there keeps every figure: it had no rennet and
no acid, which is what the new columns say of it. The recipes themselves are
added by the app as it starts (`services/cheese_recipes.seed`).

Revision ID: e6a2c8f4b1d9
Revises: d1e7b4c9a2f6
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import app.models.types

revision = "e6a2c8f4b1d9"
down_revision = "d1e7b4c9a2f6"
branch_labels = None
depends_on = None

When = app.models.types.UtcDateTime


def _new_figures() -> list[sa.Column]:
    """What a cheese is made to that a batch did not say before."""
    return [
        sa.Column("milk", sa.String(length=16), nullable=True),
        sa.Column("rennet", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("acid", sa.String(length=16), nullable=True),
        sa.Column("acid_per_l", sa.Float(), nullable=True),
        sa.Column("add_c", sa.Float(), nullable=True),
        sa.Column("hold_min", sa.Integer(), nullable=True),
        sa.Column("warm_min", sa.Integer(), nullable=True),
        sa.Column("salt_per_l", sa.Float(), nullable=True),
        sa.Column("finish", sa.String(length=16), nullable=True),
        sa.Column("cream_per_l", sa.Float(), nullable=True),
        sa.Column("keeps_days", sa.Integer(), nullable=True),
    ]


def _batch_columns() -> list[sa.Column]:
    return [
        *_new_figures(),
        sa.Column("tablet_l", sa.Float(), nullable=True),
        sa.Column("from_id", sa.Integer(), nullable=True),
        sa.Column("recipe_version_id", sa.Integer(), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "cheese_recipe",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(length=32), nullable=True, unique=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("about", sa.Text(), nullable=True),
        sa.Column("difficulty", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=200), nullable=True),
        sa.Column("source_ref", sa.String(length=300), nullable=True),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("created_at", When(), nullable=False),
    )
    op.create_table(
        "cheese_recipe_version",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "recipe_id", sa.Integer(), sa.ForeignKey("cheese_recipe.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", When(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("culture", sa.String(length=16), nullable=False),
        sa.Column("litres", sa.Float(), nullable=False),
        sa.Column("culture_per_l", sa.Float(), nullable=False),
        sa.Column("temp_c", sa.Float(), nullable=False),
        sa.Column("set_h", sa.Float(), nullable=True),
        sa.Column("drain_h", sa.Float(), nullable=True),
        sa.Column("press_h", sa.Float(), nullable=True),
        sa.Column("warm_c", sa.Float(), nullable=True),
        sa.Column("pressed", sa.Boolean(), nullable=False),
        sa.Column("salt_pct", sa.Float(), nullable=False),
        sa.Column("flavour", sa.String(length=120), nullable=True),
        *_new_figures(),
    )
    op.create_index("ix_cheese_recipe_version_recipe_id", "cheese_recipe_version", ["recipe_id"])
    for column in _batch_columns():
        op.add_column("cheese", column)
    op.create_index("ix_cheese_recipe_version_id", "cheese", ["recipe_version_id"])


def downgrade() -> None:
    op.drop_index("ix_cheese_recipe_version_id", table_name="cheese")
    for column in reversed(_batch_columns()):
        op.drop_column("cheese", column.name)
    op.drop_table("cheese_recipe_version")
    op.drop_table("cheese_recipe")
