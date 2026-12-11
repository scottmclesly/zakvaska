"""assistant chat

Revision ID: 9e3a71c4b2d8
Revises: 7d41c0a9e2b6
Create Date: 2026-12-12 02:00:00.000000+00:00

The assistant panel's conversations (app/models/assistant_chat.py): two new
tables, nothing existing touched. `assistant_chat.bake_id` is a plain
integer, not a foreign key, like every new pointer at a table the
migrations never rebuild.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9e3a71c4b2d8'
down_revision: Union[str, Sequence[str], None] = '7d41c0a9e2b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'assistant_chat',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('bake_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('archived', sa.Boolean(), nullable=False),
        sa.Column('wire_provider', sa.String(length=24), nullable=True),
        sa.Column('wire_model', sa.String(length=120), nullable=True),
        sa.Column('wire_json', sa.Text(), nullable=True),
        sa.Column('busy_since', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_assistant_chat')),
    )
    op.create_index(op.f('ix_assistant_chat_bake_id'), 'assistant_chat', ['bake_id'], unique=False)
    op.create_table(
        'assistant_message',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('chat_id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('action_json', sa.Text(), nullable=True),
        sa.Column('undone_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ['chat_id'], ['assistant_chat.id'],
            name=op.f('fk_assistant_message_chat_id_assistant_chat'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_assistant_message')),
    )
    op.create_index(op.f('ix_assistant_message_chat_id'), 'assistant_message', ['chat_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_assistant_message_chat_id'), table_name='assistant_message')
    op.drop_table('assistant_message')
    op.drop_index(op.f('ix_assistant_chat_bake_id'), table_name='assistant_chat')
    op.drop_table('assistant_chat')
