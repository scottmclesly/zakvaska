"""What is in a sample tube, in the baker's words, until it is taken out

Revision ID: d2f7b4c9a6e3
Revises: c1e6a3b8f5d2
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d2f7b4c9a6e3"
down_revision = "c1e6a3b8f5d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tube_sample", sa.Column("label", sa.String(length=60), nullable=True))


def downgrade() -> None:
    op.drop_column("tube_sample", "label")
