"""The box follows its jars and says when it does not look normal.

box_frame.unusual / unusual_by / track_json: why a photograph was left out,
who said so, and how the jars were found in it. jar_roi.frame_id: the
photograph a jar's box was drawn on, backfilled with the newest photograph
taken at or before the box was last drawn.

Revision ID: e5a9c3d7f1b2
Revises: d3f7b2a9e6c1
Create Date: 2026-12-21 01:00:00
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e5a9c3d7f1b2'
down_revision: Union[str, Sequence[str], None] = 'd3f7b2a9e6c1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("box_frame", sa.Column("unusual", sa.String(length=16), nullable=True))
    op.add_column("box_frame", sa.Column("unusual_by", sa.String(length=16), nullable=True))
    op.add_column("box_frame", sa.Column("track_json", sa.Text(), nullable=True))
    op.add_column("jar_roi", sa.Column("frame_id", sa.Integer(), nullable=True))
    op.execute(
        "UPDATE jar_roi SET frame_id = (SELECT id FROM box_frame"
        " WHERE box_frame.taken_at <= jar_roi.updated_at"
        " ORDER BY box_frame.taken_at DESC LIMIT 1)"
    )


def downgrade() -> None:
    with op.batch_alter_table("jar_roi") as batch:
        batch.drop_column("frame_id")
    with op.batch_alter_table("box_frame") as batch:
        batch.drop_column("track_json")
        batch.drop_column("unusual_by")
        batch.drop_column("unusual")
