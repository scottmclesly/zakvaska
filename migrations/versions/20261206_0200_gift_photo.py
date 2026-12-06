"""gift photo

Revision ID: 5c2e8a41f9d3
Revises: 3b9f0c6d7e21
Create Date: 2026-12-06 02:00:00.000000+00:00

A bake's photo published for the page its gift stickers open
(`app/models/gift_photo.py`). A new table; nothing existing is touched.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5c2e8a41f9d3'
down_revision: Union[str, Sequence[str], None] = '3b9f0c6d7e21'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'gift_photo',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('bake_id', sa.Integer(), nullable=False),
        sa.Column('photo_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=32), nullable=False),
        sa.Column('published_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['bake_id'], ['bake.id'], name=op.f('fk_gift_photo_bake_id_bake')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_gift_photo')),
        sa.UniqueConstraint('name', name=op.f('uq_gift_photo_name')),
    )
    op.create_index(op.f('ix_gift_photo_bake_id'), 'gift_photo', ['bake_id'], unique=False)
    op.create_index(op.f('ix_gift_photo_photo_id'), 'gift_photo', ['photo_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_gift_photo_photo_id'), table_name='gift_photo')
    op.drop_index(op.f('ix_gift_photo_bake_id'), table_name='gift_photo')
    op.drop_table('gift_photo')
