"""a step that holds its end, and what a retarded proof was

Revision ID: d3f7b2a9e6c1
Revises: c8e1a5f3d9b4
Create Date: 2026-12-15 01:00:00.000000+00:00

"Bake next day" turns a final proof into a cold retard that ends at the
hour the baker chose (services/retard.py). `hold_until` is that hour, which
re-planning keeps; `retarded_from` is the proof as it was, for undo.
Columns added in place.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd3f7b2a9e6c1'
down_revision: Union[str, Sequence[str], None] = 'c8e1a5f3d9b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bake_stage_log', sa.Column('hold_until', sa.DateTime(), nullable=True))
    op.add_column('bake_stage_log', sa.Column('retarded_from', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('bake_stage_log', 'retarded_from')
    op.drop_column('bake_stage_log', 'hold_until')
