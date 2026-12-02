"""paired nodes

Revision ID: d91a98137fcd
Revises: b209f59d1f1a
Create Date: 2026-12-01 23:13:09.465093+00:00

The boards that have been paired with this notebook (`node`): who each is,
by its Wi-Fi address, and the SHA-256 of the token it was given. The token
itself is never kept. See docs/node-protocol.md.

One new table and nothing else: no existing table is touched.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd91a98137fcd'
down_revision: Union[str, Sequence[str], None] = 'b209f59d1f1a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the table."""
    op.create_table('node',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('mac', sa.String(length=17), nullable=False),
    sa.Column('token_sha256', sa.String(length=64), nullable=True),
    sa.Column('fw', sa.String(length=32), nullable=True),
    sa.Column('chip', sa.String(length=16), nullable=True),
    sa.Column('last_ip', sa.String(length=45), nullable=True),
    sa.Column('server_url', sa.String(length=120), nullable=True),
    sa.Column('paired_at', sa.DateTime(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_node')),
    sa.UniqueConstraint('mac', name=op.f('uq_node_mac'))
    )
    with op.batch_alter_table('node', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_node_token_sha256'), ['token_sha256'], unique=False)



def downgrade() -> None:
    """Drop it."""
    with op.batch_alter_table('node', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_node_token_sha256'))

    op.drop_table('node')
