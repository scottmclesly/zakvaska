"""Kvas: rye malt steeped along with the crusts

Revision ID: d1f5b8c2e6a4
Revises: c9e4a7b1d5f0
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d1f5b8c2e6a4"
down_revision = "c9e4a7b1d5f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("brew", sa.Column("malt_g", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("brew", "malt_g")
