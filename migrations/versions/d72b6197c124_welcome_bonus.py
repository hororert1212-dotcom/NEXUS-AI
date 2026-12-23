"""Однократный приветственный бонус."""
from alembic import op
import sqlalchemy as sa

revision = 'd72b6197c124'
down_revision = 'a64d3f08d7ce'
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table('welcome_bonus_grants'):
        op.create_table(
            'welcome_bonus_grants',
            sa.Column('user_id', sa.BigInteger(), sa.ForeignKey('users.telegram_id', ondelete='CASCADE'), primary_key=True),
            sa.Column('created_at', sa.DateTime(), nullable=False),
        )


def downgrade():
    op.drop_table('welcome_bonus_grants')
