"""Cheese: a warmed curd cooled in its whey

Revision ID: a8c4e1f6d3b7
Revises: f7b3d9a5c2e8
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a8c4e1f6d3b7"
down_revision = "f7b3d9a5c2e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cheese", sa.Column("cool_min", sa.Integer(), nullable=True))
    op.add_column("cheese_recipe_version", sa.Column("cool_min", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("cheese_recipe_version", "cool_min")
    op.drop_column("cheese", "cool_min")
