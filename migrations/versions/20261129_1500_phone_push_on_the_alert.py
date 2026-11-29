"""phone push on the alert

Revision ID: d7a3c5e81b24
Revises: c41f7a9d2e60
Create Date: 2026-11-29 15:00:00.000000+00:00

An alert can now also be sent to a phone through ntfy. Three columns say
how that went:

- `pushed_at`: when it last reached the phone. This is what makes a push
  happen once however often the scheduler runs.
- `push_error` / `push_failed_at`: what went wrong the last time it did
  not, for the settings page to show.

Nothing is backfilled. Null means never pushed, which is true of every
alert there has been.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd7a3c5e81b24'
down_revision: Union[str, Sequence[str], None] = 'c41f7a9d2e60'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the columns. Existing alerts keep nulls: never pushed."""
    with op.batch_alter_table('alert', schema=None) as batch_op:
        batch_op.add_column(sa.Column('pushed_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('push_error', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('push_failed_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Drop them again."""
    with op.batch_alter_table('alert', schema=None) as batch_op:
        batch_op.drop_column('push_failed_at')
        batch_op.drop_column('push_error')
        batch_op.drop_column('pushed_at')
