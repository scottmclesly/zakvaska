"""alert nudge

Revision ID: a4c7e9d1f3b2
Revises: 9e3a71c4b2d8
Create Date: 2026-12-12 03:00:00.000000+00:00

The assistant's one-line nudge on an alert (services/assistant/nudges.py).
One nullable column added in place; the table is not rebuilt.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a4c7e9d1f3b2'
down_revision: Union[str, Sequence[str], None] = '9e3a71c4b2d8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('alert', sa.Column('nudge', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('alert', 'nudge')
