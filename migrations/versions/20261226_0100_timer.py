"""Kitchen timers, and the alert a timer rings with.

A new table, and one plain integer column added to `alert` in place (no
rebuild, no foreign key), as every pointer added since has been.

Revision ID: f6b1d4e8a2c7
Revises: e5a9c3d7f1b2
Create Date: 2026-12-26 01:00:00
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

import app.models.types

revision: str = 'f6b1d4e8a2c7'
down_revision: Union[str, Sequence[str], None] = 'e5a9c3d7f1b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "timer",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("label", sa.String(length=60), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.Column("ends_at", app.models.types.UtcDateTime(), nullable=False),
        sa.Column("stopped_at", app.models.types.UtcDateTime(), nullable=True),
        sa.Column("created_at", app.models.types.UtcDateTime(), nullable=False),
    )
    op.create_index("ix_timer_ends_at", "timer", ["ends_at"])
    op.add_column("alert", sa.Column("timer_id", sa.Integer(), nullable=True))
    op.create_index("ix_alert_timer_id", "alert", ["timer_id"])


def downgrade() -> None:
    op.drop_index("ix_alert_timer_id", table_name="alert")
    op.drop_column("alert", "timer_id")
    op.drop_index("ix_timer_ends_at", table_name="timer")
    op.drop_table("timer")
