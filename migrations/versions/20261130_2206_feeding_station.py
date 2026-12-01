"""feeding station

Revision ID: 6701e9a68e4f
Revises: e52b8d1f03a7
Create Date: 2026-12-01 03:06:14.896951+00:00

What the scale-driven feeding mode needs written down:

- `jar_type`: a kind of jar and what it weighs empty, with two kinds to
  start from. Neither has a weight until one is put on the scale.
- `jar`: which type it is, its own empty weight if it has been weighed, and
  its usual feed (starter kept, water). The flours of that feed are rows of
  `jar_feed_flour`.
- `feeding`: where the amounts came from (`source`, "manual" for every
  feeding there has ever been), the raw scale readings behind a weighed feed
  (`scale_log`), and the key that makes a form sent twice one feeding
  (`idempotency_key`).

New tables and new nullable or defaulted columns only: no existing value
changes.
"""
from datetime import UTC, datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6701e9a68e4f'
down_revision: Union[str, Sequence[str], None] = 'e52b8d1f03a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the tables and columns, and the two kinds of jar on the shelf."""
    jar_type = op.create_table('jar_type',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('empty_g', sa.Float(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_jar_type')),
    sa.UniqueConstraint('name', name=op.f('uq_jar_type_name'))
    )
    # Stored as every other timestamp is: UTC, without a zone on it.
    now = datetime.now(UTC).replace(tzinfo=None)
    op.bulk_insert(jar_type, [
        {"name": "40 oz wide-mouth", "empty_g": None, "created_at": now},
        {"name": "24 oz", "empty_g": None, "created_at": now},
    ])
    op.create_table('jar_feed_flour',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('jar_id', sa.Integer(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('flour_type', sa.String(length=80), nullable=False),
    sa.Column('grams', sa.Float(), nullable=False),
    sa.ForeignKeyConstraint(['jar_id'], ['jar.id'], name=op.f('fk_jar_feed_flour_jar_id_jar'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_jar_feed_flour'))
    )
    with op.batch_alter_table('jar_feed_flour', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_jar_feed_flour_jar_id'), ['jar_id'], unique=False)

    # Plain ADD COLUMN and CREATE INDEX from here on, never a batch that
    # rebuilds the table. Rebuilding `jar` or `feeding` drops the old table,
    # and with foreign keys enforced that cascades: dropping `jar` takes every
    # feeding and observation with it. It is why `jar.jar_type_id` is not a
    # foreign key and why the idempotency key is a unique index rather than a
    # constraint.
    op.add_column('feeding', sa.Column('source', sa.String(length=16), server_default='manual', nullable=False))
    op.add_column('feeding', sa.Column('scale_log', sa.Text(), nullable=True))
    op.add_column('feeding', sa.Column('idempotency_key', sa.String(length=64), nullable=True))
    op.create_index(op.f('ix_feeding_idempotency_key'), 'feeding', ['idempotency_key'], unique=True)

    op.add_column('jar', sa.Column('jar_type_id', sa.Integer(), nullable=True))
    op.add_column('jar', sa.Column('empty_g', sa.Float(), nullable=True))
    op.add_column('jar', sa.Column('feed_keep_g', sa.Float(), nullable=True))
    op.add_column('jar', sa.Column('feed_water_g', sa.Float(), nullable=True))


def downgrade() -> None:
    """Take them away again, also without rebuilding a table (see upgrade):
    SQLite 3.35 and later drops a plain column in place."""
    for column in ('feed_water_g', 'feed_keep_g', 'empty_g', 'jar_type_id'):
        op.execute(f'ALTER TABLE jar DROP COLUMN {column}')

    op.drop_index(op.f('ix_feeding_idempotency_key'), table_name='feeding')
    for column in ('idempotency_key', 'scale_log', 'source'):
        op.execute(f'ALTER TABLE feeding DROP COLUMN {column}')

    with op.batch_alter_table('jar_feed_flour', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_jar_feed_flour_jar_id'))

    op.drop_table('jar_feed_flour')
    op.drop_table('jar_type')
