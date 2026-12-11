"""assistant source

Revision ID: 7d41c0a9e2b6
Revises: 5c2e8a41f9d3
Create Date: 2026-12-11 02:00:00.000000+00:00

Who wrote a row, where an AI assistant can write it through the MCP
endpoint (app/services/assistant/): an observation, and what happened at a
bake's step. Null is the notebook's own pages. Two nullable columns added in
place: neither table is rebuilt (CLAUDE.md). A feeding already has `source`,
which takes the new value "assistant" with no change to its column.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7d41c0a9e2b6'
down_revision: Union[str, Sequence[str], None] = '5c2e8a41f9d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('observation', sa.Column('source', sa.String(length=16), nullable=True))
    op.add_column('bake_stage_log', sa.Column('source', sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column('bake_stage_log', 'source')
    op.drop_column('observation', 'source')
