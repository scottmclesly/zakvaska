"""supplies

Revision ID: 5c7e2a9b41d3
Revises: d91a98137fcd
Create Date: 2026-12-02 09:00:00.000000+00:00

An ingredient becomes a supply: one row per product, with its long name,
brand, barcode, package weight, spec sheet, the raw answer of a barcode
lookup, when to warn that it is low, and what its fob looks like. All of it
nullable or defaulted, added to `ingredient` in place.

What comes in is `ingredient_stock_event` (purchase, count, adjust). What
goes out is read from the notebook: `feeding.water_ingredient_id` says which
water a feed used, and `bake_ingredient_use` which supply each line of a bake
came from. `alert.ingredient_id` is the supply a low-stock alert is about.

Two new tables and columns added in place. `jar`, `feeding` and `ingredient`
are not rebuilt: the new pointers are plain integers, and the barcode's
uniqueness is an index, not a constraint.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5c7e2a9b41d3'
down_revision: Union[str, Sequence[str], None] = 'd91a98137fcd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

def ingredient_columns() -> list[sa.Column]:
    return [
        sa.Column('product_name', sa.String(length=120), nullable=True),
        sa.Column('brand', sa.String(length=80), nullable=True),
        sa.Column('barcode', sa.String(length=14), nullable=True),
        sa.Column('package_g', sa.Float(), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('photo_id', sa.Integer(), nullable=True),
        sa.Column('specs', sa.Text(), nullable=True),
        sa.Column('lookup_source', sa.String(length=32), nullable=True),
        sa.Column('lookup_json', sa.Text(), nullable=True),
        sa.Column('reorder_days', sa.Integer(), server_default='7', nullable=False),
        sa.Column('reorder_min_g', sa.Float(), nullable=True),
        sa.Column('tag_label', sa.String(length=24), nullable=True),
    ]


def upgrade() -> None:
    """Add the columns in place and create the two tables."""
    for column in ingredient_columns():
        op.add_column('ingredient', column)
    op.create_index(op.f('ix_ingredient_barcode'), 'ingredient', ['barcode'], unique=True)

    op.add_column('feeding', sa.Column('water_ingredient_id', sa.Integer(), nullable=True))

    op.add_column('alert', sa.Column('ingredient_id', sa.Integer(), nullable=True))
    op.create_index(op.f('ix_alert_ingredient_id'), 'alert', ['ingredient_id'], unique=False)

    op.create_table('ingredient_stock_event',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ingredient_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('grams', sa.Float(), nullable=False),
    sa.Column('packages', sa.Float(), nullable=True),
    sa.Column('price', sa.Float(), nullable=True),
    sa.Column('store', sa.String(length=80), nullable=True),
    sa.Column('best_by', sa.Date(), nullable=True),
    sa.Column('at', sa.DateTime(), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['ingredient_id'], ['ingredient.id'], name=op.f('fk_ingredient_stock_event_ingredient_id_ingredient'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ingredient_stock_event'))
    )
    op.create_index(op.f('ix_ingredient_stock_event_ingredient_id'), 'ingredient_stock_event', ['ingredient_id'], unique=False)
    op.create_index(op.f('ix_ingredient_stock_event_at'), 'ingredient_stock_event', ['at'], unique=False)

    op.create_table('bake_ingredient_use',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('bake_id', sa.Integer(), nullable=False),
    sa.Column('ingredient_id', sa.Integer(), nullable=False),
    sa.Column('line', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=True),
    sa.Column('grams', sa.Float(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['bake_id'], ['bake.id'], name=op.f('fk_bake_ingredient_use_bake_id_bake'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['ingredient_id'], ['ingredient.id'], name=op.f('fk_bake_ingredient_use_ingredient_id_ingredient'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_bake_ingredient_use')),
    sa.UniqueConstraint('bake_id', 'line', name='one_per_line')
    )
    op.create_index(op.f('ix_bake_ingredient_use_bake_id'), 'bake_ingredient_use', ['bake_id'], unique=False)
    op.create_index(op.f('ix_bake_ingredient_use_ingredient_id'), 'bake_ingredient_use', ['ingredient_id'], unique=False)


def downgrade() -> None:
    """Drop the tables and the columns, in place again (SQLite 3.35+ drops
    a column without rebuilding). Low-stock alerts go with their column."""
    op.drop_index(op.f('ix_bake_ingredient_use_ingredient_id'), table_name='bake_ingredient_use')
    op.drop_index(op.f('ix_bake_ingredient_use_bake_id'), table_name='bake_ingredient_use')
    op.drop_table('bake_ingredient_use')
    op.drop_index(op.f('ix_ingredient_stock_event_at'), table_name='ingredient_stock_event')
    op.drop_index(op.f('ix_ingredient_stock_event_ingredient_id'), table_name='ingredient_stock_event')
    op.drop_table('ingredient_stock_event')

    op.execute("DELETE FROM alert WHERE ingredient_id IS NOT NULL")
    op.drop_index(op.f('ix_alert_ingredient_id'), table_name='alert')
    op.drop_column('alert', 'ingredient_id')

    op.drop_column('feeding', 'water_ingredient_id')

    op.drop_index(op.f('ix_ingredient_barcode'), table_name='ingredient')
    for column in reversed(ingredient_columns()):
        op.drop_column('ingredient', column.name)
