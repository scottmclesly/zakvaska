"""a jar's NFC tag

Revision ID: 8b41c7d2a9e0
Revises: 6701e9a68e4f
Create Date: 2026-12-01 06:00:00.000000+00:00

The counter node has a tag reader now. `jar.nfc_uid` is the tag stuck to a
jar, so the feeding station can tell which jar is on the scale.

One nullable column and a unique index, both added in place. `jar` is never
rebuilt: see the feeding station migration for why that matters.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8b41c7d2a9e0'
down_revision: Union[str, Sequence[str], None] = '6701e9a68e4f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the column and its index."""
    op.add_column('jar', sa.Column('nfc_uid', sa.String(length=32), nullable=True))
    op.create_index(op.f('ix_jar_nfc_uid'), 'jar', ['nfc_uid'], unique=True)


def downgrade() -> None:
    """Take them away again, in place."""
    op.drop_index(op.f('ix_jar_nfc_uid'), table_name='jar')
    op.execute('ALTER TABLE jar DROP COLUMN nfc_uid')
