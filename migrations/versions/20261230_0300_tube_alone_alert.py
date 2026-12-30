"""A sample in a tube that belongs to no bake alerts too

Revision ID: c1e6a3b8f5d2
Revises: b9d5f2a7e4c1
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c1e6a3b8f5d2"
down_revision = "b9d5f2a7e4c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("alert", sa.Column("tube_sample_id", sa.Integer(), nullable=True))
    op.create_index("ix_alert_tube_sample_id", "alert", ["tube_sample_id"])


def downgrade() -> None:
    op.drop_index("ix_alert_tube_sample_id", table_name="alert")
    op.drop_column("alert", "tube_sample_id")
