"""the proofing box

Revision ID: b209f59d1f1a
Revises: 3d9f5a1c7b62
Create Date: 2026-12-01 07:21:46.810455+00:00

Station 2, the box the jars live in: its probe thermometers (`probe`), the
air and probe readings (`box_reading`, `probe_reading`), the camera's frames
(`box_frame`), where each jar is in the picture (`jar_roi`), and how high the
starter stood in each frame (`rise_reading`).

Six new tables and nothing else: no existing table is touched.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b209f59d1f1a'
down_revision: Union[str, Sequence[str], None] = '3d9f5a1c7b62'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the six tables."""
    op.create_table('box_frame',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('taken_at', sa.DateTime(), nullable=False),
    sa.Column('device', sa.String(length=64), nullable=True),
    sa.Column('path', sa.String(length=120), nullable=False),
    sa.Column('width', sa.Integer(), nullable=False),
    sa.Column('height', sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_box_frame'))
    )
    with op.batch_alter_table('box_frame', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_box_frame_taken_at'), ['taken_at'], unique=False)

    op.create_table('box_reading',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('taken_at', sa.DateTime(), nullable=False),
    sa.Column('device', sa.String(length=64), nullable=True),
    sa.Column('air_c', sa.Float(), nullable=True),
    sa.Column('rh_pct', sa.Float(), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_box_reading'))
    )
    with op.batch_alter_table('box_reading', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_box_reading_taken_at'), ['taken_at'], unique=False)

    op.create_table('jar_roi',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('jar_id', sa.Integer(), nullable=False),
    sa.Column('x', sa.Float(), nullable=False),
    sa.Column('y', sa.Float(), nullable=False),
    sa.Column('w', sa.Float(), nullable=False),
    sa.Column('h', sa.Float(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_jar_roi')),
    sa.UniqueConstraint('jar_id', name=op.f('uq_jar_roi_jar_id'))
    )
    op.create_table('probe',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('rom', sa.String(length=16), nullable=False),
    sa.Column('label', sa.String(length=40), nullable=True),
    sa.Column('jar_id', sa.Integer(), nullable=True),
    sa.Column('offset_c', sa.Float(), nullable=False),
    sa.Column('calibrated_at', sa.DateTime(), nullable=True),
    sa.Column('archived', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_probe')),
    sa.UniqueConstraint('rom', name=op.f('uq_probe_rom'))
    )
    with op.batch_alter_table('probe', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_probe_jar_id'), ['jar_id'], unique=False)

    op.create_table('rise_reading',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('jar_id', sa.Integer(), nullable=False),
    sa.Column('frame_id', sa.Integer(), nullable=True),
    sa.Column('taken_at', sa.DateTime(), nullable=False),
    sa.Column('level', sa.Float(), nullable=False),
    sa.Column('confidence', sa.Float(), nullable=False),
    sa.Column('band', sa.Float(), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rise_reading'))
    )
    with op.batch_alter_table('rise_reading', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_rise_reading_jar_id'), ['jar_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_rise_reading_taken_at'), ['taken_at'], unique=False)

    op.create_table('probe_reading',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('box_reading_id', sa.Integer(), nullable=False),
    sa.Column('probe_id', sa.Integer(), nullable=False),
    sa.Column('celsius', sa.Float(), nullable=False),
    sa.ForeignKeyConstraint(['box_reading_id'], ['box_reading.id'], name=op.f('fk_probe_reading_box_reading_id_box_reading'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_probe_reading'))
    )
    with op.batch_alter_table('probe_reading', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_probe_reading_box_reading_id'), ['box_reading_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_probe_reading_probe_id'), ['probe_id'], unique=False)



def downgrade() -> None:
    """Drop them again."""
    with op.batch_alter_table('probe_reading', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_probe_reading_probe_id'))
        batch_op.drop_index(batch_op.f('ix_probe_reading_box_reading_id'))

    op.drop_table('probe_reading')
    with op.batch_alter_table('rise_reading', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_rise_reading_taken_at'))
        batch_op.drop_index(batch_op.f('ix_rise_reading_jar_id'))

    op.drop_table('rise_reading')
    with op.batch_alter_table('probe', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_probe_jar_id'))

    op.drop_table('probe')
    op.drop_table('jar_roi')
    with op.batch_alter_table('box_reading', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_box_reading_taken_at'))

    op.drop_table('box_reading')
    with op.batch_alter_table('box_frame', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_box_frame_taken_at'))

    op.drop_table('box_frame')
