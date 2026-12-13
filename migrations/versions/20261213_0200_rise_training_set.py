"""the rise training set: frames kept whole, and labels

Revision ID: c8e1a5f3d9b4
Revises: b6d2f8a4c1e7
Create Date: 2026-12-13 02:00:00.000000+00:00

While the baker collects a training set, the box's frames are kept whole
(`box_frame.kept`) and each records where the jars' boxes were
(`rois_json`). `rise_label` is where someone said the starter's top really
was. Columns added in place; nothing is rebuilt.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c8e1a5f3d9b4'
down_revision: Union[str, Sequence[str], None] = 'b6d2f8a4c1e7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('box_frame', sa.Column('kept', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('box_frame', sa.Column('rois_json', sa.Text(), nullable=True))
    op.create_table(
        'rise_label',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('frame_id', sa.Integer(), nullable=False),
        sa.Column('jar_id', sa.Integer(), nullable=False),
        sa.Column('level', sa.Float(), nullable=True),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('labelled_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_rise_label')),
        sa.UniqueConstraint('frame_id', 'jar_id', name='uq_rise_label_frame_jar'),
    )
    op.create_index(op.f('ix_rise_label_frame_id'), 'rise_label', ['frame_id'])
    op.create_index(op.f('ix_rise_label_jar_id'), 'rise_label', ['jar_id'])


def downgrade() -> None:
    op.drop_index(op.f('ix_rise_label_jar_id'), table_name='rise_label')
    op.drop_index(op.f('ix_rise_label_frame_id'), table_name='rise_label')
    op.drop_table('rise_label')
    with op.batch_alter_table('box_frame') as batch:
        batch.drop_column('rois_json')
        batch.drop_column('kept')
