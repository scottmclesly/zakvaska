"""ingredient colour

Revision ID: 3b9f0c6d7e21
Revises: 8e4d1f6a2c57
Create Date: 2026-12-02 14:00:00.000000+00:00

The colour the feeding station paints an ingredient in (`ingredient.colour`,
"#rrggbb"), so it can be told from across the counter before its name can be
read. Null means the default for its kind (`app/data/station.py`).

One column added in place; nothing is rebuilt.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3b9f0c6d7e21'
down_revision: Union[str, Sequence[str], None] = '8e4d1f6a2c57'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('ingredient', sa.Column('colour', sa.String(length=7), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('ingredient') as batch:
        batch.drop_column('colour')
