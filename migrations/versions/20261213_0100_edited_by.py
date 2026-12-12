"""who edited a feeding or an observation

Revision ID: b6d2f8a4c1e7
Revises: a4c7e9d1f3b2
Create Date: 2026-12-13 01:00:00.000000+00:00

An assistant may now correct a feeding or a jar note it did not write
(services/assistant/tools.py: edit_feeding, edit_note). The row keeps its
`source` and says who changed it. Columns added in place: `feeding` is
never rebuilt.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b6d2f8a4c1e7'
down_revision: Union[str, Sequence[str], None] = 'a4c7e9d1f3b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for table in ('feeding', 'observation'):
        op.add_column(table, sa.Column('edited_by', sa.String(length=16), nullable=True))
        op.add_column(table, sa.Column('edited_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    for table in ('observation', 'feeding'):
        op.drop_column(table, 'edited_at')
        op.drop_column(table, 'edited_by')
