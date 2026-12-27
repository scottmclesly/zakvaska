"""Kvas: a brew poured into another

Revision ID: f7b3d9a5c2e8
Revises: e6a2c8f4b1d9
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "f7b3d9a5c2e8"
down_revision = "e6a2c8f4b1d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("brew", sa.Column("joined_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("brew", "joined_id")
