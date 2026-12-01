"""ingredients and their tags

Revision ID: 3d9f5a1c7b62
Revises: 8b41c7d2a9e0
Create Date: 2026-12-01 14:00:00.000000+00:00

`ingredient` is what is in a bag or a bottle: its name (which the scale
shows), its place in the scale's food menu, the NFC tag on its container,
and the nutrition figures the scale's menu carries. It starts with the
baker's list below, which is `app/data/baking_foods.json` as it stood when
this was written.

`jar.flour_ingredient_id` and `jar_feed_flour.ingredient_id` say which
ingredient a jar expects, so the feeding station can check the flour's tag.

A new table, and two nullable columns added in place. `jar` is not rebuilt.
"""
from datetime import UTC, datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3d9f5a1c7b62'
down_revision: Union[str, Sequence[str], None] = '8b41c7d2a9e0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FIGURES = ('calories', 'protein', 'fat', 'saturated_fat', 'trans_fat', 'carbs', 'fiber', 'sugars', 'cholesterol', 'sodium', 'iron')

# name, role, then the eleven figures per 100 g
STARTING_LIST = [
        ["Starter", "levain", 170, 6.5, 1.0, 0.1, 0, 35.0, 6.0, 0.5, 0, 1, 2.0],
        ["Water", "water", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        ["Bread flour", "flour", 361, 12.0, 1.7, 0.2, 0, 72.5, 2.4, 0.3, 0, 2, 4.4],
        ["Whole rye flour", "flour", 325, 15.9, 2.2, 0.3, 0, 68.6, 23.8, 2.3, 0, 2, 5.0],
        ["Whole wheat flour", "flour", 340, 13.2, 2.5, 0.4, 0, 72.0, 10.7, 0.4, 0, 2, 3.6],
        ["All-purpose flour", "flour", 364, 10.3, 1.0, 0.2, 0, 76.3, 2.7, 0.3, 0, 2, 4.6],
        ["Medium rye flour", "flour", 349, 10.9, 1.5, 0.2, 0, 75.4, 11.8, 1.1, 0, 2, 2.5],
        ["Coarse rye meal", "flour", 325, 15.9, 2.2, 0.3, 0, 68.6, 23.8, 2.3, 0, 2, 5.0],
        ["Salt", "salt", 0, 0, 0, 0, 0, 0, 0, 0, 0, 38758, 0.3],
        ["Sugar", "sweetener", 387, 0, 0, 0, 0, 100.0, 0, 99.8, 0, 1, 0.1],
        ["Red rye malt", "other", 360, 10.0, 1.8, 0.3, 0, 76.0, 8.0, 6.0, 0, 10, 3.0],
        ["Molasses", "sweetener", 290, 0, 0.1, 0, 0, 74.7, 0, 74.7, 0, 37, 4.7],
        ["Honey", "sweetener", 304, 0.3, 0, 0, 0, 82.4, 0.2, 82.1, 0, 4, 0.4],
        ["Coriander seed", "other", 298, 12.4, 17.8, 1.0, 0, 55.0, 41.9, 0, 0, 35, 16.3],
        ["Caraway seed", "other", 333, 19.8, 14.6, 0.6, 0, 49.9, 38.0, 0.6, 0, 17, 16.2],
        ["Dry yeast", "other", 325, 40.4, 7.6, 1.0, 0, 41.2, 26.9, 0, 0, 51, 2.2],
        ["Dry milk", "other", 362, 36.2, 0.8, 0.5, 0, 52.0, 0, 52.0, 20, 535, 0.3],
        ["Milk", "other", 61, 3.2, 3.3, 1.9, 0, 4.8, 0, 5.1, 10, 43, 0],
        ["Butter", "fat", 717, 0.9, 81.1, 51.4, 3.3, 0.1, 0, 0.1, 215, 643, 0],
        ["Olive oil", "fat", 884, 0, 100.0, 13.8, 0, 0, 0, 0, 0, 2, 0.6],
        ["Vegetable oil", "fat", 884, 0, 100.0, 7.4, 0.4, 0, 0, 0, 0, 0, 0],
        ["Egg", "other", 143, 12.6, 9.5, 3.1, 0, 0.7, 0, 0.4, 372, 142, 1.8],
        ["Sunflower seeds", "other", 584, 20.8, 51.5, 4.5, 0, 20.0, 8.6, 2.6, 0, 9, 5.3],
        ["Pumpkin seeds", "other", 559, 30.2, 49.0, 8.7, 0, 10.7, 6.0, 1.4, 0, 7, 8.8],
        ["Sesame seeds", "other", 573, 17.7, 49.7, 7.0, 0, 23.5, 11.8, 0.3, 0, 11, 14.6],
        ["Poppy seeds", "other", 525, 18.0, 41.6, 4.5, 0, 28.1, 19.5, 3.0, 0, 26, 9.8],
        ["Raisins", "other", 299, 3.1, 0.5, 0.1, 0, 79.2, 3.7, 59.2, 0, 11, 1.9],
        ["Walnuts", "other", 654, 15.2, 65.2, 6.1, 0, 13.7, 6.7, 2.6, 0, 2, 2.9],
        ["Cocoa powder", "other", 228, 19.6, 13.7, 8.1, 0, 57.9, 37.0, 1.8, 0, 21, 13.9],
        ["Semolina", "flour", 360, 12.7, 1.1, 0.2, 0, 72.8, 3.9, 0.7, 0, 1, 1.2],
        ["Wheat bran", "other", 216, 15.6, 4.3, 0.6, 0, 64.5, 42.8, 0.4, 0, 2, 10.6],
]


def upgrade() -> None:
    """Create the table, fill it, and add the two columns that point at it."""
    ingredient = op.create_table(
        'ingredient',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=20), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('nfc_uid', sa.String(length=32), nullable=True),
        *[sa.Column(name, sa.Float(), nullable=False) for name in FIGURES],
        sa.Column('archived', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_ingredient')),
        sa.UniqueConstraint('name', name=op.f('uq_ingredient_name')),
    )
    op.create_index(op.f('ix_ingredient_nfc_uid'), 'ingredient', ['nfc_uid'], unique=True)
    now = datetime.now(UTC).replace(tzinfo=None)
    op.bulk_insert(ingredient, [
        {"name": row[0], "role": row[1], "position": place, "nfc_uid": None,
         **{name: float(value) for name, value in zip(FIGURES, row[2:])},
         "archived": False, "created_at": now}
        for place, row in enumerate(STARTING_LIST, start=1)
    ])
    op.add_column('jar', sa.Column('flour_ingredient_id', sa.Integer(), nullable=True))
    op.add_column('jar_feed_flour', sa.Column('ingredient_id', sa.Integer(), nullable=True))


def downgrade() -> None:
    """Take them away again, in place."""
    op.execute('ALTER TABLE jar_feed_flour DROP COLUMN ingredient_id')
    op.execute('ALTER TABLE jar DROP COLUMN flour_ingredient_id')
    op.drop_index(op.f('ix_ingredient_nfc_uid'), table_name='ingredient')
    op.drop_table('ingredient')
