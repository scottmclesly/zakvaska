"""scale events

Revision ID: e52b8d1f03a7
Revises: d7a3c5e81b24
Create Date: 2026-11-30 12:00:00.000000+00:00

The kitchen scale on the counter reports through a small node and a bridge
that posts each event to `POST /api/sensors/scale`. This is where they are
written down: one row per weight or tare, stamped with the server's own UTC
time. `device_ts_ms` is the node's milliseconds since boot, not a time of
day.

A new table and nothing else: no existing row changes.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e52b8d1f03a7'
down_revision: Union[str, Sequence[str], None] = 'd7a3c5e81b24'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the table and the index its newest-first reads use."""
    op.create_table('scale_event',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('grams', sa.Float(), nullable=True),
    sa.Column('stable', sa.Boolean(), nullable=False),
    sa.Column('device', sa.String(length=64), nullable=True),
    sa.Column('device_ts_ms', sa.Integer(), nullable=True),
    sa.Column('received_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_scale_event'))
    )
    with op.batch_alter_table('scale_event', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_scale_event_received_at'), ['received_at'], unique=False)


def downgrade() -> None:
    """Drop it again."""
    with op.batch_alter_table('scale_event', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_scale_event_received_at'))

    op.drop_table('scale_event')
