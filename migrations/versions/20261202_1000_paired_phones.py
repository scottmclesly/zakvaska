"""paired phones

Revision ID: 8e4d1f6a2c57
Revises: 5c7e2a9b41d3
Create Date: 2026-12-02 10:00:00.000000+00:00

The phones that have been paired with this notebook (`device`: a name and
the SHA-256 of the cookie it holds) and the one-time tokens that pair them
(`pair_token`: a hash, an expiry and when it was used). Neither the cookie
nor a token is ever kept.

Two new tables and nothing else: no existing table is touched.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8e4d1f6a2c57'
down_revision: Union[str, Sequence[str], None] = '5c7e2a9b41d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the tables."""
    op.create_table('device',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=40), nullable=False),
    sa.Column('cookie_sha256', sa.String(length=64), nullable=True),
    sa.Column('last_seen_at', sa.DateTime(), nullable=True),
    sa.Column('revoked_at', sa.DateTime(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_device'))
    )
    op.create_index(op.f('ix_device_cookie_sha256'), 'device', ['cookie_sha256'], unique=True)

    op.create_table('pair_token',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('token_sha256', sa.String(length=64), nullable=False),
    sa.Column('expires_at', sa.DateTime(), nullable=False),
    sa.Column('used_at', sa.DateTime(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_pair_token'))
    )
    op.create_index(op.f('ix_pair_token_token_sha256'), 'pair_token', ['token_sha256'], unique=True)


def downgrade() -> None:
    """Drop them. Every phone has to be paired again."""
    op.drop_index(op.f('ix_pair_token_token_sha256'), table_name='pair_token')
    op.drop_table('pair_token')
    op.drop_index(op.f('ix_device_cookie_sha256'), table_name='device')
    op.drop_table('device')
