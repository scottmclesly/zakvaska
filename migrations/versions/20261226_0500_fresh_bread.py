"""Kvas from fresh bread: how much went in the dryer, and how hot

Revision ID: c9e4a7b1d5f0
Revises: b8d3f6a0c4e9
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c9e4a7b1d5f0"
down_revision = "b8d3f6a0c4e9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("brew", sa.Column("bread_g", sa.Float(), nullable=True))
    op.add_column("brew", sa.Column("dry_temp_c", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("brew", "dry_temp_c")
    op.drop_column("brew", "bread_g")
